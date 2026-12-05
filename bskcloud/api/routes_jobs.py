"""Single simulations and job status/results."""

from __future__ import annotations

import copy
import random
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import ValidationError
from sqlalchemy import func, select

from ..completion import finalize_job
from ..db import repo
from ..db.models import Job, JobStatus, Result, SavedScenario
from ..scenarios import parse_scenario
from ..scenarios.models import DiagnosticScenario, StrictModel
from ..scenarios.sweeps import SweepExpansionError, set_path
from ..services import Services
from ..submission import NewRun, create_jobs
from .deps import Principal, current_user, get_services, submit_rate_limit
from .schemas import FileLink, JobCreated, JobResults, JobStatusOut, JobSummary, Page, SimulationRequest

router = APIRouter(prefix="/api/v1", tags=["simulations"])


def enforce_limits(scenario: StrictModel, services: Services) -> None:
    """Deployment limits on a single run (proposal 5.4: maximum simulated duration per job)."""
    s = services.settings
    if isinstance(scenario, DiagnosticScenario):
        if not s.allow_diagnostic_template:
            raise HTTPException(422, "the diagnostic template is disabled")
        return
    sim = scenario.simulation  # type: ignore[attr-defined]
    if sim.duration_s > s.max_duration_s:
        raise HTTPException(422,
                            f"simulation.duration_s {sim.duration_s:g} exceeds this deployment's limit of "
                            f"{s.max_duration_s:g} s")
    if sim.integration_steps > s.max_integration_steps:
        raise HTTPException(422,
                            f"{sim.integration_steps} integration steps exceeds the limit of "
                            f"{s.max_integration_steps}; increase simulation.step_s or shorten the run")


def enforce_quota(principal: Principal, services: Services, new_runs: int) -> None:
    with services.db.session() as s:
        active = repo.count_active_jobs(s, principal.id)
    if active + new_runs > principal.max_active_jobs:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            f"quota exceeded: {active} jobs already queued or running, limit {principal.max_active_jobs} "
            f"active jobs per user (requested {new_runs} more)",
        )


def file_links(services: Services, files: list[dict[str, Any]], prefix: str) -> list[FileLink]:
    ttl = services.settings.signed_url_ttl_s
    out = []
    for f in files:
        download_name = None if f["kind"] == "preview" else f"{prefix}-{f['name'].replace('/', '_')}"
        out.append(FileLink(name=f["name"], kind=f["kind"], content_type=f["content_type"], size=int(f.get("size", 0)),
                            url=services.storage.signed_url(f["key"], ttl, filename=download_name)))
    return out


def _owned_job(services: Services, principal: Principal, job_id: str) -> Job:
    with services.db.session() as s:
        job = repo.get_job(s, job_id)
    if job is None or (str(job.user_id) != principal.id and not principal.is_admin):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "job not found")
    return job


def _valid_uuid(value: str) -> str:
    import uuid

    try:
        return str(uuid.UUID(value))
    except ValueError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found") from None


@router.post("/simulations", status_code=status.HTTP_202_ACCEPTED, response_model=JobCreated)
def submit_simulation(body: SimulationRequest, request: Request, response: Response,
                      principal: Principal = Depends(current_user),
                      services: Services = Depends(get_services)) -> JobCreated:
    """Validate a scenario and queue one simulation run."""
    submit_rate_limit(principal, services)
    if body.scenario_id is not None:
        with services.db.session() as s:
            saved = s.get(SavedScenario, _valid_uuid(body.scenario_id))
            if saved is None or str(saved.user_id) != principal.id:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "saved scenario not found")
            data = copy.deepcopy(saved.params)
    else:
        data = body.scenario.model_dump(mode="json")  # type: ignore[union-attr]
    try:
        for path, value in body.overrides.items():
            if path == "template" or path.startswith("template."):
                raise SweepExpansionError("the template cannot be overridden")
            set_path(data, path, value)
        scenario = parse_scenario(data)
    except SweepExpansionError as exc:
        raise HTTPException(422, str(exc)) from None
    except ValidationError as exc:
        raise HTTPException(422,
                            [{"loc": list(e["loc"]), "msg": e["msg"]} for e in exc.errors()]) from None
    enforce_limits(scenario, services)
    enforce_quota(principal, services, 1)
    seed = body.seed if body.seed is not None else random.SystemRandom().randrange(2**31)
    run = NewRun(template=scenario.template, params=scenario.model_dump(mode="json"), seed=seed,
                 name=body.name or scenario.name, overrides=body.overrides or None)
    jobs, ok = create_jobs(services, principal.id, [run], trace_id=getattr(request.state, "request_id", None))
    job_id = str(jobs[0].id)
    response.headers["Location"] = f"/api/v1/jobs/{job_id}"
    return JobCreated(job_id=job_id, status=JobStatus.QUEUED, status_url=f"/api/v1/jobs/{job_id}",
                      results_url=f"/api/v1/jobs/{job_id}/results", queued=ok)


@router.get("/jobs/{job_id}", response_model=JobStatusOut)
def job_status(job_id: str, principal: Principal = Depends(current_user),
               services: Services = Depends(get_services)) -> JobStatusOut:
    """Live status. Served from Redis; PostgreSQL is only a fallback."""
    job_id = _valid_uuid(job_id)
    st = None
    try:
        st = services.state.get_job_status(job_id)
    except Exception:
        st = None
    if st and "status" in st and (st.get("user_id") == principal.id or principal.is_admin):
        return JobStatusOut(job_id=job_id, status=st["status"], progress=st.get("progress") or 0.0,
                            attempt=st.get("attempt"), sweep_id=st.get("sweep_id"), worker=st.get("worker"),
                            error=st.get("error") or None, last_error=st.get("last_error") or None,
                            updated_at=st.get("updated_at"), source="redis")
    job = _owned_job(services, principal, job_id)
    try:  # re-seed the cache so the next poll is served from Redis
        services.state.init_jobs([(job_id, str(job.sweep_id) if job.sweep_id else None)], status=job.status,
                                 user_id=str(job.user_id))
    except Exception:
        pass
    return JobStatusOut(job_id=job_id, status=job.status, progress=1.0 if job.status == JobStatus.DONE else 0.0,
                        attempt=job.attempts, sweep_id=str(job.sweep_id) if job.sweep_id else None,
                        worker=job.worker_id, error=job.error, source="database")


@router.get("/jobs/{job_id}/results", response_model=JobResults)
def job_results(job_id: str, principal: Principal = Depends(current_user),
                services: Services = Depends(get_services)) -> JobResults:
    """Result summary from PostgreSQL plus short-lived signed URLs to the output files."""
    job = _owned_job(services, principal, _valid_uuid(job_id))
    with services.db.session() as s:
        result = s.get(Result, str(job.id))
    if job.status != JobStatus.DONE or result is None:
        raise HTTPException(status.HTTP_409_CONFLICT, f"job is {job.status}; results are available when it is DONE")
    return JobResults(
        job_id=str(job.id), status=job.status, template=job.template, name=job.name, seed=job.seed,
        sweep_id=str(job.sweep_id) if job.sweep_id else None, run_index=job.run_index, scenario=job.params,
        overrides=job.overrides, metrics=result.metrics,
        files=file_links(services, result.files, str(job.id)[:8]),
        timings={"queue_wait_s": job.queue_wait_s, "run_time_s": job.run_time_s, "sim_time_s": job.sim_time_s,
                 "upload_time_s": job.upload_time_s},
        attempts=job.attempts, worker_id=job.worker_id, created_at=job.created_at, finished_at=job.finished_at,
        url_expires_in_s=services.settings.signed_url_ttl_s,
    )


@router.get("/jobs/{job_id}/scenario")
def job_scenario(job_id: str, principal: Principal = Depends(current_user),
                 services: Services = Depends(get_services)) -> dict[str, Any]:
    job = _owned_job(services, principal, _valid_uuid(job_id))
    return {"job_id": str(job.id), "seed": job.seed, "scenario": job.params, "overrides": job.overrides}


@router.post("/jobs/{job_id}/rerun", status_code=status.HTTP_202_ACCEPTED, response_model=JobCreated)
def rerun_job(job_id: str, request: Request, principal: Principal = Depends(current_user),
              services: Services = Depends(get_services)) -> JobCreated:
    """Re-run any job (including one Monte Carlo sample) with identical inputs and seed."""
    submit_rate_limit(principal, services)
    job = _owned_job(services, principal, _valid_uuid(job_id))
    enforce_quota(principal, services, 1)
    run = NewRun(template=job.template, params=job.params, seed=job.seed, name=f"rerun of {job.name}"[:200],
                 overrides=job.overrides)
    jobs, ok = create_jobs(services, principal.id, [run], trace_id=getattr(request.state, "request_id", None))
    new_id = str(jobs[0].id)
    return JobCreated(job_id=new_id, status=JobStatus.QUEUED, status_url=f"/api/v1/jobs/{new_id}",
                      results_url=f"/api/v1/jobs/{new_id}/results", queued=ok)


@router.delete("/jobs/{job_id}")
def cancel_job(job_id: str, principal: Principal = Depends(current_user),
               services: Services = Depends(get_services)) -> dict[str, Any]:
    job = _owned_job(services, principal, _valid_uuid(job_id))
    with services.db.session() as s:
        cancelled = repo.cancel_jobs(s, [str(job.id)])
    if cancelled:
        services.state.request_cancel(cancelled)
        finalize_job(services, str(job.id), str(job.sweep_id) if job.sweep_id else None, JobStatus.CANCELLED, "api")
    return {"job_id": str(job.id), "cancelled": bool(cancelled)}


@router.get("/jobs", response_model=Page)
def list_jobs(principal: Principal = Depends(current_user), services: Services = Depends(get_services),
              status_filter: Optional[str] = Query(None, alias="status"),
              include_sweeps: bool = Query(False, description="include jobs that belong to sweeps"),
              limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0)) -> Page:
    with services.db.session() as s:
        q = select(Job).where(Job.user_id == principal.id)
        if not include_sweeps:
            q = q.where(Job.sweep_id.is_(None))
        if status_filter:
            q = q.where(Job.status == status_filter.upper())
        total = s.scalar(select(func.count()).select_from(q.subquery())) or 0
        jobs = list(s.scalars(q.order_by(Job.created_at.desc()).limit(limit).offset(offset)))
    return Page(items=[job_summary(j) for j in jobs], total=int(total), limit=limit, offset=offset)


def job_summary(j: Job, metrics: Optional[dict] = None) -> JobSummary:
    return JobSummary(
        job_id=str(j.id), name=j.name, template=j.template, status=j.status,
        sweep_id=str(j.sweep_id) if j.sweep_id else None, run_index=j.run_index, seed=j.seed, attempts=j.attempts,
        error=j.error, overrides=j.overrides, metrics=metrics, created_at=j.created_at, started_at=j.started_at,
        finished_at=j.finished_at, queue_wait_s=j.queue_wait_s, run_time_s=j.run_time_s, sim_time_s=j.sim_time_s,
        upload_time_s=j.upload_time_s, worker_id=j.worker_id,
    )
