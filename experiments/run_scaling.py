"""Scaling experiment: makespan, throughput and speedup with 1, 2, 4, 8, 16 workers.

For each worker count the script pins the worker replicas, waits until that
many workers heartbeat, submits the same sweep (fresh seed per repetition),
waits for aggregation and records timings from the job records.

    # docker compose (bounded by the host's cores)
    python experiments/run_scaling.py examples/sweep_mc_attitude.json --runs 64 --workers 1,2,4

    # GKE (KEDA is paused at each N, then released)
    BSK_BACKEND=k8s BSK_API_URL=http://<lb-ip> BSK_API_KEY=... \\
        python experiments/run_scaling.py examples/sweep_mc_attitude.json --runs 256 \\
        --workers 1,2,4,8,16 --baseline experiments/results/serial_baseline-latest.json
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path

from common import Backend, api, load_json, log, parse_time, save, sweep_timeline, wait_for_workers, wait_queue_empty


def pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    return s[min(len(s) - 1, int(round(q * (len(s) - 1))))]


def run_once(client, spec: dict, n_workers: int, rep: int) -> dict:
    t_submit = time.time()
    sw = client.submit_sweep(spec)
    sid = sw["sweep_id"]
    log(f"N={n_workers} rep={rep}: sweep {sid} ({sw['total_runs']} runs)")
    st = client.wait_sweep(sid, timeout=24 * 3600, poll=1.0)
    t_done = time.time()  # aggregated summary visible to the client
    tl = sweep_timeline(client, sid)
    jobs = tl["jobs"]
    done = [j for j in jobs if j["status"] == "DONE"]
    run_times = [j["run_time_s"] for j in done if j["run_time_s"] is not None]
    waits = [j["queue_wait_s"] for j in done if j["queue_wait_s"] is not None]
    makespan = tl["last_finished"] - tl["first_created"]
    return {
        "workers": n_workers,
        "repetition": rep,
        "sweep_id": sid,
        "runs": len(jobs),
        "done": len(done),
        "failed": st["failed"],
        "makespan_s": makespan,  # first job created -> last job finished (server clock)
        "processing_span_s": tl["last_finished"] - tl["first_started"],
        "client_e2e_s": t_done - t_submit,  # includes submission and aggregation
        "throughput_runs_per_s": len(done) / makespan if makespan > 0 else None,
        "mean_run_time_s": statistics.fmean(run_times) if run_times else None,
        "p50_queue_wait_s": pct(waits, 0.5),
        "p95_queue_wait_s": pct(waits, 0.95),
        "distinct_workers": len({j["worker_id"] for j in done}),
        "worker_busy_s": sum(run_times) + sum(j["upload_time_s"] or 0 for j in done),
    }


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("sweep", help="sweep JSON")
    p.add_argument("--runs", type=int, help="override num_runs")
    p.add_argument("--workers", default="1,2,4,8,16", help="comma-separated worker counts")
    p.add_argument("--repeat", type=int, default=1, help="repetitions per worker count")
    p.add_argument("--baseline", help="serial_baseline JSON for speedup (default: the N=1 makespan)")
    p.add_argument("--settle", type=float, default=5.0, help="seconds to wait after workers are up")
    p.add_argument("--keep-scale", action="store_true", help="do not hand the replica count back to KEDA")
    p.add_argument("--name", default="scaling", help="results file name (e.g. scaling_under_load)")
    a = p.parse_args()

    spec = json.loads(Path(a.sweep).read_text())
    if a.runs:
        spec["num_runs"] = a.runs
    counts = [int(x) for x in a.workers.split(",")]
    client, backend = api(), Backend()
    results = []
    try:
        for n in counts:
            backend.scale(n)
            wait_for_workers(client, n, timeout=600)
            wait_queue_empty(client)
            time.sleep(a.settle)
            for rep in range(a.repeat):
                spec_rep = {**spec, "seed": int(spec.get("seed", 0)) + 1000 * rep,
                            "name": f"scaling N={n} rep={rep}"}
                results.append(run_once(client, spec_rep, n, rep))
                r = results[-1]
                log(f"  makespan {r['makespan_s']:.1f}s, {r['throughput_runs_per_s']:.2f} runs/s, "
                    f"{r['distinct_workers']} workers used")
    finally:
        if not a.keep_scale:
            backend.release()

    # Speedup and efficiency (mean over repetitions).
    by_n: dict[int, list[dict]] = {}
    for r in results:
        by_n.setdefault(r["workers"], []).append(r)
    if a.baseline:
        serial = load_json(a.baseline)["total_s"] * (results[0]["runs"] / load_json(a.baseline)["runs"])
        ref_label = "serial baseline (scaled to the same run count)"
    else:
        serial = statistics.fmean(r["makespan_s"] for r in by_n[min(by_n)]) * min(by_n)
        ref_label = f"N={min(by_n)} makespan x {min(by_n)}"
    summary = []
    for n, rs in sorted(by_n.items()):
        m = statistics.fmean(r["makespan_s"] for r in rs)
        summary.append({"workers": n, "makespan_s": m,
                        "makespan_std_s": statistics.stdev([r["makespan_s"] for r in rs]) if len(rs) > 1 else 0.0,
                        "throughput_runs_per_s": statistics.fmean(r["throughput_runs_per_s"] for r in rs),
                        "speedup": serial / m, "efficiency": serial / m / n})
    out = {"experiment": "scaling", "sweep_file": a.sweep, "backend": backend.kind, "reference": ref_label,
           "reference_s": serial, "summary": summary, "runs": results}
    save(a.name, out)
    print(f"\n{'N':>3} {'makespan s':>11} {'runs/s':>8} {'speedup':>8} {'eff.':>6}")
    for s in summary:
        print(f"{s['workers']:>3} {s['makespan_s']:>11.1f} {s['throughput_runs_per_s']:>8.2f} "
              f"{s['speedup']:>8.2f} {s['efficiency']:>6.2f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
