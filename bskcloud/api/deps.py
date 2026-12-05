"""FastAPI dependencies: services, authentication, rate limiting, limits."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Optional

from fastapi import Depends, HTTPException, Request, status

from ..config import Settings
from ..db import repo
from ..db.repo import hash_api_key
from ..services import Services


@dataclass(frozen=True)
class Principal:
    id: str
    name: str
    role: str
    max_runs_per_sweep: int
    max_active_jobs: int
    rate_limit_per_minute: int

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"


class _AuthCache:
    """Short-lived in-process cache so status polling does not hit PostgreSQL."""

    def __init__(self, ttl_s: float = 30.0):
        self.ttl_s = ttl_s
        self._data: dict[str, tuple[float, Principal]] = {}
        self._lock = threading.Lock()

    def get(self, key_hash: str) -> Optional[Principal]:
        with self._lock:
            item = self._data.get(key_hash)
            if item and item[0] > time.monotonic():
                return item[1]
            self._data.pop(key_hash, None)
            return None

    def put(self, key_hash: str, p: Principal) -> None:
        with self._lock:
            if len(self._data) > 10_000:
                self._data.clear()
            self._data[key_hash] = (time.monotonic() + self.ttl_s, p)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()


auth_cache = _AuthCache()


def get_services(request: Request) -> Services:
    return request.app.state.services


def get_settings_dep(request: Request) -> Settings:
    return request.app.state.services.settings


def _extract_key(request: Request) -> Optional[str]:
    key = request.headers.get("x-api-key")
    if key:
        return key.strip()
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return None


def _principal_from_user(user, settings: Settings) -> Principal:
    return Principal(
        id=str(user.id),
        name=user.name,
        role=user.role,
        max_runs_per_sweep=user.max_runs_per_sweep or settings.max_runs_per_sweep,
        max_active_jobs=user.max_active_jobs or settings.max_active_jobs_per_user,
        rate_limit_per_minute=user.rate_limit_per_minute or settings.rate_limit_per_minute,
    )


def _rate_limited(services: Services, bucket: str, limit: int) -> None:
    try:
        allowed, remaining, reset = services.state.hit_rate_limit(bucket, limit)
    except Exception:
        return  # fail open: Redis trouble must not take the API down with it
    if not allowed:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"rate limit exceeded ({limit}/min); retry in {reset}s",
            headers={"Retry-After": str(reset)},
        )


def current_user(request: Request, services: Services = Depends(get_services)) -> Principal:
    settings = services.settings
    key = _extract_key(request)
    if key is None and settings.auth_disabled and settings.demo_api_key:
        key = settings.demo_api_key
    if not key:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing API key (X-API-Key header)",
                            headers={"WWW-Authenticate": "Bearer"})
    key_hash = hash_api_key(key)
    principal = auth_cache.get(key_hash)
    if principal is None:
        with services.db.session() as s:
            user = repo.get_user_by_key(s, key)
            if user is None or user.disabled:
                raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid API key",
                                    headers={"WWW-Authenticate": "Bearer"})
            principal = _principal_from_user(user, settings)
        auth_cache.put(key_hash, principal)
    _rate_limited(services, f"req:{principal.id}", principal.rate_limit_per_minute)
    request.state.principal = principal
    return principal


def submit_rate_limit(principal: Principal, services: Services) -> None:
    limit = services.settings.submit_rate_limit_per_minute
    if principal.is_admin:
        limit *= 10
    _rate_limited(services, f"submit:{principal.id}", limit)


def require_admin(principal: Principal = Depends(current_user)) -> Principal:
    if not principal.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "admin only")
    return principal
