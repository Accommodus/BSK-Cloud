"""Fault injection: kill workers (and optionally infrastructure) while a sweep runs,
then verify that every run produced exactly one result.

Faults (``--fault``, repeatable):
    worker         SIGKILL a random busy worker (docker kill / kubectl delete pod --force)
    rabbitmq       restart the broker (compose only)
    redis-flush    FLUSHALL Redis mid-sweep, as if it restarted without persistence (compose only)

Invariants checked at the end (exit code 1 if any fails):
    * every run is DONE (the workload has no injected application failures)
    * results rows == DONE jobs == total runs        (no lost and no duplicate results)
    * Redis sweep counters == PostgreSQL job states  (idempotent fan-in)
    * the sweep was aggregated (fan-in completed despite the faults)

    python experiments/fault_injection.py --runs 80 --work 3 --interval 8 --kills 6
    BSK_BACKEND=k8s python experiments/fault_injection.py --runs 400 --interval 20 --kills 10
"""

from __future__ import annotations

import argparse
import random
import sys
import time

from common import Backend, api, live_workers, log, save, sh


def inject(fault: str, backend: Backend, client, rng: random.Random) -> dict:
    t = time.time()
    if fault == "worker":
        busy = [w for w in live_workers(client) if w.get("status") == "busy"]
        targets = backend.workers()
        if not targets:
            return {"t": t, "fault": fault, "skipped": "no workers"}
        # Map heartbeat host names (container id prefix / pod name) to targets when possible.
        hosts = {w["host"] for w in busy}
        preferred = [x for x in targets if any(x.startswith(h) or h.startswith(x[:12]) for h in hosts)]
        victim = rng.choice(preferred or targets)
        backend.kill(victim)
        return {"t": t, "fault": fault, "target": victim, "busy_workers": len(busy)}
    if fault == "rabbitmq":
        sh("docker compose restart rabbitmq")
        return {"t": t, "fault": fault}
    if fault == "redis-flush":
        sh("docker compose exec -T redis redis-cli FLUSHALL")
        return {"t": t, "fault": fault}
    raise ValueError(fault)


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--runs", type=int, default=80)
    p.add_argument("--work", type=float, default=3.0, help="diagnostic work per run [s]")
    p.add_argument("--sweep", help="use this sweep JSON instead of the diagnostic workload")
    p.add_argument("--fault", action="append", choices=["worker", "rabbitmq", "redis-flush"],
                   help="fault types to inject (default: worker)")
    p.add_argument("--interval", type=float, default=8.0, help="seconds between faults")
    p.add_argument("--kills", type=int, default=6, help="number of faults to inject")
    p.add_argument("--restart-delay", type=float, default=5.0, help="compose: seconds before a killed worker returns")
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--name", default="fault_injection", help="results file name")
    a = p.parse_args()

    import json
    from pathlib import Path

    faults = a.fault or ["worker"]
    rng = random.Random(a.seed)
    client, backend = api(), Backend()
    if a.sweep:
        spec = json.loads(Path(a.sweep).read_text())
        spec["num_runs"] = a.runs
    else:
        spec = {"name": "fault injection", "kind": "monte_carlo", "num_runs": a.runs, "seed": a.seed,
                "base": {"template": "diagnostic", "work_s": a.work, "output_kb": 64}}

    t0 = time.time()
    sw = client.submit_sweep(spec)
    sid = sw["sweep_id"]
    log(f"sweep {sid}: {sw['total_runs']} runs; injecting {a.kills} x {faults} every {a.interval}s")
    events, timeline = [], []
    next_fault, injected, restart_at = t0 + a.interval, 0, None
    while True:
        st = client.sweep(sid)
        now = time.time()
        timeline.append({"t": now - t0, "done": st["done"], "failed": st["failed"], "running": st["running"],
                         "status": st["status"]})
        if st["status"] in ("DONE", "CANCELLED"):
            break
        if injected < a.kills and now >= next_fault and st["done"] < st["total"]:
            ev = inject(faults[injected % len(faults)], backend, client, rng)
            ev["t"] -= t0
            ev["progress"] = st["done"]
            events.append(ev)
            log(f"fault {injected + 1}: {ev}")
            injected += 1
            next_fault = now + a.interval
            if backend.kind == "compose" and ev["fault"] == "worker":
                restart_at = now + a.restart_delay
        if restart_at and now >= restart_at:
            backend.restart_killed()
            restart_at = None
        if now - t0 > 6 * 3600:
            log("timeout")
            break
        time.sleep(1.0)
    backend.restart_killed()
    elapsed = time.time() - t0

    final = client.sweep(sid)
    rep = client.sweep_attempts(sid)
    db = rep["job_status"]
    checks = {
        "all_runs_done": db.get("DONE", 0) == rep["total_runs"],
        "results_equal_done_jobs": rep["results"] == db.get("DONE", 0),
        "redis_matches_database": (final["done"], final["failed"], final["cancelled"]) ==
                                  (db.get("DONE", 0), db.get("FAILED", 0), db.get("CANCELLED", 0)),
        "sweep_aggregated": final["status"] == "DONE",
    }
    out = {"experiment": "fault_injection", "backend": backend.kind, "sweep_id": sid, "runs": a.runs,
           "faults": faults, "elapsed_s": elapsed, "events": events, "timeline": timeline, "attempts": rep,
           "redis_status": final, "checks": checks, "passed": all(checks.values())}
    save(a.name, out)
    log(f"done in {elapsed:.0f}s: {rep['attempt_outcomes']}, {rep['redelivered_attempts']} redelivered attempts")
    for k, v in checks.items():
        print(f"  {'PASS' if v else 'FAIL'}  {k}")
    return 0 if out["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
