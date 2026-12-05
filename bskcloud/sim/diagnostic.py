"""Diagnostic template: deterministic CPU work with optional failure injection.

Used to exercise the queueing, retry and fault-tolerance machinery without
Basilisk. Randomness is drawn from the job seed *and* the attempt number, so a
job that crashed once can succeed on retry (like a transient fault), while
``fail_probability = 1`` makes a reproducible poison-pill job.
"""

from __future__ import annotations

import json
import os
import random
import time

import numpy as np

from ..scenarios.models import DiagnosticScenario
from .base import OutputFile, SimContext, SimResult, Template
from .outputs import write_preview


class InjectedFailure(RuntimeError):
    pass


class DiagnosticTemplate(Template):
    name = "diagnostic"

    def run(self, scenario: DiagnosticScenario, ctx: SimContext) -> SimResult:
        attempt = int(os.environ.get("BSK_JOB_ATTEMPT", "1"))
        rng = random.Random(f"{ctx.seed}:{attempt}")
        crash_at = rng.random() < scenario.crash_probability
        fail_at = rng.random() < scenario.fail_probability

        t0 = time.perf_counter()
        deadline = t0 + scenario.work_s
        x, n = 0.0, 0
        while True:
            now = time.perf_counter()
            if now >= deadline:
                break
            # Burn CPU in small slices so progress and cancellation stay responsive.
            for i in range(20000):
                x += (i % 7) * 1e-9
            n += 1
            frac = (now - t0) / scenario.work_s if scenario.work_s > 0 else 1.0
            ctx.progress(frac)
            if n % 50 == 0:
                ctx.check_cancelled()
            if crash_at and frac >= 0.5:
                os._exit(17)  # simulate a segfault / OOM kill mid-run
            if fail_at and frac >= 0.5:
                raise InjectedFailure("injected failure (diagnostic template)")
        if crash_at:
            os._exit(17)
        if fail_at:
            raise InjectedFailure("injected failure (diagnostic template)")
        wall = time.perf_counter() - t0

        t_out = time.perf_counter()
        files = []
        blob = ctx.output_dir / "output.bin"
        blob.write_bytes(np.random.default_rng(ctx.seed).bytes(scenario.output_kb * 1024))
        files.append(OutputFile("output.bin", blob, "application/octet-stream", "other"))
        t = np.linspace(0, max(scenario.work_s, 1e-3), 50)
        files.append(write_preview(ctx.output_dir / "preview.json", t, {"work": t / max(t[-1], 1e-9)},
                                   {"work": "-"}, [{"title": "Progress", "type": "line", "y": ["work"],
                                                    "ylabel": "-"}], ctx.preview_points,
                                   extra={"template": self.name, "title": scenario.name}))
        (ctx.output_dir / "summary.json").write_text(json.dumps({"checksum": x}))
        metrics = {"work_s": scenario.work_s, "measured_work_s": wall, "attempt": attempt, "checksum": round(x, 6)}
        return SimResult(metrics, files, sim_wall_time_s=wall, build_time_s=0.0,
                         output_time_s=time.perf_counter() - t_out, num_samples=len(t))
