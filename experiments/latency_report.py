"""Latency breakdown: where the time of a run goes.

Components per run (from the job record, server clock):
    queue_wait   submitted -> a worker picked it up
    sim          Basilisk integration (ExecuteSimulation)
    run          build + sim + output writing (Parquet, preview, plots, Vizard)
    upload       copying outputs to object storage
    commit       DB commit, Redis update and ack (end-to-end minus the rest)
plus the client-observed end-to-end time (submit -> DONE seen by polling).

    # analyse an existing sweep
    python experiments/latency_report.py --sweep <sweep_id>

    # submit K single runs one at a time (unloaded system) and measure
    python experiments/latency_report.py --submit 20 --scenario examples/attitude_nadir.json
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path

from common import api, log, parse_time, save

COMPONENTS = ("queue_wait_s", "sim_time_s", "run_time_s", "upload_time_s", "commit_s", "server_e2e_s")


def describe(values: list[float]) -> dict:
    v = sorted(x for x in values if x is not None)
    if not v:
        return {"n": 0}
    q = lambda p: v[min(len(v) - 1, int(round(p * (len(v) - 1))))]  # noqa: E731
    return {"n": len(v), "mean": statistics.fmean(v), "p50": q(0.5), "p95": q(0.95), "p99": q(0.99), "max": v[-1]}


def breakdown(job: dict) -> dict:
    created, finished = parse_time(job["created_at"]), parse_time(job["finished_at"])
    e2e = finished - created if created and finished else None
    known = sum(job.get(k) or 0 for k in ("queue_wait_s", "run_time_s", "upload_time_s"))
    return {
        "job_id": job["job_id"],
        "queue_wait_s": job.get("queue_wait_s"),
        "sim_time_s": job.get("sim_time_s"),
        "run_time_s": job.get("run_time_s"),
        "upload_time_s": job.get("upload_time_s"),
        "server_e2e_s": e2e,
        "commit_s": max(0.0, e2e - known) if e2e is not None else None,
        "attempts": job.get("attempts"),
    }


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--sweep", help="analyse the runs of this sweep")
    g.add_argument("--submit", type=int, metavar="K", help="submit K single runs sequentially")
    p.add_argument("--scenario", default=str(Path(__file__).resolve().parents[1] / "examples/attitude_nadir.json"))
    p.add_argument("--poll", type=float, default=0.1, help="client poll interval when measuring end-to-end")
    a = p.parse_args()

    client = api()
    rows, client_e2e = [], []
    if a.sweep:
        rows = [breakdown(j) for j in client.iter_sweep_jobs(a.sweep) if j["status"] == "DONE"]
        source = {"sweep_id": a.sweep}
    else:
        scenario = json.loads(Path(a.scenario).read_text())
        for i in range(a.submit):
            t0 = time.perf_counter()
            job = client.submit(scenario, name=f"latency {i}")
            st = client.wait(job["job_id"], timeout=3600, poll=a.poll)
            client_e2e.append(time.perf_counter() - t0)
            if st["status"] != "DONE":
                log(f"run {i} ended {st['status']}")
                continue
            summary = client.jobs(limit=50)["items"]
            j = next(x for x in summary if x["job_id"] == job["job_id"])
            rows.append(breakdown(j))
            log(f"run {i + 1}/{a.submit}: e2e {client_e2e[-1]:.2f}s (queue {j['queue_wait_s']:.3f}s, "
                f"run {j['run_time_s']:.2f}s, upload {j['upload_time_s']:.2f}s)")
        source = {"scenario": a.scenario, "submitted": a.submit}

    stats = {k: describe([r[k] for r in rows]) for k in COMPONENTS}
    if client_e2e:
        stats["client_e2e_s"] = describe(client_e2e)
    out = {"experiment": "latency", **source, "stats": stats, "runs": rows}
    save("latency", out)
    print(f"\n{'component':<15} {'n':>4} {'mean':>8} {'p50':>8} {'p95':>8} {'p99':>8}")
    for k, s in stats.items():
        if s.get("n"):
            print(f"{k:<15} {s['n']:>4} {s['mean']:>8.3f} {s['p50']:>8.3f} {s['p95']:>8.3f} {s['p99']:>8.3f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
