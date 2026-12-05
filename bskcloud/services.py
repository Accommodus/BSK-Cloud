"""Wiring: build the database, state store, queue and storage clients from settings."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from .config import Settings
from .db.session import Database
from .queue import JobQueue, RabbitQueue
from .state import StateStore
from .storage import S3Storage, Storage, make_storage


@dataclass
class Services:
    settings: Settings
    db: Database
    state: StateStore
    queue: JobQueue
    storage: Storage

    @classmethod
    def from_settings(cls, settings: Settings, queue: Optional[JobQueue] = None) -> "Services":
        db = Database(settings.database_url, pool_size=settings.db_pool_size, create_tables=settings.db_create_tables)
        state = StateStore.from_url(settings.redis_url, ttl_s=settings.status_ttl_s)
        storage = make_storage(settings)
        if isinstance(storage, S3Storage):
            try:
                storage.ensure_bucket()
            except Exception:  # bucket may be created by an init container instead
                pass
        return cls(settings, db, state, queue or RabbitQueue(settings), storage)
