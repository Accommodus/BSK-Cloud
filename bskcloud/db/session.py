"""Engine and session factory."""

from __future__ import annotations

import logging
import time
from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from .models import Base

log = logging.getLogger(__name__)


class Database:
    def __init__(self, url: str, pool_size: int = 10, create_tables: bool = True):
        self.url = url
        kwargs: dict = {"future": True}
        if url.startswith("sqlite"):
            kwargs["connect_args"] = {"check_same_thread": False}
            if ":memory:" in url or url in ("sqlite://", "sqlite:///"):
                kwargs["poolclass"] = StaticPool
        else:
            kwargs.update(pool_size=pool_size, max_overflow=pool_size, pool_pre_ping=True, pool_recycle=1800)
        self.engine: Engine = create_engine(url, **kwargs)
        self.sessionmaker = sessionmaker(self.engine, expire_on_commit=False, future=True)
        if create_tables:
            self.create_tables()

    def create_tables(self, retries: int = 30, delay: float = 1.0) -> None:
        for attempt in range(1, retries + 1):
            try:
                Base.metadata.create_all(self.engine)
                return
            except Exception as exc:  # database still starting up
                if attempt == retries:
                    raise
                log.warning("database not ready (%s); retrying", exc.__class__.__name__)
                time.sleep(delay)

    @contextmanager
    def session(self) -> Iterator[Session]:
        """Transactional scope: commit on success, roll back on error."""
        s = self.sessionmaker()
        try:
            yield s
            s.commit()
        except Exception:
            s.rollback()
            raise
        finally:
            s.close()

    def ping(self) -> bool:
        with self.engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
