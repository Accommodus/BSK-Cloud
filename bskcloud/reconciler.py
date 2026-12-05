"""Reconciler: periodic repair loop for the rare failure windows.

1. **Lost publishes** (outbox): jobs committed to PostgreSQL but never
   confirmed by RabbitMQ (API crashed or broker was down between commit and
   publish) are republished.
2. **Lost fan-in**: sweeps whose jobs are all terminal but that were never
   summarized (the triggering worker died before publishing the aggregation
   job) get a new aggregation job.
3. **Lost Redis state**: if Redis restarted without persistence, sweep
   counters are rebuilt from PostgreSQL.

All three actions are idempotent, so running several reconcilers is safe.
"""

from __future__ import annotations

import argparse
import datetime as dt
import logging
import signal
import sys
import time
from typing import Optional

from .config import Settings, get_settings
from .db import repo
from .db.models import JobStatus, SweepStatus, utcnow
from .logging_setup import setup_logging
from .services import Services
from .submission import publish_jobs

log = logging.getLogger("bskcloud.reconciler")


class Reconciler:
    def __init__(self, services: Services):
        self.services = services
        self.settings = services.settings

    def republish_unpublished(self) -> int:
        cutoff = utcnow() - dt.timedelta(seconds=self.settings.unpublished_grace_s)
        with self.services.db.session() as s:
            jobs = repo.unpublished_jobs(s, cutoff)
        if jobs:
            log.warning("republishing jobs that were never confirmed by the broker", extra={"count": len(jobs)})
            publish_jobs(self.services, jobs)
        return len(jobs)

    def trigger_missing_aggregations(self) -> int:
        # Give the normal fan-in path time to work before stepping in.
        cutoff = utcnow() - dt.timedelta(seconds=max(60.0, 4 * self.settings.reconcile_interval_s))
        with self.services.db.session() as s:
            sweeps = repo.sweeps_needing_aggregation(s, cutoff)
            todo = []
            for sw in sweeps:
                changed = repo.set_sweep_status(s, str(sw.id), SweepStatus.AGGREGATING,
                                                only_from=[SweepStatus.QUEUED, SweepStatus.RUNNING])
                todo.append((str(sw.id), changed))
        for sid, changed in todo:
            log.warning("sweep finished without a summary; requesting aggregation", extra={"sweep_id": sid})
            if changed:
                self.services.state.set_sweep_status(sid, "AGGREGATING")
            self.services.queue.publish_aggregate(sid, "reconciler")
        return len(todo)

    def rebuild_redis(self) -> int:
        rebuilt = 0
        with self.services.db.session() as s:
            sweeps = repo.active_sweeps(s)
            snapshot = [(str(sw.id), sw.total_runs, sw.status, repo.sweep_terminal_job_ids(s, str(sw.id)))
                        for sw in sweeps]
        for sid, total, status, terminal in snapshot:
            if self.services.state.get_sweep_status(sid) is None:
                self.services.state.rebuild_sweep(sid, total, status, terminal[JobStatus.DONE],
                                                  terminal[JobStatus.FAILED], terminal[JobStatus.CANCELLED])
                rebuilt += 1
        if rebuilt:
            log.warning("rebuilt Redis sweep counters from PostgreSQL", extra={"sweeps": rebuilt})
        return rebuilt

    def run_once(self) -> dict[str, int]:
        out = {}
        for name, fn in (("rebuilt_sweeps", self.rebuild_redis),
                         ("republished_jobs", self.republish_unpublished),
                         ("aggregations", self.trigger_missing_aggregations)):
            try:
                out[name] = fn()
            except Exception:
                log.exception("reconcile step failed", extra={"step": name})
                out[name] = -1
        return out


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="BSK-Cloud reconciler")
    parser.add_argument("--once", action="store_true", help="run one pass and exit (for a CronJob)")
    args = parser.parse_args(argv)
    settings: Settings = get_settings()
    setup_logging("reconciler", settings.log_level, settings.log_json)
    rec = Reconciler(Services.from_settings(settings))
    stop = {"flag": False}
    signal.signal(signal.SIGTERM, lambda *_: stop.update(flag=True))
    signal.signal(signal.SIGINT, lambda *_: stop.update(flag=True))
    while True:
        result = rec.run_once()
        if any(v for v in result.values()):
            log.info("reconcile pass", extra=result)
        if args.once or stop["flag"]:
            return 0
        deadline = time.time() + settings.reconcile_interval_s
        while time.time() < deadline and not stop["flag"]:
            time.sleep(0.5)
        if stop["flag"]:
            return 0


if __name__ == "__main__":
    sys.exit(main())
