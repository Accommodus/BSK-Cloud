"""Run one simulation attempt, isolated in a child process.

Why a child process:

* a Basilisk crash (segfault, abort, OOM kill) takes down only the child; the
  worker survives, records the failure and moves on;
* a runaway simulation can be killed at the wall-clock timeout;
* memory is fully returned after every job.

On Linux children come from a multiprocessing *fork server* that imported
Basilisk once (``bskcloud.worker.preload``), so there is no per-job import
cost and no child inherits the worker's threads. The parent keeps servicing
RabbitMQ heartbeats (``wait_fn``) while the child runs.
"""

from __future__ import annotations

import logging
import multiprocessing as mp
from multiprocessing.connection import wait as mp_wait
import os
import shutil
import sys
import tempfile
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from ..config import Settings
from ..messages import SimJobMsg
from ..scenarios import parse_scenario
from ..sim.base import SimContext, SimulationCancelled, get_template

log = logging.getLogger(__name__)


@dataclass
class Outcome:
    kind: str  # ok | error | cancelled | crashed | timeout | aborted
    result: dict[str, Any] = field(default_factory=dict)
    error: str = ""
    exit_code: Optional[int] = None
    wall_s: float = 0.0


def execute(msg: SimJobMsg, settings: Settings, attempt: int,
            progress_cb: Optional[Callable[[float], None]] = None,
            cancel_cb: Optional[Callable[[], bool]] = None,
            storage: Any = None) -> dict[str, Any]:
    """Validate, simulate, write outputs and upload them. Returns the result payload."""
    from ..storage import make_storage

    t_start = time.perf_counter()
    scenario = parse_scenario(msg.params)
    if scenario.template == "diagnostic" and not settings.allow_diagnostic_template:
        raise PermissionError("the diagnostic template is disabled on this deployment")
    template = get_template(msg.template)
    workdir = Path(tempfile.mkdtemp(prefix=f"bsk-{msg.job_id[:8]}-", dir=settings.scratch_dir))
    try:
        os.environ["BSK_JOB_ATTEMPT"] = str(attempt)
        ctx = SimContext(output_dir=workdir, seed=int(msg.seed), job_id=msg.job_id, progress_cb=progress_cb,
                         cancel_cb=cancel_cb, render_plots=settings.render_plots,
                         preview_points=settings.preview_points)
        sim = template.run(scenario, ctx)
        ctx.progress(1.0, force=True)

        t_up = time.perf_counter()
        storage = storage or make_storage(settings)
        files = []
        for f in sim.files:
            key = f"{msg.output_prefix}{f.name}"
            size = storage.put_file(key, f.path, f.content_type)
            files.append({"name": f.name, "key": key, "content_type": f.content_type, "size": size, "kind": f.kind})
        upload_s = time.perf_counter() - t_up
        return {
            "metrics": sim.metrics,
            "files": files,
            "num_samples": sim.num_samples,
            "timings": {
                "build_s": sim.build_time_s,
                "sim_s": sim.sim_wall_time_s,
                "output_s": sim.output_time_s,
                "upload_s": upload_s,
                "run_s": time.perf_counter() - t_start - upload_s,
            },
        }
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def _child_main(conn, msg: SimJobMsg, settings_dump: dict, attempt: int) -> None:
    """Entry point of the forked/spawned child."""
    try:
        import signal

        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        signal.signal(signal.SIGINT, signal.SIG_IGN)  # the parent decides when to stop
        settings = Settings(**settings_dump)
        from ..state import StateStore

        state = StateStore.from_url(settings.redis_url, ttl_s=settings.status_ttl_s)

        def progress(frac: float) -> None:
            try:
                state.set_job_progress(msg.job_id, frac)
            except Exception:
                pass

        def cancelled() -> bool:
            try:
                return state.is_cancelled(msg.job_id)
            except Exception:
                return False

        result = execute(msg, settings, attempt, progress, cancelled)
        conn.send(("ok", result))
    except SimulationCancelled:
        conn.send(("cancelled", "cancelled by user"))
    except BaseException as exc:  # report everything, including validation errors
        conn.send(("error", f"{exc.__class__.__name__}: {exc}\n{traceback.format_exc(limit=8)}"))
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _noop() -> None:
    pass


class ProcessExecutor:
    POLL_S = 0.5
    def __init__(self, settings: Settings):
        self.settings = settings
        method = settings.worker_start_method
        if method == "auto":
            method = "forkserver" if sys.platform.startswith("linux") else "spawn"
        self.method = method
        self.ctx = mp.get_context(method)
        if method == "forkserver":
            # Every child re-runs the main module (the bskcloud-worker entry point, which imports
            # bskcloud.worker.main). That is only free if the fork server already has those modules:
            # preload them explicitly, because Python 3.12 ignores the "__main__" preload entry.
            self.ctx.set_forkserver_preload(["__main__", "bskcloud.worker.main", "bskcloud.worker.executor",
                                             "bskcloud.worker.preload"])
        self.abort = False
        self.current: Optional[mp.Process] = None

    def warm(self) -> None:
        """Start the fork server (and its preload) now rather than on the first job."""
        if self.method == "fork":
            from .preload import preload

            preload()
            return
        if self.method == "forkserver":
            p = self.ctx.Process(target=_noop, daemon=True)
            p.start()
            p.join(120)

    def run(self, msg: SimJobMsg, attempt: int, wait_fn: Callable[[float], None]) -> Outcome:
        t0 = time.monotonic()
        parent, child = self.ctx.Pipe(duplex=False)
        proc = self.ctx.Process(target=_child_main, args=(child, msg, self.settings.model_dump(), attempt),
                                name=f"sim-{msg.job_id[:8]}", daemon=True)
        proc.start()
        child.close()
        self.current = proc
        deadline = t0 + self.settings.job_timeout_s
        payload = None
        try:
            while True:
                # Block on the result pipe and the child's exit sentinel, so completion is noticed
                # immediately; wake at least every POLL_S to service AMQP heartbeats and aborts.
                ready = mp_wait([parent, proc.sentinel], timeout=self.POLL_S)
                if parent in ready or parent.poll(0):
                    try:
                        payload = parent.recv()
                    except EOFError:
                        payload = None
                    break
                if proc.sentinel in ready or not proc.is_alive():
                    if parent.poll(0.2):  # result written just before exit
                        try:
                            payload = parent.recv()
                        except EOFError:
                            payload = None
                    break
                if self.abort:
                    proc.kill()
                    proc.join(5)
                    return Outcome("aborted", error="worker shutting down", wall_s=time.monotonic() - t0)
                if time.monotonic() > deadline:
                    proc.kill()
                    proc.join(5)
                    return Outcome("timeout", error=f"attempt exceeded {self.settings.job_timeout_s:.0f} s wall clock",
                                   wall_s=time.monotonic() - t0)
                wait_fn(0)  # non-blocking: process pending AMQP events, refresh the worker heartbeat
            proc.join(10)
            if proc.is_alive():
                proc.kill()
                proc.join(5)
        finally:
            self.current = None
            parent.close()
        wall = time.monotonic() - t0
        if payload is None:
            code = proc.exitcode
            return Outcome("crashed", error=f"simulation process died (exit code {code})", exit_code=code, wall_s=wall)
        kind, data = payload
        if kind == "ok":
            return Outcome("ok", result=data, wall_s=wall)
        if kind == "cancelled":
            return Outcome("cancelled", error=str(data), wall_s=wall)
        return Outcome("error", error=str(data), wall_s=wall)


class InlineExecutor:
    """Runs in the worker process (debugging and tests). No crash isolation or timeout."""

    def __init__(self, settings: Settings, state=None, storage=None):
        self.settings = settings
        self.state = state
        self.storage = storage
        self.abort = False

    def run(self, msg: SimJobMsg, attempt: int, wait_fn: Callable[[float], None]) -> Outcome:
        t0 = time.monotonic()
        progress = (lambda f: self.state.set_job_progress(msg.job_id, f)) if self.state else None
        cancelled = (lambda: self.state.is_cancelled(msg.job_id)) if self.state else None
        try:
            result = execute(msg, self.settings, attempt, progress, cancelled, storage=self.storage)
            return Outcome("ok", result=result, wall_s=time.monotonic() - t0)
        except SimulationCancelled:
            return Outcome("cancelled", error="cancelled by user", wall_s=time.monotonic() - t0)
        except Exception as exc:
            return Outcome("error", error=f"{exc.__class__.__name__}: {exc}\n{traceback.format_exc(limit=8)}",
                           wall_s=time.monotonic() - t0)
