"""PostgreSQL schema (SQLAlchemy 2.0 ORM).

Durable records live here: users, saved scenarios, sweeps, jobs, per-run
result summaries and an append-only log of execution attempts. Fast-changing
state (live status, progress, counters) lives in Redis instead.

Types are portable so the unit tests can run against SQLite; on PostgreSQL
JSON columns become JSONB and UUIDs are native.
"""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Any, Optional

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

JSONType = JSON().with_variant(JSONB(), "postgresql")


def utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def new_id() -> str:
    return str(uuid.uuid4())


class JobStatus:
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    DONE = "DONE"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    TERMINAL = (DONE, FAILED, CANCELLED)
    ACTIVE = (QUEUED, RUNNING)


class SweepStatus:
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    AGGREGATING = "AGGREGATING"
    DONE = "DONE"
    CANCELLED = "CANCELLED"
    TERMINAL = (DONE, CANCELLED)


class Base(DeclarativeBase):
    type_annotation_map = {dict[str, Any]: JSONType, list[Any]: JSONType}


class TZDateTime(DateTime):
    """DateTime that always round-trips as timezone-aware UTC (SQLite drops tzinfo)."""

    cache_ok = True

    def __init__(self) -> None:
        super().__init__(timezone=True)

    def result_processor(self, dialect, coltype):  # type: ignore[override]
        parent = super().result_processor(dialect, coltype)

        def process(value):
            if parent is not None:
                value = parent(value)
            if isinstance(value, dt.datetime) and value.tzinfo is None:
                value = value.replace(tzinfo=dt.timezone.utc)
            return value

        return process


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    api_key_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    api_key_prefix: Mapped[str] = mapped_column(String(12))
    role: Mapped[str] = mapped_column(String(16), default="user")  # user | admin
    disabled: Mapped[bool] = mapped_column(Boolean, default=False)
    # Per-user overrides of the deployment-wide limits (NULL = use the default).
    max_runs_per_sweep: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    max_active_jobs: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    rate_limit_per_minute: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(TZDateTime(), default=utcnow)


class SavedScenario(Base):
    __tablename__ = "scenarios"

    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    template: Mapped[str] = mapped_column(String(32))
    params: Mapped[dict[str, Any]] = mapped_column(JSONType)
    created_at: Mapped[dt.datetime] = mapped_column(TZDateTime(), default=utcnow)


class Sweep(Base):
    __tablename__ = "sweeps"

    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(16))  # grid | monte_carlo
    template: Mapped[str] = mapped_column(String(32))
    spec: Mapped[dict[str, Any]] = mapped_column(JSONType)
    seed: Mapped[int] = mapped_column(BigInteger, default=0)
    total_runs: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16), default=SweepStatus.QUEUED, index=True)
    done_count: Mapped[int] = mapped_column(Integer, default=0)
    failed_count: Mapped[int] = mapped_column(Integer, default=0)
    cancelled_count: Mapped[int] = mapped_column(Integer, default=0)
    summary: Mapped[Optional[dict[str, Any]]] = mapped_column(JSONType, nullable=True)
    summary_files: Mapped[Optional[list[Any]]] = mapped_column(JSONType, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(TZDateTime(), default=utcnow)
    completed_at: Mapped[Optional[dt.datetime]] = mapped_column(TZDateTime(), nullable=True)


class Job(Base):
    __tablename__ = "jobs"

    id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    sweep_id: Mapped[Optional[str]] = mapped_column(ForeignKey("sweeps.id", ondelete="CASCADE"), nullable=True)
    run_index: Mapped[int] = mapped_column(Integer, default=0)
    template: Mapped[str] = mapped_column(String(32))
    name: Mapped[str] = mapped_column(String(200), default="")
    params: Mapped[dict[str, Any]] = mapped_column(JSONType)
    overrides: Mapped[Optional[dict[str, Any]]] = mapped_column(JSONType, nullable=True)
    seed: Mapped[int] = mapped_column(BigInteger, default=0)
    priority: Mapped[int] = mapped_column(Integer, default=5)
    status: Mapped[str] = mapped_column(String(16), default=JobStatus.QUEUED)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    output_prefix: Mapped[str] = mapped_column(String(200), default="")
    worker_id: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    trace_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(TZDateTime(), default=utcnow)
    # Transactional-outbox marker: NULL until the queue confirmed the message.
    published_at: Mapped[Optional[dt.datetime]] = mapped_column(TZDateTime(), nullable=True)
    started_at: Mapped[Optional[dt.datetime]] = mapped_column(TZDateTime(), nullable=True)
    finished_at: Mapped[Optional[dt.datetime]] = mapped_column(TZDateTime(), nullable=True)
    # Latency breakdown of the successful attempt.
    queue_wait_s: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    run_time_s: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    sim_time_s: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    upload_time_s: Mapped[Optional[float]] = mapped_column(Float, nullable=True)

    __table_args__ = (
        Index("ix_jobs_sweep_status", "sweep_id", "status"),
        Index("ix_jobs_user_created", "user_id", "created_at"),
        Index("ix_jobs_status_published", "status", "published_at"),
    )


class Result(Base):
    """Exactly one row per successfully completed job (job_id is the primary key)."""

    __tablename__ = "results"

    job_id: Mapped[str] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), primary_key=True)
    sweep_id: Mapped[Optional[str]] = mapped_column(Uuid(as_uuid=False), nullable=True, index=True)
    metrics: Mapped[dict[str, Any]] = mapped_column(JSONType)
    files: Mapped[list[Any]] = mapped_column(JSONType)
    # Promoted metrics for convenient SQL ("all runs in sweep 12 that saturated a wheel").
    final_pointing_error_deg: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    wheel_saturated: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    final_altitude_km: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    worker_id: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[dt.datetime] = mapped_column(TZDateTime(), default=utcnow)


class JobAttempt(Base):
    """Append-only log of every delivery a worker processed (for fault-tolerance analysis)."""

    __tablename__ = "job_attempts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_id: Mapped[str] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    attempt: Mapped[int] = mapped_column(Integer)
    worker_id: Mapped[str] = mapped_column(String(200))
    redelivered: Mapped[bool] = mapped_column(Boolean, default=False)
    # running | succeeded | failed | retrying | dead_lettered | duplicate | cancelled | requeued
    outcome: Mapped[str] = mapped_column(String(20), default="running")
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    started_at: Mapped[dt.datetime] = mapped_column(TZDateTime(), default=utcnow)
    finished_at: Mapped[Optional[dt.datetime]] = mapped_column(TZDateTime(), nullable=True)
    run_time_s: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    upload_time_s: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
