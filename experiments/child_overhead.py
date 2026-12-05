"""Per-run cost of a fresh child process versus one long-lived process.

Runs the first K scenarios of a sweep twice, inside one container:

    in-process   one after another in this process (like serial_baseline.py)
    child        each in a new child of a fork server preloaded exactly as a
                 worker's is (bskcloud.worker.preload), like a worker job

and reports build, Basilisk and output-writing time for both. No queue,
database or object storage is involved, so any difference comes from the
process model alone.

    make overhead     # runs it in the worker image and writes results/child_overhead-latest.json
"""

from __future__ import annotations

import argparse
import json
import multiprocessing as mp
import os
import platform
import statistics
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def _scenarios(path: str, n: int):
    from bskcloud.scenarios.sweeps import SweepRequest, expand_sweep

    spec = json.loads(Path(path).read_text())
    if spec["kind"] == "monte_carlo":
        spec["num_runs"] = n
    req = SweepRequest.model_validate(spec)
    return req.base.template, [(r.seed, r.scenario) for r in expand_sweep(req, 1_000_000)[:n]]


def _one(template_name: str, seed: int, scenario) -> dict:
    from bskcloud.sim.base import SimContext, get_template

    template = get_template(template_name)
    with tempfile.TemporaryDirectory(prefix="bsk-overhead-") as d:
        os.environ["BSK_JOB_ATTEMPT"] = "1"
        t0 = time.perf_counter()
        res = template.run(scenario, SimContext(output_dir=Path(d), seed=seed))
        return {"wall_s": time.perf_counter() - t0, "build_s": res.build_time_s,
                "sim_s": res.sim_wall_time_s, "output_s": res.output_time_s}


def _child(conn, template_name: str, seed: int, scenario) -> None:
    conn.send(_one(template_name, seed, scenario))
    conn.close()


def _summary(rows: list[dict]) -> dict:
    return {k: {"mean": statistics.fmean(r[k] for r in rows), "p50": statistics.median(r[k] for r in rows)}
            for k in ("wall_s", "build_s", "sim_s", "output_s")}


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("sweep")
    p.add_argument("--runs", type=int, default=40)
    p.add_argument("--stdout", action="store_true")
    a = p.parse_args()

    template_name, runs = _scenarios(a.sweep, a.runs)

    ctx = mp.get_context("forkserver")
    ctx.set_forkserver_preload(["bskcloud.worker.preload"])
    warm = ctx.Process(target=time.sleep, args=(0,))
    warm.start()
    warm.join()

    child = []
    for seed, scenario in runs:
        rx, tx = ctx.Pipe(duplex=False)
        proc = ctx.Process(target=_child, args=(tx, template_name, seed, scenario))
        proc.start()
        tx.close()
        child.append(rx.recv())
        proc.join()

    from bskcloud.worker.preload import preload

    preload()  # same warm-up, then every run in this one process
    inproc = [_one(template_name, seed, scenario) for seed, scenario in runs]

    out = {"experiment": "child_overhead", "sweep_file": a.sweep, "runs": len(runs),
           "host": {"python": platform.python_version(), "cpus": os.cpu_count()},
           "in_process": _summary(inproc), "child": _summary(child),
           "per_run": {"in_process": inproc, "child": child}}
    if a.stdout:
        print(json.dumps(out, indent=2))
    else:
        from common import save

        save("child_overhead", out)
    for name in ("in_process", "child"):
        s = out[name]
        print(f"{name:11s} " + "  ".join(f"{k} {v['mean']:.3f}" for k, v in s.items()), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
