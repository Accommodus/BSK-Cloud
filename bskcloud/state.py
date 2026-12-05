"""Redis: live job status, progress, sweep completion tracking, retry counts, rate limits.

Sweep fan-in is *idempotent*: instead of a bare ``INCR`` (which a redelivered
job would bump twice), each finished job ID is added to a per-sweep set with
``SADD`` inside a Lua script. ``SADD`` returns 0 for a job that was already
counted, and the finished count is the sets' cardinality, so redeliveries and
duplicate executions can never inflate it. Keys of one sweep share a Redis
Cluster hash tag (``{sweep_id}``) so the script stays single-slot.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any, Iterable, Optional

import redis

RECORD_COMPLETION_LUA = """
-- KEYS: 1 done set, 2 failed set, 3 cancelled set, 4 sweep hash, 5 running set
-- ARGV: 1 job id, 2 outcome (done|failed|cancelled), 3 ttl seconds, 4 now (unix s)
local target = KEYS[1]
if ARGV[2] == 'failed' then target = KEYS[2] elseif ARGV[2] == 'cancelled' then target = KEYS[3] end
local added = redis.call('SADD', target, ARGV[1])
redis.call('SREM', KEYS[5], ARGV[1])
for i = 1, 3 do redis.call('EXPIRE', KEYS[i], tonumber(ARGV[3])) end
local finished = redis.call('SCARD', KEYS[1]) + redis.call('SCARD', KEYS[2]) + redis.call('SCARD', KEYS[3])
local total = tonumber(redis.call('HGET', KEYS[4], 'total') or '-1')
if total ~= nil and total >= 0 and finished >= total then
  redis.call('HSETNX', KEYS[4], 'finished_at', ARGV[4])
end
return {added, finished, total or -1}
"""

SET_STATUS_IF_LUA = """
-- KEYS: 1 sweep hash; ARGV: 1 new status, 2.. allowed current statuses
local cur = redis.call('HGET', KEYS[1], 'status')
if not cur then return 0 end
for i = 2, #ARGV do
  if cur == ARGV[i] then redis.call('HSET', KEYS[1], 'status', ARGV[1]) return 1 end
end
return 0
"""

RATE_LIMIT_LUA = """
local n = redis.call('INCR', KEYS[1])
if n == 1 then redis.call('EXPIRE', KEYS[1], tonumber(ARGV[1])) end
return n
"""


@dataclass
class CompletionResult:
    newly_counted: bool
    finished: int
    total: int  # -1 when the sweep hash is missing (e.g. Redis was flushed)

    @property
    def sweep_complete(self) -> bool:
        return self.total >= 0 and self.finished >= self.total


def _job_key(job_id: str) -> str:
    return f"job:{job_id}"


def _sweep_keys(sweep_id: str) -> dict[str, str]:
    tag = "{" + sweep_id + "}"
    return {
        "hash": f"sweep:{tag}",
        "done": f"sweep:{tag}:done",
        "failed": f"sweep:{tag}:failed",
        "cancelled": f"sweep:{tag}:cancelled",
        "running": f"sweep:{tag}:running",
    }


class StateStore:
    def __init__(self, client: redis.Redis, ttl_s: int = 7 * 86400):
        self.r = client
        self.ttl_s = int(ttl_s)
        self._record_completion = self.r.register_script(RECORD_COMPLETION_LUA)
        self._rate_limit = self.r.register_script(RATE_LIMIT_LUA)
        self._set_status_if = self.r.register_script(SET_STATUS_IF_LUA)

    @classmethod
    def from_url(cls, url: str, ttl_s: int = 7 * 86400) -> "StateStore":
        client = redis.Redis.from_url(url, decode_responses=True, socket_timeout=10, socket_connect_timeout=5,
                                      health_check_interval=30)
        return cls(client, ttl_s)

    def ping(self) -> bool:
        return bool(self.r.ping())

    # ------------------------------------------------------------------ jobs

    def init_jobs(self, jobs: Iterable[tuple[str, Optional[str]]], status: str = "QUEUED",
                  user_id: Optional[str] = None) -> None:
        now = f"{time.time():.3f}"
        pipe = self.r.pipeline(transaction=False)
        for n, (job_id, sweep_id) in enumerate(jobs, 1):
            key = _job_key(job_id)
            mapping = {"status": status, "progress": "0", "updated_at": now, "queued_at": now}
            if sweep_id:
                mapping["sweep_id"] = sweep_id
            if user_id:
                mapping["user_id"] = user_id
            pipe.hset(key, mapping=mapping)
            pipe.expire(key, self.ttl_s)
            if n % 500 == 0:
                pipe.execute()
        pipe.execute()

    def set_job_status(self, job_id: str, status: str, **fields: Any) -> None:
        key = _job_key(job_id)
        mapping = {"status": status, "updated_at": f"{time.time():.3f}"}
        for k, v in fields.items():
            if v is not None:
                mapping[k] = json.dumps(v) if isinstance(v, (dict, list)) else str(v)
        pipe = self.r.pipeline(transaction=False)
        pipe.hset(key, mapping=mapping)
        pipe.expire(key, self.ttl_s)
        sweep_id = fields.get("sweep_id")
        if sweep_id and status == "RUNNING":
            keys = _sweep_keys(sweep_id)
            pipe.sadd(keys["running"], job_id)
            pipe.expire(keys["running"], self.ttl_s)
            pipe.hsetnx(keys["hash"], "started_at", f"{time.time():.3f}")
        pipe.execute()

    def set_job_progress(self, job_id: str, progress: float) -> None:
        self.r.hset(_job_key(job_id), mapping={"progress": f"{progress:.4f}", "updated_at": f"{time.time():.3f}"})

    def get_job_status(self, job_id: str) -> Optional[dict[str, Any]]:
        data = self.r.hgetall(_job_key(job_id))
        return _decode_job(data) if data else None

    def get_job_statuses(self, job_ids: list[str]) -> dict[str, Optional[dict[str, Any]]]:
        pipe = self.r.pipeline(transaction=False)
        for jid in job_ids:
            pipe.hgetall(_job_key(jid))
        return {jid: (_decode_job(d) if d else None) for jid, d in zip(job_ids, pipe.execute())}

    # ------------------------------------------------------------------ attempts and cancellation

    def incr_attempts(self, job_id: str) -> int:
        key = f"{_job_key(job_id)}:attempts"
        pipe = self.r.pipeline(transaction=True)
        pipe.incr(key)
        pipe.expire(key, self.ttl_s)
        return int(pipe.execute()[0])

    def decr_attempts(self, job_id: str) -> None:
        self.r.decr(f"{_job_key(job_id)}:attempts")

    def get_attempts(self, job_id: str) -> int:
        return int(self.r.get(f"{_job_key(job_id)}:attempts") or 0)

    def request_cancel(self, job_ids: Iterable[str]) -> None:
        pipe = self.r.pipeline(transaction=False)
        for jid in job_ids:
            pipe.set(f"{_job_key(jid)}:cancel", "1", ex=self.ttl_s)
        pipe.execute()

    def is_cancelled(self, job_id: str) -> bool:
        return bool(self.r.exists(f"{_job_key(job_id)}:cancel"))

    # ------------------------------------------------------------------ sweeps

    def init_sweep(self, sweep_id: str, total: int, user_id: str = "", **fields: Any) -> None:
        keys = _sweep_keys(sweep_id)
        pipe = self.r.pipeline(transaction=True)
        pipe.hset(keys["hash"], mapping={"total": int(total), "status": "QUEUED", "user_id": user_id,
                                         "created_at": f"{time.time():.3f}",
                                         **{k: str(v) for k, v in fields.items() if v is not None}})
        pipe.expire(keys["hash"], self.ttl_s)
        pipe.execute()

    def record_completion(self, sweep_id: str, job_id: str, outcome: str) -> CompletionResult:
        """Idempotently count a finished job (outcome: done | failed | cancelled)."""
        if outcome not in ("done", "failed", "cancelled"):
            raise ValueError(f"bad outcome {outcome!r}")
        k = _sweep_keys(sweep_id)
        added, finished, total = self._record_completion(
            keys=[k["done"], k["failed"], k["cancelled"], k["hash"], k["running"]],
            args=[job_id, outcome, self.ttl_s, f"{time.time():.3f}"],
        )
        return CompletionResult(bool(int(added)), int(finished), int(total))

    def set_sweep_status(self, sweep_id: str, status: str, **fields: Any) -> None:
        mapping = {"status": status, **{k: str(v) for k, v in fields.items() if v is not None}}
        key = _sweep_keys(sweep_id)["hash"]
        self.r.hset(key, mapping=mapping)
        self.r.expire(key, self.ttl_s)

    def set_sweep_status_if(self, sweep_id: str, status: str, allowed: Iterable[str]) -> bool:
        """Compare-and-set the sweep status (e.g. QUEUED -> RUNNING but never DONE -> RUNNING)."""
        return bool(self._set_status_if(keys=[_sweep_keys(sweep_id)["hash"]], args=[status, *allowed]))

    def get_sweep_status(self, sweep_id: str) -> Optional[dict[str, Any]]:
        k = _sweep_keys(sweep_id)
        pipe = self.r.pipeline(transaction=False)
        pipe.hgetall(k["hash"])
        pipe.scard(k["done"])
        pipe.scard(k["failed"])
        pipe.scard(k["cancelled"])
        pipe.scard(k["running"])
        h, done, failed, cancelled, running = pipe.execute()
        if not h:
            return None
        total = int(h.get("total", 0))
        finished = int(done) + int(failed) + int(cancelled)
        return {
            "total": total,
            "done": int(done),
            "failed": int(failed),
            "cancelled": int(cancelled),
            "running": int(running),
            "queued": max(0, total - finished - int(running)),
            "finished": finished,
            "status": h.get("status", "QUEUED"),
            "created_at": _f(h.get("created_at")),
            "started_at": _f(h.get("started_at")),
            "finished_at": _f(h.get("finished_at")),
            "user_id": h.get("user_id"),
            "name": h.get("name"),
            "kind": h.get("kind"),
            "template": h.get("template"),
        }

    def rebuild_sweep(self, sweep_id: str, total: int, status: str, done: list[str], failed: list[str],
                      cancelled: list[str]) -> None:
        """Repopulate a sweep's counters from PostgreSQL (after a Redis restart)."""
        k = _sweep_keys(sweep_id)
        pipe = self.r.pipeline(transaction=True)
        pipe.hset(k["hash"], mapping={"total": int(total), "status": status})
        pipe.expire(k["hash"], self.ttl_s)
        for name, ids in (("done", done), ("failed", failed), ("cancelled", cancelled)):
            if ids:
                pipe.sadd(k[name], *ids)
                pipe.expire(k[name], self.ttl_s)
        pipe.execute()

    # ------------------------------------------------------------------ rate limiting

    def hit_rate_limit(self, bucket: str, limit: int, window_s: int = 60) -> tuple[bool, int, int]:
        """Fixed-window counter. Returns (allowed, remaining, seconds until reset)."""
        now = int(time.time())
        window = now - now % window_s
        n = int(self._rate_limit(keys=[f"rl:{bucket}:{window}"], args=[window_s + 1]))
        return n <= limit, max(0, limit - n), window + window_s - now

    # ------------------------------------------------------------------ workers

    def worker_heartbeat(self, worker_id: str, info: dict[str, Any]) -> None:
        pipe = self.r.pipeline(transaction=False)
        pipe.hset("workers", worker_id, json.dumps({**info, "seen": time.time()}))
        pipe.execute()

    def list_workers(self, max_age_s: float = 60.0) -> list[dict[str, Any]]:
        now = time.time()
        out, stale = [], []
        for wid, raw in self.r.hgetall("workers").items():
            try:
                info = json.loads(raw)
            except ValueError:
                continue
            if now - info.get("seen", 0) <= max_age_s:
                out.append({"worker_id": wid, **info})
            elif now - info.get("seen", 0) > 3600:
                stale.append(wid)
        if stale:
            self.r.hdel("workers", *stale)
        return sorted(out, key=lambda w: w["worker_id"])


def _f(x: Optional[str]) -> Optional[float]:
    try:
        return None if x is None else float(x)
    except ValueError:
        return None


def _decode_job(data: dict[str, str]) -> dict[str, Any]:
    out: dict[str, Any] = dict(data)
    for k in ("progress", "updated_at", "queued_at", "started_at", "finished_at"):
        if k in out:
            out[k] = _f(out[k])
    if "attempt" in out:
        try:
            out["attempt"] = int(out["attempt"])
        except ValueError:
            pass
    return out
