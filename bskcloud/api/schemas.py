"""Request and response bodies of the public REST API."""

from __future__ import annotations

import datetime as dt
from typing import Any, Optional

from pydantic import BaseModel, Field, model_validator

from ..scenarios.models import Scenario


class SimulationRequest(BaseModel):
    """Submit one run: an inline scenario, or a saved scenario plus overrides."""

    scenario: Optional[Scenario] = None
    scenario_id: Optional[str] = None
    overrides: dict[str, Any] = Field(default_factory=dict, description="Dotted-path overrides, e.g. {'orbit.inc_deg': 98}")
    seed: Optional[int] = Field(None, ge=0, le=2**31 - 1)
    name: Optional[str] = Field(None, max_length=200)

    @model_validator(mode="after")
    def _one_source(self) -> "SimulationRequest":
        if (self.scenario is None) == (self.scenario_id is None):
            raise ValueError("give exactly one of 'scenario' or 'scenario_id'")
        return self


class JobCreated(BaseModel):
    job_id: str
    status: str
    status_url: str
    results_url: str
    queued: bool = Field(True, description="False if the broker was unavailable; the job will be published shortly")


class SweepCreated(BaseModel):
    sweep_id: str
    total_runs: int
    status: str
    status_url: str
    results_url: str
    queued: bool = True


class SweepPreview(BaseModel):
    total_runs: int
    runs: list[dict[str, Any]]


class JobStatusOut(BaseModel):
    job_id: str
    status: str
    progress: float = 0.0
    attempt: Optional[int] = None
    sweep_id: Optional[str] = None
    worker: Optional[str] = None
    error: Optional[str] = None
    last_error: Optional[str] = None
    updated_at: Optional[float] = None
    source: str = Field("redis", description="redis (live cache) or database (fallback)")


class SweepStatusOut(BaseModel):
    sweep_id: str
    name: Optional[str] = None
    kind: Optional[str] = None
    template: Optional[str] = None
    status: str
    total: int
    done: int
    failed: int
    cancelled: int
    running: int
    queued: int
    progress: float
    created_at: Optional[float] = None
    started_at: Optional[float] = None
    finished_at: Optional[float] = None
    source: str = "redis"


class FileLink(BaseModel):
    name: str
    kind: str
    content_type: str
    size: int
    url: str


class JobResults(BaseModel):
    job_id: str
    status: str
    template: str
    name: str
    seed: int
    sweep_id: Optional[str]
    run_index: int
    scenario: dict[str, Any]
    overrides: Optional[dict[str, Any]]
    metrics: dict[str, Any]
    files: list[FileLink]
    timings: dict[str, Optional[float]]
    attempts: int
    worker_id: Optional[str]
    created_at: dt.datetime
    finished_at: Optional[dt.datetime]
    url_expires_in_s: int


class JobSummary(BaseModel):
    job_id: str
    name: str
    template: str
    status: str
    sweep_id: Optional[str]
    run_index: int
    seed: int
    attempts: int
    error: Optional[str]
    overrides: Optional[dict[str, Any]] = None
    metrics: Optional[dict[str, Any]] = None
    created_at: dt.datetime
    started_at: Optional[dt.datetime]
    finished_at: Optional[dt.datetime]
    queue_wait_s: Optional[float]
    run_time_s: Optional[float]
    sim_time_s: Optional[float]
    upload_time_s: Optional[float]
    worker_id: Optional[str]


class Page(BaseModel):
    items: list[Any]
    total: int
    limit: int
    offset: int


class SweepResults(BaseModel):
    sweep_id: str
    status: str
    summary: Optional[dict[str, Any]]
    files: list[FileLink]
    url_expires_in_s: int


class SavedScenarioIn(BaseModel):
    name: str = Field(..., max_length=200)
    scenario: Scenario


class SavedScenarioOut(BaseModel):
    id: str
    name: str
    template: str
    scenario: dict[str, Any]
    created_at: dt.datetime


class UserCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_.@-]+$")
    role: str = Field("user", pattern="^(user|admin)$")
    max_runs_per_sweep: Optional[int] = Field(None, ge=1)
    max_active_jobs: Optional[int] = Field(None, ge=1)
    rate_limit_per_minute: Optional[int] = Field(None, ge=1)


class UserCreated(BaseModel):
    id: str
    name: str
    role: str
    api_key: str = Field(..., description="Shown once; store it securely")


class ValidationResult(BaseModel):
    valid: bool
    scenario: Optional[dict[str, Any]] = None
    errors: list[dict[str, Any]] = Field(default_factory=list)
    derived: dict[str, Any] = Field(default_factory=dict)
