"""Data-access functions.

The idempotency rules from the proposal (section 5.4) live here:

* A job's final status is written with a *conditional* UPDATE
  (``WHERE status NOT IN terminal``). Under PostgreSQL's READ COMMITTED
  isolation a concurrent duplicate blocks on the row lock, re-evaluates the
  WHERE clause after the first commit, and updates zero rows.
* The result row is inserted in the same transaction, only if that UPDATE
  changed the row, and ``results.job_id`` is the primary key as a backstop.
"""

from __future__ import annotations

import datetime as dt
import hashlib
from typing import Any, Iterable, Optional, Sequence

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from .models import Job, JobAttempt, JobStatus, Result, SavedScenario, Sweep, SweepStatus, User, utcnow


def hash_api_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


# --------------------------------------------------------------------------- users


def get_user_by_key(s: Session, api_key: str) -> Optional[User]:
    return s.scalar(select(User).where(User.api_key_hash == hash_api_key(api_key)))


def ensure_user(s: Session, name: str, api_key: str, role: str = "user") -> User:
    """Create the user if missing; (re)binds the given API key to it."""
    user = s.scalar(select(User).where(User.name == name))
    h = hash_api_key(api_key)
    if user is None:
        other = s.scalar(select(User).where(User.api_key_hash == h))
        if other is not None:
            return other
        user = User(name=name, api_key_hash=h, api_key_prefix=api_key[:8], role=role)
        s.add(user)
        s.flush()
    elif user.api_key_hash != h:
        user.api_key_hash = h
        user.api_key_prefix = api_key[:8]
    if role == "admin" and user.role != "admin":
        user.role = "admin"
    return user


# --------------------------------------------------------------------------- jobs


def count_active_jobs(s: Session, user_id: str) -> int:
    return int(
        s.scalar(select(func.count()).select_from(Job).where(Job.user_id == user_id,
                                                             Job.status.in_(JobStatus.ACTIVE))) or 0
    )


def mark_published(s: Session, job_ids: Sequence[str]) -> None:
    now = utcnow()
    for chunk_start in range(0, len(job_ids), 500):
        chunk = list(job_ids[chunk_start:chunk_start + 500])
        s.execute(update(Job).where(Job.id.in_(chunk), Job.published_at.is_(None)).values(published_at=now))


def unpublished_jobs(s: Session, older_than: dt.datetime, limit: int = 500) -> list[Job]:
    return list(
        s.scalars(
            select(Job)
            .where(Job.status == JobStatus.QUEUED, Job.published_at.is_(None), Job.created_at < older_than)
            .order_by(Job.created_at)
            .limit(limit)
        )
    )


def get_job(s: Session, job_id: str) -> Optional[Job]:
    return s.get(Job, job_id)


def mark_running(s: Session, job_id: str, worker_id: str, attempt: int, started_at: dt.datetime) -> bool:
    """Move a job to RUNNING unless it is already terminal. Returns False if terminal."""
    res = s.execute(
        update(Job)
        .where(Job.id == job_id, Job.status.in_(JobStatus.ACTIVE))
        .values(status=JobStatus.RUNNING, worker_id=worker_id, attempts=attempt, started_at=started_at)
    )
    return res.rowcount == 1


def requeue_running(s: Session, job_id: str) -> None:
    s.execute(update(Job).where(Job.id == job_id, Job.status == JobStatus.RUNNING).values(status=JobStatus.QUEUED))


def complete_job(
    s: Session,
    job_id: str,
    sweep_id: Optional[str],
    metrics: dict[str, Any],
    files: list[dict[str, Any]],
    worker_id: str,
    attempt: int,
    timings: dict[str, Optional[float]],
) -> bool:
    """Record a successful run exactly once. Returns True if this call recorded it."""
    now = utcnow()
    res = s.execute(
        update(Job)
        .where(Job.id == job_id, Job.status.not_in(JobStatus.TERMINAL))
        .values(
            status=JobStatus.DONE,
            finished_at=now,
            error=None,
            worker_id=worker_id,
            attempts=attempt,
            queue_wait_s=timings.get("queue_wait_s"),
            run_time_s=timings.get("run_time_s"),
            sim_time_s=timings.get("sim_time_s"),
            upload_time_s=timings.get("upload_time_s"),
        )
    )
    if res.rowcount != 1:
        return False
    s.add(
        Result(
            job_id=job_id,
            sweep_id=sweep_id,
            metrics=metrics,
            files=files,
            final_pointing_error_deg=_as_float(metrics.get("final_pointing_error_deg")),
            wheel_saturated=metrics.get("wheel_saturated"),
            final_altitude_km=_as_float(metrics.get("final_altitude_km")),
            worker_id=worker_id,
            attempt=attempt,
        )
    )
    s.flush()
    return True


def fail_job(s: Session, job_id: str, error: str, attempt: int, worker_id: Optional[str] = None) -> bool:
    res = s.execute(
        update(Job)
        .where(Job.id == job_id, Job.status.not_in(JobStatus.TERMINAL))
        .values(status=JobStatus.FAILED, error=error[:4000], finished_at=utcnow(), attempts=attempt,
                worker_id=worker_id)
    )
    return res.rowcount == 1


def cancel_jobs(s: Session, job_ids: Iterable[str]) -> list[str]:
    ids = list(job_ids)
    if not ids:
        return []
    cancelled = list(
        s.scalars(select(Job.id).where(Job.id.in_(ids), Job.status.in_(JobStatus.ACTIVE)))
    )
    if cancelled:
        s.execute(
            update(Job)
            .where(Job.id.in_(cancelled), Job.status.in_(JobStatus.ACTIVE))
            .values(status=JobStatus.CANCELLED, finished_at=utcnow(), error="cancelled by user")
        )
    return cancelled


def start_attempt(s: Session, job_id: str, attempt: int, worker_id: str, redelivered: bool) -> int:
    # An earlier attempt still marked running never finished: its worker died (SIGKILL,
    # OOM, lost node) and the broker redelivered the message. Record it as lost.
    # A concurrent duplicate that is in fact still running overwrites this when it finishes.
    s.execute(
        update(JobAttempt)
        .where(JobAttempt.job_id == job_id, JobAttempt.outcome == "running", JobAttempt.finished_at.is_(None))
        .values(outcome="lost", finished_at=utcnow(), error="worker stopped before finishing (redelivered)")
    )
    row = JobAttempt(job_id=job_id, attempt=attempt, worker_id=worker_id, redelivered=redelivered)
    s.add(row)
    s.flush()
    return row.id


def finish_attempt(s: Session, attempt_id: Optional[int], outcome: str, error: Optional[str] = None,
                   run_time_s: Optional[float] = None, upload_time_s: Optional[float] = None) -> None:
    if attempt_id is None:
        return
    s.execute(
        update(JobAttempt)
        .where(JobAttempt.id == attempt_id)
        .values(outcome=outcome, error=(error or None) and error[:4000], finished_at=utcnow(),
                run_time_s=run_time_s, upload_time_s=upload_time_s)
    )


# --------------------------------------------------------------------------- sweeps


def sweep_status_counts(s: Session, sweep_id: str) -> dict[str, int]:
    rows = s.execute(
        select(Job.status, func.count()).where(Job.sweep_id == sweep_id).group_by(Job.status)
    ).all()
    return {status: int(n) for status, n in rows}


def sweep_terminal_job_ids(s: Session, sweep_id: str) -> dict[str, list[str]]:
    rows = s.execute(
        select(Job.id, Job.status).where(Job.sweep_id == sweep_id, Job.status.in_(JobStatus.TERMINAL))
    ).all()
    out: dict[str, list[str]] = {k: [] for k in JobStatus.TERMINAL}
    for jid, status in rows:
        out[status].append(str(jid))
    return out


def sweep_results(s: Session, sweep_id: str) -> list[tuple[Job, Optional[Result]]]:
    rows = s.execute(
        select(Job, Result).outerjoin(Result, Result.job_id == Job.id).where(Job.sweep_id == sweep_id)
        .order_by(Job.run_index)
    ).all()
    return [(j, r) for j, r in rows]


def set_sweep_status(s: Session, sweep_id: str, status: str, only_from: Optional[Sequence[str]] = None) -> bool:
    stmt = update(Sweep).where(Sweep.id == sweep_id)
    if only_from:
        stmt = stmt.where(Sweep.status.in_(list(only_from)))
    values: dict[str, Any] = {"status": status}
    if status in SweepStatus.TERMINAL:
        values["completed_at"] = utcnow()
    return s.execute(stmt.values(**values)).rowcount == 1


def sweeps_needing_aggregation(s: Session, finished_before: dt.datetime, limit: int = 50) -> list[Sweep]:
    """Sweeps whose jobs are all terminal (the last one before ``finished_before``) but lack a summary."""
    active = (
        select(Job.id)
        .where(Job.sweep_id == Sweep.id, Job.status.in_(JobStatus.ACTIVE))
        .exists()
    )
    recent = (
        select(Job.id)
        .where(Job.sweep_id == Sweep.id, Job.finished_at >= finished_before)
        .exists()
    )
    return list(
        s.scalars(
            select(Sweep)
            .where(Sweep.status.in_([SweepStatus.QUEUED, SweepStatus.RUNNING, SweepStatus.AGGREGATING,
                                     SweepStatus.CANCELLED]),
                   Sweep.summary.is_(None), ~active, ~recent)
            .limit(limit)
        )
    )


def active_sweeps(s: Session, limit: int = 200) -> list[Sweep]:
    return list(
        s.scalars(select(Sweep).where(Sweep.status.in_([SweepStatus.QUEUED, SweepStatus.RUNNING])).limit(limit))
    )


# --------------------------------------------------------------------------- scenarios


def list_saved_scenarios(s: Session, user_id: str) -> list[SavedScenario]:
    return list(
        s.scalars(select(SavedScenario).where(SavedScenario.user_id == user_id).order_by(SavedScenario.created_at.desc()))
    )


def _as_float(x: Any) -> Optional[float]:
    try:
        return None if x is None else float(x)
    except (TypeError, ValueError):
        return None
