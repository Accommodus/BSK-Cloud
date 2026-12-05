"""Template interface shared by all simulation templates."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional


class SimulationCancelled(Exception):
    """Raised inside a template when the job was cancelled by the user."""


@dataclass
class SimContext:
    """Everything a template needs from the outside world.

    Templates only write into ``output_dir``; the runner uploads whatever is
    listed in ``SimResult.files``.
    """

    output_dir: Path
    seed: int = 0
    job_id: str = "local"
    progress_cb: Optional[Callable[[float], None]] = None
    cancel_cb: Optional[Callable[[], bool]] = None
    render_plots: bool = True
    preview_points: int = 2000
    _last_progress: float = field(default=-1.0, repr=False)
    _last_progress_t: float = field(default=0.0, repr=False)

    def progress(self, fraction: float, force: bool = False) -> None:
        """Report progress in [0, 1]; throttled to ~2 updates/s."""
        fraction = max(0.0, min(1.0, float(fraction)))
        now = time.monotonic()
        if not force and (now - self._last_progress_t < 0.5 or fraction <= self._last_progress):
            return
        self._last_progress, self._last_progress_t = fraction, now
        if self.progress_cb is not None:
            self.progress_cb(fraction)

    def check_cancelled(self) -> None:
        if self.cancel_cb is not None and self.cancel_cb():
            raise SimulationCancelled()


@dataclass
class OutputFile:
    name: str  # relative name inside the job's output prefix, e.g. "telemetry.parquet"
    path: Path
    content_type: str
    kind: str  # telemetry | preview | vizard | plot | other


@dataclass
class SimResult:
    metrics: dict[str, Any]
    files: list[OutputFile]
    sim_wall_time_s: float = 0.0  # time spent inside Basilisk ExecuteSimulation
    build_time_s: float = 0.0
    output_time_s: float = 0.0  # writing parquet/preview/plots
    num_samples: int = 0


class Template:
    """A simulation template: validated scenario in, outputs out."""

    name: str = ""

    def run(self, scenario: Any, ctx: SimContext) -> SimResult:  # pragma: no cover - interface
        raise NotImplementedError


def get_template(name: str) -> Template:
    """Look up a template; Basilisk-backed templates are imported lazily."""
    if name == "orbit":
        from .orbit import OrbitTemplate

        return OrbitTemplate()
    if name == "attitude_rw":
        from .attitude import AttitudeTemplate

        return AttitudeTemplate()
    if name == "diagnostic":
        from .diagnostic import DiagnosticTemplate

        return DiagnosticTemplate()
    raise KeyError(f"unknown template {name!r}")


def run_chunked(sc_sim: Any, duration_ns: int, ctx: SimContext, chunks: int = 50,
                on_chunk: Optional[Callable[[int], bool]] = None) -> float:
    """Execute a Basilisk simulation in chunks to report progress and honor cancellation.

    Basilisk supports resuming: ConfigureStopTime(t2) followed by another
    ExecuteSimulation() continues from where the previous call stopped.
    ``on_chunk(t_ns)`` may return False to stop early (e.g. on re-entry).
    Returns wall time spent integrating.
    """
    chunks = max(1, min(chunks, 1000))
    t0 = time.perf_counter()
    for k in range(1, chunks + 1):
        ctx.check_cancelled()
        stop_ns = int(round(duration_ns * k / chunks))
        sc_sim.ConfigureStopTime(stop_ns)
        sc_sim.ExecuteSimulation()
        ctx.progress(k / chunks)
        if on_chunk is not None and on_chunk(stop_ns) is False:
            break
    return time.perf_counter() - t0
