"""Message handling logic, independent of the AMQP client (so it is unit-testable).

``JobProcessor.process_simjob`` returns a decision the transport turns into
``basic_ack`` / ``basic_nack(requeue=True)`` / ``basic_reject(requeue=False)``.

Invariants (proposal section 5.4):

* The message is acknowledged only after the result and final status are
  committed to PostgreSQL. A crash at any earlier point leaves it unacked and
  RabbitMQ redelivers it.
* A redelivered message whose job is already terminal is acknowledged after
  re-running the (idempotent) Redis bookkeeping; the simulation is not re-run.
* Attempts are counted in Redis *before* running, so even a poison job that
  kills the worker process every time is dead-lettered after ``max_attempts``.
"""

from __future__ import annotations

import enum
import logging
import time
from typing import Callable, Optional

from ..aggregation import aggregate_sweep
from ..completion import finalize_job
from ..db import repo
from ..db.models import JobStatus, SweepStatus, utcnow
from ..logging_setup import log_context
from ..messages import MessageDecodeError, SimJobMsg, decode_aggregate, decode_simjob
from ..services import Services
from .executor import Outcome

log = logging.getLogger(__name__)


class Decision(enum.Enum):
    ACK = "ack"
    REQUEUE = "requeue"
    DEAD_LETTER = "dead_letter"


class JobProcessor:
    def __init__(self, services: Services, executor, worker_id: str):
        self.services = services
        self.settings = services.settings
        self.executor = executor
        self.worker_id = worker_id
        self.current_job: Optional[str] = None
        self.jobs_done = 0
        self.jobs_failed = 0

    # ------------------------------------------------------------------ sim jobs

    def process_simjob(self, body: bytes, redelivered: bool = False,
                       wait_fn: Callable[[float], None] = time.sleep) -> Decision:
        try:
            msg = decode_simjob(body)
        except MessageDecodeError as exc:
            log.error("undecodable job message; dead-lettering", extra={"error": str(exc)})
            return Decision.DEAD_LETTER
        with log_context(job_id=msg.job_id, sweep_id=msg.sweep_id, worker_id=self.worker_id):
            self.current_job = msg.job_id
            try:
                return self._process(msg, redelivered, wait_fn)
            finally:
                self.current_job = None

    def _process(self, msg: SimJobMsg, redelivered: bool, wait_fn: Callable[[float], None]) -> Decision:
        svc = self.services
        with svc.db.session() as s:
            job = repo.get_job(s, msg.job_id)
            status = job.status if job else None
            last_error = job.error if job else None
        if job is None:
            log.error("job not found in database; dead-lettering")
            return Decision.DEAD_LETTER

        if status in JobStatus.TERMINAL:
            # Duplicate delivery: the job was finished (or cancelled) earlier,
            # possibly by a worker that died before acknowledging.
            log.info("job already terminal; acknowledging duplicate delivery", extra={"status": status})
            finalize_job(svc, msg.job_id, msg.sweep_id, status, self.worker_id)
            with svc.db.session() as s:
                aid = repo.start_attempt(s, msg.job_id, svc.state.get_attempts(msg.job_id), self.worker_id, redelivered)
                repo.finish_attempt(s, aid, "duplicate")
            return Decision.ACK

        attempt = svc.state.incr_attempts(msg.job_id)
        if attempt > self.settings.max_attempts:
            error = (f"giving up after {self.settings.max_attempts} attempts; last error: "
                     f"{last_error or 'worker crashed or timed out'}")
            return self._fail_permanently(msg, attempt, error, None)

        started = utcnow()
        with svc.db.session() as s:
            if not repo.mark_running(s, msg.job_id, self.worker_id, attempt, started):
                status = repo.get_job(s, msg.job_id).status
                running = False
            else:
                running = True
                attempt_id = repo.start_attempt(s, msg.job_id, attempt, self.worker_id, redelivered)
                if msg.sweep_id:
                    repo.set_sweep_status(s, msg.sweep_id, SweepStatus.RUNNING, only_from=[SweepStatus.QUEUED])
        if not running:  # raced with cancellation or a duplicate that just finished
            finalize_job(svc, msg.job_id, msg.sweep_id, status, self.worker_id)
            return Decision.ACK

        queue_wait = max(0.0, started.timestamp() - msg.submitted_at_ms / 1000.0)
        svc.state.set_job_status(msg.job_id, JobStatus.RUNNING, progress="0", attempt=attempt, worker=self.worker_id,
                                 started_at=f"{time.time():.3f}", sweep_id=msg.sweep_id)
        if msg.sweep_id:
            svc.state.set_sweep_status_if(msg.sweep_id, "RUNNING", ["QUEUED"])
        log.info("job started", extra={"attempt": attempt, "template": msg.template, "redelivered": redelivered,
                                        "queue_wait_s": round(queue_wait, 3)})

        outcome: Outcome = self.executor.run(msg, attempt, wait_fn)

        if outcome.kind == "ok":
            return self._succeed(msg, attempt, attempt_id, outcome, queue_wait)
        if outcome.kind == "cancelled":
            with svc.db.session() as s:
                repo.finish_attempt(s, attempt_id, "cancelled", run_time_s=outcome.wall_s)
                status = repo.get_job(s, msg.job_id).status
            if status in JobStatus.TERMINAL:
                finalize_job(svc, msg.job_id, msg.sweep_id, status, self.worker_id)
            return Decision.ACK
        if outcome.kind == "aborted":
            # Worker shutdown: hand the job back without charging an attempt.
            svc.state.decr_attempts(msg.job_id)
            with svc.db.session() as s:
                repo.finish_attempt(s, attempt_id, "requeued", error=outcome.error, run_time_s=outcome.wall_s)
                repo.requeue_running(s, msg.job_id)
            svc.state.set_job_status(msg.job_id, JobStatus.QUEUED, progress="0")
            return Decision.REQUEUE

        # error | crashed | timeout
        self.jobs_failed += 1
        error = outcome.error.strip()
        if attempt >= self.settings.max_attempts:
            return self._fail_permanently(msg, attempt, error, attempt_id, outcome.wall_s)
        log.warning("attempt failed; will retry", extra={"attempt": attempt, "kind": outcome.kind,
                                                         "error": error.splitlines()[0] if error else ""})
        with svc.db.session() as s:
            repo.finish_attempt(s, attempt_id, "retrying", error=error, run_time_s=outcome.wall_s)
            j = repo.get_job(s, msg.job_id)
            if j is not None and j.status == JobStatus.RUNNING:
                j.status = JobStatus.QUEUED
                j.error = error[:4000]
        svc.state.set_job_status(msg.job_id, JobStatus.QUEUED, progress="0", last_error=error.splitlines()[0][:300]
                                 if error else "", attempt=attempt)
        return Decision.REQUEUE

    def _succeed(self, msg: SimJobMsg, attempt: int, attempt_id: int, outcome: Outcome, queue_wait: float) -> Decision:
        svc = self.services
        t = outcome.result.get("timings", {})
        timings = {
            "queue_wait_s": queue_wait,
            "run_time_s": t.get("run_s"),
            "sim_time_s": t.get("sim_s"),
            "upload_time_s": t.get("upload_s"),
        }
        metrics = dict(outcome.result.get("metrics", {}))
        metrics.setdefault("num_samples", outcome.result.get("num_samples"))
        with svc.db.session() as s:
            recorded = repo.complete_job(s, msg.job_id, msg.sweep_id, metrics, outcome.result.get("files", []),
                                         self.worker_id, attempt, timings)
            repo.finish_attempt(s, attempt_id, "succeeded" if recorded else "duplicate",
                                run_time_s=t.get("run_s"), upload_time_s=t.get("upload_s"))
            final_status = JobStatus.DONE if recorded else repo.get_job(s, msg.job_id).status
        # Committed: now it is safe to publish status and (finally) acknowledge.
        finalize_job(svc, msg.job_id, msg.sweep_id, final_status, self.worker_id, attempt=attempt)
        self.jobs_done += 1
        log.info("job finished", extra={"recorded": recorded, "status": final_status, **{k: round(v, 3) for k, v in
                                                                                        timings.items() if v is not None}})
        return Decision.ACK

    def _fail_permanently(self, msg: SimJobMsg, attempt: int, error: str, attempt_id: Optional[int],
                          wall_s: Optional[float] = None) -> Decision:
        svc = self.services
        with svc.db.session() as s:
            changed = repo.fail_job(s, msg.job_id, error, attempt, self.worker_id)
            if attempt_id is None:
                attempt_id = repo.start_attempt(s, msg.job_id, attempt, self.worker_id, True)
            repo.finish_attempt(s, attempt_id, "dead_lettered", error=error, run_time_s=wall_s)
            status = JobStatus.FAILED if changed else repo.get_job(s, msg.job_id).status
        finalize_job(svc, msg.job_id, msg.sweep_id, status, self.worker_id,
                     error=error.splitlines()[0][:500] if error else None, attempt=attempt)
        log.error("job failed permanently; dead-lettering", extra={"attempt": attempt,
                                                                    "error": error.splitlines()[0] if error else ""})
        return Decision.DEAD_LETTER

    # ------------------------------------------------------------------ aggregation

    def process_aggregate(self, body: bytes, redelivered: bool = False) -> Decision:
        try:
            msg = decode_aggregate(body)
        except MessageDecodeError as exc:
            log.error("undecodable aggregate message", extra={"error": str(exc)})
            return Decision.DEAD_LETTER
        with log_context(sweep_id=msg.sweep_id, worker_id=self.worker_id):
            key = f"agg:{msg.sweep_id}:attempts"
            n = self.services.state.r.incr(key)
            self.services.state.r.expire(key, 3600)
            if n > self.settings.max_attempts * 2:
                log.error("aggregation keeps failing; dead-lettering")
                return Decision.DEAD_LETTER
            try:
                aggregate_sweep(self.services, msg.sweep_id)
            except Exception:
                log.exception("aggregation failed")
                return Decision.REQUEUE if n < self.settings.max_attempts else Decision.DEAD_LETTER
            self.services.state.r.delete(key)
            return Decision.ACK
