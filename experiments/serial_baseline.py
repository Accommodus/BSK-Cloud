"""Serial baseline: run a sweep's scenarios one after another in a single process.

Same templates and output writers as a worker, but no queue, database, Redis
or object storage. The scaling experiment divides this total by each
distributed makespan to get speedup.

For a fair comparison run it with the worker's CPU allowance, inside the worker image:

    docker compose run --rm --no-deps -v "$PWD/experiments:/app/experiments" \\
        -e BSK_RESULTS_DIR=/tmp/r --entrypoint python worker \\
        experiments/serial_baseline.py examples/sweep_mc_attitude.json --runs 32 --stdout > experiments/results/serial.json

or directly on a machine with Basilisk installed:

    python experiments/serial_baseline.py examples/sweep_mc_attitude.json --runs 32
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import statistics
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bskcloud.scenarios.sweeps import SweepRequest, expand_sweep  # noqa: E402
from bskcloud.sim.base import SimContext, get_template  # noqa: E402


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("sweep", help="sweep JSON (examples/sweep_*.json)")
    p.add_argument("--runs", type=int, help="number of runs (Monte Carlo num_runs, or the first N grid points)")
    p.add_argument("--seed", type=int, help="override the master seed")
    p.add_argument("--no-plots", action="store_true", help="skip the PNG summary plot (workers render it by default)")
    p.add_argument("--stdout", action="store_true", help="print the JSON result instead of saving it")
    a = p.parse_args()

    spec = json.loads(Path(a.sweep).read_text())
    if a.runs and spec["kind"] == "monte_carlo":
        spec["num_runs"] = a.runs
    if a.seed is not None:
        spec["seed"] = a.seed
    req = SweepRequest.model_validate(spec)
    runs = expand_sweep(req, 1_000_000)
    if a.runs:
        runs = runs[: a.runs]

    template = get_template(req.base.template)
    per_run = []
    t_all = time.perf_counter()
    for r in runs:
        with tempfile.TemporaryDirectory(prefix="bsk-serial-") as d:
            os.environ["BSK_JOB_ATTEMPT"] = "1"
            ctx = SimContext(output_dir=Path(d), seed=r.seed, render_plots=not a.no_plots)
            t0 = time.perf_counter()
            res = template.run(r.scenario, ctx)
            per_run.append({"run_index": r.index, "wall_s": time.perf_counter() - t0,
                            "sim_s": res.sim_wall_time_s, "build_s": res.build_time_s, "output_s": res.output_time_s})
        print(f"run {r.index + 1}/{len(runs)}: {per_run[-1]['wall_s']:.2f}s", file=sys.stderr)
    total = time.perf_counter() - t_all

    walls = [x["wall_s"] for x in per_run]
    out = {
        "experiment": "serial_baseline",
        "sweep_file": a.sweep,
        "template": req.base.template,
        "runs": len(runs),
        "total_s": total,
        "mean_run_s": statistics.fmean(walls),
        "p50_run_s": statistics.median(walls),
        "max_run_s": max(walls),
        "host": {"python": platform.python_version(), "machine": platform.machine(), "cpus": os.cpu_count()},
        "per_run": per_run,
    }
    if a.stdout:
        print(json.dumps(out, indent=2))
    else:
        from common import save

        save("serial_baseline", out)
    print(f"{len(runs)} runs in {total:.1f}s ({out['mean_run_s']:.2f}s per run)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
