"""Shared helpers for the experiment scripts.

Environment:
    BSK_API_URL     API base URL (default http://localhost:8000)
    BSK_API_KEY     API key of the user that submits the workload (default demo-key)
    BSK_BACKEND     compose | k8s   (how workers are scaled and killed; default compose)
    BSK_NAMESPACE   Kubernetes namespace (default bsk-cloud)
"""

from __future__ import annotations

import datetime as dt
import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Optional

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # run from a checkout without installing

from bskcloud.client import Client  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
RESULTS = Path(os.environ.get("BSK_RESULTS_DIR", ROOT / "experiments" / "results"))


def api() -> Client:
    return Client(os.environ.get("BSK_API_URL", "http://localhost:8000"), os.environ.get("BSK_API_KEY", "demo-key"),
                  timeout=60)


def load_json(path: str | Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text())


def save(name: str, data: Any) -> Path:
    """Write ``results/<name>-<timestamp>.json`` and a ``<name>-latest.json`` copy."""
    RESULTS.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    text = json.dumps(data, indent=2, default=str)
    path = RESULTS / f"{name}-{stamp}.json"
    path.write_text(text)
    (RESULTS / f"{name}-latest.json").write_text(text)
    print(f"wrote {path}", file=sys.stderr)
    return path


def parse_time(value: Optional[str]) -> Optional[float]:
    if not value:
        return None
    return dt.datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()


def sh(cmd: str, check: bool = True, capture: bool = True) -> str:
    res = subprocess.run(shlex.split(cmd), check=check, text=True, capture_output=capture, cwd=ROOT)
    return (res.stdout or "").strip()


def log(msg: str) -> None:
    print(f"[{dt.datetime.now():%H:%M:%S}] {msg}", file=sys.stderr, flush=True)


# --------------------------------------------------------------------------- worker control


class Backend:
    """Scale and kill workers on docker compose or Kubernetes."""

    def __init__(self, kind: Optional[str] = None, namespace: Optional[str] = None):
        self.kind = kind or os.environ.get("BSK_BACKEND", "compose")
        self.ns = namespace or os.environ.get("BSK_NAMESPACE", "bsk-cloud")
        if self.kind not in ("compose", "k8s"):
            raise SystemExit(f"unknown backend {self.kind!r} (compose | k8s)")
        self.killed: list[str] = []

    # -- scaling
    def scale(self, n: int) -> None:
        if self.kind == "compose":
            sh(f"docker compose up -d --no-build --no-recreate --no-deps --scale worker={n} worker")
        else:
            # KEDA owns the replica count; pausing it at N pins the deployment (KEDA >= 2.8).
            try:
                sh(f"kubectl -n {self.ns} annotate scaledobject worker autoscaling.keda.sh/paused-replicas={n} "
                   "--overwrite")
            except subprocess.CalledProcessError:
                sh(f"kubectl -n {self.ns} scale deploy/worker --replicas={n}")

    def release(self) -> None:
        """Hand the replica count back to the autoscaler (k8s only)."""
        if self.kind == "k8s":
            sh(f"kubectl -n {self.ns} annotate scaledobject worker autoscaling.keda.sh/paused-replicas-", check=False)

    def workers(self) -> list[str]:
        if self.kind == "compose":
            out = sh("docker compose ps -q worker")
            return [x for x in out.split() if x]
        out = sh(f"kubectl -n {self.ns} get pods -l app=worker --field-selector=status.phase=Running "
                 "-o jsonpath={.items[*].metadata.name}")
        return [x for x in out.split() if x]

    def replicas(self) -> int:
        if self.kind == "compose":
            return len(self.workers())
        out = sh(f"kubectl -n {self.ns} get deploy worker -o jsonpath={{.status.readyReplicas}}", check=False)
        return int(out or 0)

    # -- failures
    def kill(self, worker: str) -> None:
        """Hard-kill a worker (SIGKILL: no drain, no ack, no cleanup)."""
        if self.kind == "compose":
            sh(f"docker kill --signal KILL {worker}", check=False)
            self.killed.append(worker)
        else:
            sh(f"kubectl -n {self.ns} delete pod {worker} --grace-period=0 --force --wait=false", check=False)

    def restart_killed(self) -> int:
        """compose only: bring killed containers back (Kubernetes replaces pods by itself)."""
        n = 0
        for c in self.killed:
            sh(f"docker start {c}", check=False)
            n += 1
        self.killed.clear()
        return n


def live_workers(client: Client, max_age_s: float = 15.0) -> list[dict[str, Any]]:
    stats = client.stats()
    now = stats.get("time", time.time())
    workers = stats.get("workers") or []
    if isinstance(workers, dict):  # {"error": ...}
        return []
    return [w for w in workers if now - w.get("seen", 0) <= max_age_s]


def wait_for_workers(client: Client, n: int, timeout: float = 300.0) -> None:
    """Block until exactly n workers have sent a recent heartbeat."""
    deadline = time.monotonic() + timeout
    while True:
        k = len(live_workers(client))
        if k == n:
            return
        if time.monotonic() > deadline:
            raise TimeoutError(f"expected {n} live workers, have {k}")
        time.sleep(2)


def wait_queue_empty(client: Client, timeout: float = 600.0) -> None:
    deadline = time.monotonic() + timeout
    while True:
        q = client.stats().get("queues", {})
        jobs = q.get("sim.jobs", {}) if isinstance(q, dict) else {}
        if not jobs.get("ready") and not jobs.get("unacked"):
            return
        if time.monotonic() > deadline:
            raise TimeoutError("queue did not drain")
        time.sleep(2)


def sweep_timeline(client: Client, sweep_id: str) -> dict[str, Any]:
    """Per-run timestamps and latency components for a finished sweep."""
    jobs = list(client.iter_sweep_jobs(sweep_id))
    created = [parse_time(j["created_at"]) for j in jobs]
    started = [parse_time(j["started_at"]) for j in jobs if j["started_at"]]
    finished = [parse_time(j["finished_at"]) for j in jobs if j["finished_at"]]
    return {
        "jobs": jobs,
        "first_created": min(created) if created else None,
        "first_started": min(started) if started else None,
        "last_finished": max(finished) if finished else None,
    }
