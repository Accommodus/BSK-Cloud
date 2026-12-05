"""Shared fixtures: an in-process stack (SQLite + fakeredis + in-memory queue + local storage)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import fakeredis
import pytest

from bskcloud.config import Settings
from bskcloud.db.session import Database
from bskcloud.queue import InMemoryQueue
from bskcloud.services import Services
from bskcloud.state import StateStore
from bskcloud.storage import LocalStorage

HAS_BASILISK = importlib.util.find_spec("Basilisk") is not None

ADMIN_KEY = "test-admin-key"
DEMO_KEY = "test-demo-key"


def pytest_collection_modifyitems(config, items):
    skip_bsk = pytest.mark.skip(reason="Basilisk (bsk) not installed")
    for item in items:
        if "basilisk" in item.keywords and not HAS_BASILISK:
            item.add_marker(skip_bsk)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        database_url=f"sqlite:///{tmp_path / 'test.db'}",
        storage_backend="local",
        storage_local_dir=str(tmp_path / "storage"),
        public_base_url="http://testserver",
        admin_api_key=ADMIN_KEY,
        demo_api_key=DEMO_KEY,
        worker_isolation="inline",
        render_plots=False,
        scratch_dir=str(tmp_path),
        log_json=False,
        max_runs_per_sweep=200,
        max_active_jobs_per_user=500,
        rate_limit_per_minute=100000,
        submit_rate_limit_per_minute=100000,
    )


@pytest.fixture
def services(settings: Settings) -> Services:
    db = Database(settings.database_url)
    state = StateStore(fakeredis.FakeRedis(decode_responses=True), ttl_s=3600)
    storage = LocalStorage(settings.storage_local_dir, settings.secret_key, settings.public_base_url)
    return Services(settings, db, state, InMemoryQueue(settings), storage)


@pytest.fixture
def client(services: Services):
    from fastapi.testclient import TestClient

    from bskcloud.api.deps import auth_cache
    from bskcloud.api.main import create_app

    auth_cache.clear()
    app = create_app(services.settings, services)
    with TestClient(app) as c:
        c.headers["X-API-Key"] = DEMO_KEY
        yield c


@pytest.fixture
def processor(services: Services):
    from bskcloud.worker.executor import InlineExecutor
    from bskcloud.worker.processor import JobProcessor

    return JobProcessor(services, InlineExecutor(services.settings, services.state, services.storage), "test-worker")


def drain(services: Services, processor, max_messages: int = 10_000) -> list:
    """Run every queued message through the processor, mimicking RabbitMQ semantics."""
    from bskcloud.worker.processor import Decision

    decisions = []
    jobs_q = services.queue.queues[services.settings.jobs_queue]
    agg_q = services.queue.queues[services.settings.aggregate_queue]
    dead = services.queue.queues.setdefault(services.settings.jobs_queue + ".dead", __import__("collections").deque())
    n = 0
    while (jobs_q or agg_q) and n < max_messages:
        n += 1
        if jobs_q:
            m = jobs_q.popleft()
            d = processor.process_simjob(m.body, wait_fn=lambda s: None)
            if d is Decision.REQUEUE:
                jobs_q.appendleft(m)
            elif d is Decision.DEAD_LETTER:
                dead.append(m)
        else:
            m = agg_q.popleft()
            d = processor.process_aggregate(m.body)
            if d is Decision.REQUEUE:
                agg_q.append(m)
        decisions.append(d)
    return decisions
