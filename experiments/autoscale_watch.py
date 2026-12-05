"""Autoscaling experiment (GKE + KEDA): submit a burst and record how the worker
deployment follows queue depth, including scale-to-zero after the queue drains.

Samples every ``--interval`` seconds: ready and unacked messages, consumers,
ready worker replicas, live (heartbeating) workers and sweep progress.

    BSK_BACKEND=k8s BSK_API_URL=http://<lb-ip> BSK_API_KEY=... \\
        python experiments/autoscale_watch.py examples/sweep_mc_attitude.json --runs 400

Without --sweep-file, only watches (useful while running other experiments).
On docker compose there is no autoscaler; the timeline then shows a fixed worker count.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from common import Backend, api, live_workers, log, save


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("sweep_file", nargs="?", help="sweep JSON to submit as the burst")
    p.add_argument("--runs", type=int)
    p.add_argument("--interval", type=float, default=5.0)
    p.add_argument("--cooldown", type=float, default=600.0,
                   help="keep watching this long after the sweep finished (KEDA cooldownPeriod + margin)")
    p.add_argument("--max-time", type=float, default=4 * 3600)
    a = p.parse_args()

    client, backend = api(), Backend()
    backend.release()  # make sure KEDA, not a pinned count, drives the replicas
    sid = None
    t0 = time.time()
    if a.sweep_file:
        spec = json.loads(Path(a.sweep_file).read_text())
        if a.runs:
            spec["num_runs"] = a.runs
        spec["name"] = "autoscaling burst"
        sid = client.submit_sweep(spec)["sweep_id"]
        log(f"submitted sweep {sid}")

    samples, finished_at = [], None
    while time.time() - t0 < a.max_time:
        now = time.time()
        stats = client.stats()
        q = (stats.get("queues") or {}).get("sim.jobs", {})
        sample = {"t": now - t0, "ready": q.get("ready"), "unacked": q.get("unacked"),
                  "consumers": q.get("consumers"), "replicas": backend.replicas(),
                  "live_workers": len(live_workers(client))}
        if sid:
            st = client.sweep(sid)
            sample.update(done=st["done"], total=st["total"], sweep_status=st["status"])
            if st["status"] in ("DONE", "CANCELLED") and finished_at is None:
                finished_at = now
                log(f"sweep finished after {now - t0:.0f}s; watching scale-down for {a.cooldown:.0f}s")
        samples.append(sample)
        log(" ".join(f"{k}={v}" for k, v in sample.items() if k != "t") + f" t={sample['t']:.0f}")
        if finished_at and now - finished_at > a.cooldown:
            break
        time.sleep(a.interval)

    replicas = [s["replicas"] for s in samples]
    first_scale_up = next((s["t"] for s in samples if s["replicas"] > replicas[0]), None)
    out = {"experiment": "autoscaling", "backend": backend.kind, "sweep_id": sid, "interval_s": a.interval,
           "max_replicas": max(replicas), "time_to_first_scale_up_s": first_scale_up,
           "sweep_finished_s": finished_at - t0 if finished_at else None,
           "scaled_to_zero_s": next((s["t"] for s in samples if finished_at and s["t"] > finished_at - t0
                                     and s["replicas"] == 0), None),
           "samples": samples}
    save("autoscaling", out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
