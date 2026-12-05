"""Job creation and publishing (shared by the API and the reconciler).

Order of operations for a submission (proposal section 5.1, steps 2-3):

1. Seed Redis with ``QUEUED`` status (before anything can start running).
2. Insert the sweep/job rows in ONE PostgreSQL transaction.
3. Publish one protobuf ``SimJob`` per run with publisher confirms.
4. Stamp ``published_at`` on the rows (transactional-outbox marker).

If the API dies or the broker is unavailable between steps 2 and 4, the jobs
stay ``QUEUED`` with ``published_at IS NULL`` and the reconciler republishes
them. Republishing a job that *was* delivered is harmless because job
execution is idempotent.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from typing import Any, Optional, Sequence

from .db import repo
from .db.models import Job, Sweep, SweepStatus
from .messages import SimJobMsg, encode_simjob
from .queue import OutgoingMessage
from .services import Services

log = logging.getLogger(__name__)

PRIORITY_SINGLE = 5  # interactive single runs jump ahead of large sweeps
PRIORITY_SWEEP = 1


@dataclass
class NewRun:
    template: str
    params: dict[str, Any]
    seed: int
    name: str = ""
    run_index: int = 0
    overrides: Optional[dict[str, Any]] = None


def job_message(job: Job) -> OutgoingMessage:
    msg = SimJobMsg(
        job_id=str(job.id),
        template=job.template,
        params=job.params,
        seed=int(job.seed),
        sweep_id=str(job.sweep_id) if job.sweep_id else None,
        run_index=job.run_index,
        output_prefix=job.output_prefix,
        submitted_at_ms=int(job.created_at.timestamp() * 1000),
        user_id=str(job.user_id),
        trace_id=job.trace_id or "",
    )
    return OutgoingMessage(
        body=encode_simjob(msg),
        routing_key="",  # filled by publish_jobs
        priority=job.priority,
        message_id=str(job.id),
        headers={"sweep_id": msg.sweep_id or "", "run_index": job.run_index},
    )


def publish_jobs(services: Services, jobs: Sequence[Job]) -> bool:
    """Publish jobs and mark them published. Returns False if the broker failed."""
    messages = []
    for job in jobs:
        m = job_message(job)
        m.routing_key = services.settings.jobs_queue
        messages.append(m)
    try:
        for start in range(0, len(messages), 200):
            batch_jobs = jobs[start:start + 200]
            services.queue.publish(messages[start:start + 200])
            with services.db.session() as s:
                repo.mark_published(s, [str(j.id) for j in batch_jobs])
    except Exception:
        log.exception("publishing jobs failed; the reconciler will republish them", extra={"jobs": len(jobs)})
        return False
    return True


def create_jobs(
    services: Services,
    user_id: str,
    runs: Sequence[NewRun],
    sweep: Optional[Sweep] = None,
    trace_id: Optional[str] = None,
) -> tuple[list[Job], bool]:
    """Persist and enqueue runs. Returns (jobs, published_ok)."""
    priority = PRIORITY_SWEEP if sweep is not None else PRIORITY_SINGLE
    sweep_id = str(sweep.id) if sweep is not None else None
    jobs: list[Job] = []
    for run in runs:
        job_id = str(uuid.uuid4())
        jobs.append(
            Job(
                id=job_id,
                user_id=user_id,
                sweep_id=sweep_id,
                run_index=run.run_index,
                template=run.template,
                name=run.name[:200],
                params=run.params,
                overrides=run.overrides,
                seed=int(run.seed),
                priority=priority,
                output_prefix=f"jobs/{job_id}/",
                trace_id=trace_id,
            )
        )

    # 1. Redis first, so a fast worker's RUNNING is never overwritten by QUEUED.
    if sweep is not None:
        services.state.init_sweep(sweep_id, len(jobs), user_id, name=sweep.name, kind=sweep.kind,
                                  template=sweep.template)
    services.state.init_jobs([(str(j.id), sweep_id) for j in jobs], user_id=user_id)

    # 2. One transaction for the sweep and all of its jobs.
    with services.db.session() as s:
        if sweep is not None:
            sweep.status = SweepStatus.QUEUED
            s.add(sweep)
            s.flush()
        s.add_all(jobs)

    # 3 + 4. Publish and stamp published_at.
    ok = publish_jobs(services, jobs)
    return jobs, ok
