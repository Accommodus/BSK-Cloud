"""Templates, validation, saved scenarios, users, system status, files, health."""

from __future__ import annotations

import secrets
import time
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, status
from fastapi.responses import FileResponse, JSONResponse
from pydantic import ValidationError
from sqlalchemy import func, select

from ..db import repo
from ..db.models import Job, SavedScenario, User
from ..scenarios import TEMPLATE_DESCRIPTIONS, TEMPLATE_MODELS, parse_scenario
from ..scenarios.models import DiagnosticScenario
from ..services import Services
from ..storage import LocalStorage
from .deps import Principal, auth_cache, current_user, get_services, require_admin
from .schemas import SavedScenarioIn, SavedScenarioOut, UserCreate, UserCreated, ValidationResult

router = APIRouter(prefix="/api/v1")
health = APIRouter(tags=["health"])


def _templates(services: Services) -> list[str]:
    names = ["orbit", "attitude_rw"]
    if services.settings.allow_diagnostic_template:
        names.append("diagnostic")
    return names


@router.get("/templates", tags=["templates"])
def list_templates(services: Services = Depends(get_services)) -> list[dict[str, Any]]:
    """Available scenario templates with their defaults (public: no API key needed)."""
    return [{"name": n, "description": TEMPLATE_DESCRIPTIONS[n], "defaults": TEMPLATE_MODELS[n]().model_dump(mode="json")}
            for n in _templates(services)]


@router.get("/templates/{name}", tags=["templates"])
def get_template(name: str, services: Services = Depends(get_services)) -> dict[str, Any]:
    if name not in _templates(services):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown template")
    model = TEMPLATE_MODELS[name]
    return {"name": name, "description": TEMPLATE_DESCRIPTIONS[name], "defaults": model().model_dump(mode="json"),
            "schema": model.model_json_schema(),
            "limits": {"max_duration_s": services.settings.max_duration_s,
                       "max_integration_steps": services.settings.max_integration_steps}}


@router.post("/validate", response_model=ValidationResult, tags=["templates"])
def validate(data: dict[str, Any] = Body(...), services: Services = Depends(get_services)) -> ValidationResult:
    """Validate a scenario without submitting it; returns derived quantities on success."""
    try:
        sc = parse_scenario(data)
    except ValidationError as exc:
        return ValidationResult(valid=False, errors=[{"loc": ".".join(str(x) for x in e["loc"]), "msg": e["msg"]}
                                                     for e in exc.errors()])
    except ValueError as exc:
        return ValidationResult(valid=False, errors=[{"loc": "template", "msg": str(exc)}])
    derived: dict[str, Any] = {}
    errors = []
    if isinstance(sc, DiagnosticScenario):
        if not services.settings.allow_diagnostic_template:
            errors.append({"loc": "template", "msg": "the diagnostic template is disabled"})
    else:
        o = sc.orbit  # type: ignore[attr-defined]
        sim = sc.simulation  # type: ignore[attr-defined]
        derived = {"orbit_period_s": o.period_s, "perigee_altitude_km": o.perigee_altitude_km,
                   "apogee_altitude_km": o.apogee_altitude_km, "integration_steps": sim.integration_steps,
                   "orbits_simulated": sim.duration_s / o.period_s,
                   "log_samples": int(sim.duration_s / sim.log_interval_s) + 1}
        if sim.duration_s > services.settings.max_duration_s:
            errors.append({"loc": "simulation.duration_s",
                           "msg": f"exceeds the deployment limit of {services.settings.max_duration_s:g} s"})
        if sim.integration_steps > services.settings.max_integration_steps:
            errors.append({"loc": "simulation.step_s",
                           "msg": f"{sim.integration_steps} steps exceeds the limit of "
                                  f"{services.settings.max_integration_steps}"})
    return ValidationResult(valid=not errors, scenario=sc.model_dump(mode="json"), errors=errors, derived=derived)


# ------------------------------------------------------------------ saved scenarios


@router.post("/scenarios", status_code=status.HTTP_201_CREATED, response_model=SavedScenarioOut, tags=["scenarios"])
def save_scenario(body: SavedScenarioIn, principal: Principal = Depends(current_user),
                  services: Services = Depends(get_services)) -> SavedScenarioOut:
    with services.db.session() as s:
        row = SavedScenario(user_id=principal.id, name=body.name, template=body.scenario.template,
                            params=body.scenario.model_dump(mode="json"))
        s.add(row)
        s.flush()
        return SavedScenarioOut(id=str(row.id), name=row.name, template=row.template, scenario=row.params,
                                created_at=row.created_at)


@router.get("/scenarios", response_model=list[SavedScenarioOut], tags=["scenarios"])
def list_scenarios(principal: Principal = Depends(current_user),
                   services: Services = Depends(get_services)) -> list[SavedScenarioOut]:
    with services.db.session() as s:
        return [SavedScenarioOut(id=str(r.id), name=r.name, template=r.template, scenario=r.params,
                                 created_at=r.created_at) for r in repo.list_saved_scenarios(s, principal.id)]


@router.delete("/scenarios/{scenario_id}", tags=["scenarios"])
def delete_scenario(scenario_id: str, principal: Principal = Depends(current_user),
                    services: Services = Depends(get_services)) -> dict[str, Any]:
    import uuid

    try:
        sid = str(uuid.UUID(scenario_id))
    except ValueError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found") from None
    with services.db.session() as s:
        row = s.get(SavedScenario, sid)
        if row is None or str(row.user_id) != principal.id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
        s.delete(row)
    return {"deleted": sid}


# ------------------------------------------------------------------ users


@router.get("/me", tags=["users"])
def me(principal: Principal = Depends(current_user), services: Services = Depends(get_services)) -> dict[str, Any]:
    with services.db.session() as s:
        active = repo.count_active_jobs(s, principal.id)
    return {"id": principal.id, "name": principal.name, "role": principal.role,
            "limits": {"max_runs_per_sweep": principal.max_runs_per_sweep,
                       "max_active_jobs": principal.max_active_jobs,
                       "rate_limit_per_minute": principal.rate_limit_per_minute,
                       "submit_rate_limit_per_minute": services.settings.submit_rate_limit_per_minute,
                       "max_duration_s": services.settings.max_duration_s,
                       "max_integration_steps": services.settings.max_integration_steps},
            "active_jobs": active}


@router.post("/admin/users", status_code=status.HTTP_201_CREATED, response_model=UserCreated, tags=["admin"])
def create_user(body: UserCreate, _: Principal = Depends(require_admin),
                services: Services = Depends(get_services)) -> UserCreated:
    key = "bsk_" + secrets.token_urlsafe(24)
    with services.db.session() as s:
        if s.scalar(select(User).where(User.name == body.name)) is not None:
            raise HTTPException(status.HTTP_409_CONFLICT, "user exists")
        u = User(name=body.name, api_key_hash=repo.hash_api_key(key), api_key_prefix=key[:8], role=body.role,
                 max_runs_per_sweep=body.max_runs_per_sweep, max_active_jobs=body.max_active_jobs,
                 rate_limit_per_minute=body.rate_limit_per_minute)
        s.add(u)
        s.flush()
        return UserCreated(id=str(u.id), name=u.name, role=u.role, api_key=key)


@router.post("/admin/users/{name}/disable", tags=["admin"])
def disable_user(name: str, _: Principal = Depends(require_admin),
                 services: Services = Depends(get_services)) -> dict[str, Any]:
    with services.db.session() as s:
        u = s.scalar(select(User).where(User.name == name))
        if u is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no such user")
        u.disabled = True
    auth_cache.clear()
    return {"disabled": name}


# ------------------------------------------------------------------ system


@router.get("/system/stats", tags=["system"])
def system_stats(principal: Principal = Depends(current_user),
                 services: Services = Depends(get_services)) -> dict[str, Any]:
    """Queue depth, live workers and job counts (used by the UI and the experiments)."""
    out: dict[str, Any] = {"time": time.time()}
    try:
        out["queues"] = services.queue.stats()
    except Exception as exc:
        out["queues"] = {"error": exc.__class__.__name__}
    try:
        out["workers"] = services.state.list_workers()
    except Exception as exc:
        out["workers"] = {"error": exc.__class__.__name__}
    if principal.is_admin:
        with services.db.session() as s:
            rows = s.execute(select(Job.status, func.count()).group_by(Job.status)).all()
        out["jobs"] = {st: int(n) for st, n in rows}
    return out


# ------------------------------------------------------------------ local file downloads


@health.get("/files/{key:path}", include_in_schema=False)
def download(key: str, expires: int = Query(...), sig: str = Query(...),
             services: Services = Depends(get_services)):
    storage = services.storage
    if not isinstance(storage, LocalStorage):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    if not storage.verify(key, expires, sig):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "invalid or expired link")
    try:
        path = storage.local_path(key)
    except ValueError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found") from None
    if not path.exists():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    return FileResponse(path, filename=path.name if not key.endswith("preview.json") else None,
                        headers={"Access-Control-Allow-Origin": "*", "Cache-Control": "private, max-age=300"})


# ------------------------------------------------------------------ health


@health.get("/healthz", include_in_schema=False)
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@health.get("/readyz", include_in_schema=False)
def readyz(request: Request) -> JSONResponse:
    services: Services = request.app.state.services
    checks = {}
    for name, fn in (("postgres", services.db.ping), ("redis", services.state.ping), ("rabbitmq", services.queue.ping),
                     ("storage", services.storage.ping)):
        try:
            checks[name] = "ok" if fn() else "fail"
        except Exception as exc:
            checks[name] = f"fail: {exc.__class__.__name__}"
    ok = all(v == "ok" for v in checks.values())
    return JSONResponse({"status": "ok" if ok else "degraded", "checks": checks}, status_code=200 if ok else 503)
