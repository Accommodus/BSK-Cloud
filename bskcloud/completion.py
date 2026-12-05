"""Shared bookkeeping for a job that reached a terminal state.

Used by workers (normal completion and duplicate deliveries) and by the API
(cancellation). Every step is idempotent, so calling it again for the same job
is always safe.
"""

from __future__ import annotations

import logging
import time
from typing import Optional

from .db import repo
from .db.models import JobStatus, Sweep, SweepStatus
from .services import Services

log = logging.getLogger(__name__)

_OUTCOME = {JobStatus.DONE: "done", JobStatus.FAILED: "failed", JobStatus.CANCELLED: "cancelled"}


def finalize_job(services: Services, job_id: str, sweep_id: Optional[str], status: str, requested_by: str,
                 error: Optional[str] = None, attempt: Optional[int] = None) -> bool:
    """Publish the terminal status to Redis and count the job toward its sweep.

    Returns True if this call triggered sweep aggregation.
    """
    if status not in JobStatus.TERMINAL:
        raise ValueError(f"{status} is not terminal")
    fields = {"finished_at": f"{time.time():.3f}", "error": error, "attempt": attempt}
    if status == JobStatus.DONE:
        fields["progress"] = "1.0"
    services.state.set_job_status(job_id, status, **fields)
    if not sweep_id:
        return False

    res = services.state.record_completion(sweep_id, job_id, _OUTCOME[status])
    if res.total < 0:
        # Redis lost the sweep (restart without persistence). Fall back to the
        # database; the reconciler will rebuild the Redis counters.
        with services.db.session() as s:
            counts = repo.sweep_status_counts(s, sweep_id)
        complete = sum(counts.get(st, 0) for st in JobStatus.ACTIVE) == 0
    else:
        complete = res.sweep_complete
    if not complete:
        return False

    if not res.newly_counted:
        # Redelivery of an already-counted job: only re-trigger if the sweep was
        # never summarized (the triggering worker may have died before publishing).
        with services.db.session() as s:
            sweep = s.get(Sweep, sweep_id)
            if sweep is None or sweep.summary is not None:
                return False

    with services.db.session() as s:
        changed = repo.set_sweep_status(s, sweep_id, SweepStatus.AGGREGATING,
                                        only_from=[SweepStatus.QUEUED, SweepStatus.RUNNING])
    if changed:  # a CANCELLED sweep keeps its status but still gets a summary
        services.state.set_sweep_status(sweep_id, "AGGREGATING")
    services.queue.publish_aggregate(sweep_id, requested_by)
    log.info("sweep complete; aggregation requested", extra={"sweep_id": sweep_id, "total": res.total})
    return True
