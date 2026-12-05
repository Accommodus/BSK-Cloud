"""FastAPI application factory."""

from __future__ import annotations

import logging
import os
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from .. import __version__
from ..config import Settings, get_settings
from ..db import repo
from ..logging_setup import log_context, setup_logging
from ..services import Services
from . import routes_jobs, routes_misc, routes_sweeps

log = logging.getLogger("bskcloud.api")


def _web_dir() -> Optional[Path]:
    candidates = [os.environ.get("BSK_WEB_DIR"), Path(__file__).resolve().parents[2] / "web", Path("/app/web")]
    for c in candidates:
        if c and Path(c).is_dir() and (Path(c) / "index.html").exists():
            return Path(c)
    return None


def bootstrap_users(services: Services) -> None:
    s = services.settings
    with services.db.session() as session:
        if s.admin_api_key:
            repo.ensure_user(session, "admin", s.admin_api_key, role="admin")
        if s.demo_api_key:
            repo.ensure_user(session, "demo", s.demo_api_key, role="user")


def create_app(settings: Optional[Settings] = None, services: Optional[Services] = None) -> FastAPI:
    settings = settings or (services.settings if services else get_settings())

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if getattr(app.state, "services", None) is None:
            app.state.services = Services.from_settings(settings)
        try:
            bootstrap_users(app.state.services)
        except Exception:
            log.exception("could not bootstrap users")
        log.info("api started", extra={"storage": settings.storage_backend})
        yield
        close = getattr(app.state.services.queue, "close", None)
        if close:
            close()

    app = FastAPI(
        title="BSK-Cloud",
        version=__version__,
        description="Spacecraft simulation as a service, built on Basilisk. Authenticate with an `X-API-Key` header.",
        lifespan=lifespan,
    )
    app.state.services = services

    app.add_middleware(CORSMiddleware, allow_origins=[o.strip() for o in settings.cors_origins.split(",")],
                       allow_methods=["*"], allow_headers=["*"], expose_headers=["Location", "Retry-After"])

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        length = request.headers.get("content-length")
        if length and length.isdigit() and int(length) > settings.max_request_bytes:
            return JSONResponse({"detail": f"request body larger than {settings.max_request_bytes} bytes"},
                                status_code=413)
        rid = request.headers.get("x-request-id") or uuid.uuid4().hex[:16]
        request.state.request_id = rid
        t0 = time.perf_counter()
        with log_context(request_id=rid):
            response = await call_next(request)
            elapsed = (time.perf_counter() - t0) * 1000
            response.headers["X-Request-ID"] = rid
            if request.url.path.startswith("/api/") and (request.method != "GET" or response.status_code >= 400):
                log.info("request", extra={"method": request.method, "path": request.url.path,
                                           "status": response.status_code, "ms": round(elapsed, 1)})
        return response

    app.include_router(routes_jobs.router)
    app.include_router(routes_sweeps.router)
    app.include_router(routes_misc.router)
    app.include_router(routes_misc.health)

    web = _web_dir()
    if web is not None:
        app.mount("/ui", StaticFiles(directory=web, html=True), name="ui")

        @app.get("/", include_in_schema=False)
        def root():
            return RedirectResponse("/ui/")

    return app


def run() -> None:
    import uvicorn

    settings = get_settings()
    setup_logging("api", settings.log_level, settings.log_json)
    uvicorn.run(create_app(settings), host=os.environ.get("HOST", "0.0.0.0"), port=int(os.environ.get("PORT", "8000")),
                workers=1, log_config=None, access_log=False, proxy_headers=True, forwarded_allow_ips="*")


if __name__ == "__main__":
    run()


def app_factory() -> FastAPI:
    """Entry point for ``uvicorn --factory bskcloud.api.main:app_factory --workers N``."""
    settings = get_settings()
    setup_logging("api", settings.log_level, settings.log_json)
    return create_app(settings)
