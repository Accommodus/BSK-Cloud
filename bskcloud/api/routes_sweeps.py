"""Parameter sweeps and Monte Carlo studies (fan-out / fan-in)."""

from __future__ import annotations

import uuid
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy import func, select

from ..completion import finalize_job
from ..db import repo
from ..db.models import Job, JobAttempt, JobStatus, Result, Sweep, SweepStatus
from ..scenarios.sweeps import SweepExpansionError, SweepRequest, expand_sweep
from ..services import Services
from ..submission import NewRun, create_jobs
from .deps import Principal, current_user, get_services, submit_rate_limit
from .routes_jobs import enforce_limits, enforce_quota, file_links, job_summary
from .schemas import Page, SweepCreated, SweepPreview, SweepResults, SweepStatusOut

router = APIRouter(prefix="/api/v1", tags=["sweeps"])


def _uuid(v: str) -> str:
    try:
        return str(uuid.UUID(v))
    except ValueError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "sweep not found") from None


def _owned_sweep(services: Services, principal: Principal, sweep_id: str) -> Sweep:
    with services.db.session() as s:
        sweep = s.get(Sweep, _uuid(sweep_id))
    if sweep is None or (str(sweep.user_id) != principal.id and not principal.is_admin):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "sweep not found")
    return sweep


@router.post("/sweeps", status_code=status.HTTP_202_ACCEPTED, response_model=SweepCreated | SweepPreview)
def submit_sweep(body: SweepRequest, request: Request, response: Response,
                 dry_run: bool = Query(False, description="expand and validate only; nothing is queued"),
                 principal: Principal = Depends(current_user),
                 services: Services = Depends(get_services)):
    """Fan a base scenario out into many independent runs.

    The run count is capped per user *before* anything is generated, every
    generated scenario is validated, and the user's active-job quota is
    checked, so one bad request cannot flood the queue.
    """
    if not dry_run:
        submit_rate_limit(principal, services)
    if body.total_runs > principal.max_runs_per_sweep:
        raise HTTPException(422,
                            f"sweep would create {body.total_runs} runs; your limit is "
                            f"{principal.max_runs_per_sweep} runs per sweep")
    enforce_limits(body.base, services)
    try:
        runs = expand_sweep(body, principal.max_runs_per_sweep)
    except SweepExpansionError as exc:
        raise HTTPException(422,
                            {"message": str(exc), "invalid_runs": exc.errors}) from None
    for r in runs:
        enforce_limits(r.scenario, services)  # dispersions may lengthen individual runs
    if dry_run:
        response.status_code = status.HTTP_200_OK
        return SweepPreview(total_runs=len(runs), runs=[{"run_index": r.index, "seed": r.seed,
                                                         "overrides": r.overrides} for r in runs[:50]])
    enforce_quota(principal, services, len(runs))

    sweep = Sweep(id=str(uuid.uuid4()), user_id=principal.id, name=body.name, kind=body.kind,
                  template=body.base.template, spec=body.model_dump(mode="json"), seed=body.seed,
                  total_runs=len(runs), status=SweepStatus.QUEUED)
    new_runs = [
        NewRun(template=r.scenario.template, params=r.scenario.model_dump(mode="json"), seed=r.seed,
               name=f"{body.name} #{r.index}", run_index=r.index, overrides=r.overrides)
        for r in runs
    ]
    _, ok = create_jobs(services, principal.id, new_runs, sweep=sweep,
                        trace_id=getattr(request.state, "request_id", None))
    sid = str(sweep.id)
    response.headers["Location"] = f"/api/v1/sweeps/{sid}"
    return SweepCreated(sweep_id=sid, total_runs=len(runs), status=SweepStatus.QUEUED,
                        status_url=f"/api/v1/sweeps/{sid}", results_url=f"/api/v1/sweeps/{sid}/results", queued=ok)


@router.get("/sweeps/{sweep_id}", response_model=SweepStatusOut)
def sweep_status(sweep_id: str, principal: Principal = Depends(current_user),
                 services: Services = Depends(get_services)) -> SweepStatusOut:
    """Live sweep progress, served from the Redis completion sets."""
    sid = _uuid(sweep_id)
    st = None
    try:
        st = services.state.get_sweep_status(sid)
    except Exception:
        st = None
    if st and (st.get("user_id") == principal.id or principal.is_admin):
        total = st["total"] or 1
        return SweepStatusOut(sweep_id=sid, name=st.get("name"), kind=st.get("kind"), template=st.get("template"),
                              status=st["status"], total=st["total"], done=st["done"], failed=st["failed"],
                              cancelled=st["cancelled"], running=st["running"], queued=st["queued"],
                              progress=st["finished"] / total, created_at=st["created_at"],
                              started_at=st["started_at"], finished_at=st["finished_at"], source="redis")
    sweep = _owned_sweep(services, principal, sid)
    with services.db.session() as s:
        counts = repo.sweep_status_counts(s, sid)
    finished = sum(counts.get(k, 0) for k in JobStatus.TERMINAL)
    return SweepStatusOut(
        sweep_id=sid, name=sweep.name, kind=sweep.kind, template=sweep.template, status=sweep.status,
        total=sweep.total_runs, done=counts.get(JobStatus.DONE, 0), failed=counts.get(JobStatus.FAILED, 0),
        cancelled=counts.get(JobStatus.CANCELLED, 0), running=counts.get(JobStatus.RUNNING, 0),
        queued=counts.get(JobStatus.QUEUED, 0), progress=finished / max(1, sweep.total_runs),
        created_at=sweep.created_at.timestamp(),
        finished_at=sweep.completed_at.timestamp() if sweep.completed_at else None, source="database",
    )


@router.get("/sweeps/{sweep_id}/jobs", response_model=Page)
def sweep_jobs(sweep_id: str, principal: Principal = Depends(current_user),
               services: Services = Depends(get_services),
               status_filter: Optional[str] = Query(None, alias="status"),
               limit: int = Query(200, ge=1, le=2000), offset: int = Query(0, ge=0)) -> Page:
    """Per-run inputs, metrics and latency breakdown (for scatter plots and experiments)."""
    sweep = _owned_sweep(services, principal, sweep_id)
    with services.db.session() as s:
        q = select(Job, Result).outerjoin(Result, Result.job_id == Job.id).where(Job.sweep_id == str(sweep.id))
        cq = select(func.count()).select_from(Job).where(Job.sweep_id == str(sweep.id))
        if status_filter:
            q = q.where(Job.status == status_filter.upper())
            cq = cq.where(Job.status == status_filter.upper())
        total = s.scalar(cq) or 0
        rows = s.execute(q.order_by(Job.run_index).limit(limit).offset(offset)).all()
    return Page(items=[job_summary(j, r.metrics if r is not None else None) for j, r in rows], total=int(total),
                limit=limit, offset=offset)


@router.get("/sweeps/{sweep_id}/results", response_model=SweepResults)
def sweep_results(sweep_id: str, principal: Principal = Depends(current_user),
                  services: Services = Depends(get_services)) -> SweepResults:
    sweep = _owned_sweep(services, principal, sweep_id)
    if sweep.summary is None:
        raise HTTPException(status.HTTP_409_CONFLICT, f"sweep is {sweep.status}; the summary is produced when the "
                                                      "last run finishes")
    return SweepResults(sweep_id=str(sweep.id), status=sweep.status, summary=sweep.summary,
                        files=file_links(services, sweep.summary_files or [], f"sweep-{str(sweep.id)[:8]}"),
                        url_expires_in_s=services.settings.signed_url_ttl_s)


@router.get("/sweeps/{sweep_id}/attempts")
def sweep_attempts(sweep_id: str, principal: Principal = Depends(current_user),
                   services: Services = Depends(get_services)) -> dict[str, Any]:
    """Delivery log summary: how often runs were retried, redelivered or seen as duplicates.

    Used by the fault-injection experiment to check exactly-once results:
    ``results`` must equal the number of DONE jobs however many deliveries happened.
    """
    sweep = _owned_sweep(services, principal, sweep_id)
    sid = str(sweep.id)
    with services.db.session() as s:
        outcomes = dict(s.execute(
            select(JobAttempt.outcome, func.count()).join(Job, Job.id == JobAttempt.job_id)
            .where(Job.sweep_id == sid).group_by(JobAttempt.outcome)).all())
        redelivered = s.scalar(select(func.count()).select_from(JobAttempt).join(Job, Job.id == JobAttempt.job_id)
                               .where(Job.sweep_id == sid, JobAttempt.redelivered.is_(True))) or 0
        results = s.scalar(select(func.count()).select_from(Result).where(Result.sweep_id == sid)) or 0
        statuses = repo.sweep_status_counts(s, sid)
        workers = s.scalar(select(func.count(func.distinct(JobAttempt.worker_id))).join(Job, Job.id == JobAttempt.job_id)
                           .where(Job.sweep_id == sid)) or 0
    return {"sweep_id": sid, "total_runs": sweep.total_runs, "job_status": statuses, "results": int(results),
            "attempt_outcomes": {k: int(v) for k, v in outcomes.items()}, "redelivered_attempts": int(redelivered),
            "distinct_workers": int(workers)}


@router.get("/sweeps/{sweep_id}/spec")
def sweep_spec(sweep_id: str, principal: Principal = Depends(current_user),
               services: Services = Depends(get_services)) -> dict[str, Any]:
    sweep = _owned_sweep(services, principal, sweep_id)
    return {"sweep_id": str(sweep.id), "spec": sweep.spec}


@router.delete("/sweeps/{sweep_id}")
def cancel_sweep(sweep_id: str, principal: Principal = Depends(current_user),
                 services: Services = Depends(get_services)) -> dict[str, Any]:
    """Cancel every queued or running job of a sweep (e.g. a bad study submitted by mistake)."""
    sweep = _owned_sweep(services, principal, sweep_id)
    sid = str(sweep.id)
    with services.db.session() as s:
        repo.set_sweep_status(s, sid, SweepStatus.CANCELLED,
                              only_from=[SweepStatus.QUEUED, SweepStatus.RUNNING, SweepStatus.AGGREGATING])
        active = list(s.scalars(select(Job.id).where(Job.sweep_id == sid, Job.status.in_(JobStatus.ACTIVE))))
        cancelled = repo.cancel_jobs(s, [str(a) for a in active])
    services.state.set_sweep_status(sid, SweepStatus.CANCELLED)
    services.state.request_cancel(cancelled)
    for jid in cancelled:
        finalize_job(services, jid, sid, JobStatus.CANCELLED, "api")
    return {"sweep_id": sid, "cancelled_jobs": len(cancelled)}


@router.get("/sweeps", response_model=Page)
def list_sweeps(principal: Principal = Depends(current_user), services: Services = Depends(get_services),
                limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0)) -> Page:
    with services.db.session() as s:
        q = select(Sweep).where(Sweep.user_id == principal.id)
        total = s.scalar(select(func.count()).select_from(q.subquery())) or 0
        sweeps = list(s.scalars(q.order_by(Sweep.created_at.desc()).limit(limit).offset(offset)))
    items = [{"sweep_id": str(sw.id), "name": sw.name, "kind": sw.kind, "template": sw.template,
              "status": sw.status, "total_runs": sw.total_runs, "done": sw.done_count, "failed": sw.failed_count,
              "created_at": sw.created_at, "completed_at": sw.completed_at} for sw in sweeps]
    return Page(items=items, total=int(total), limit=limit, offset=offset)
