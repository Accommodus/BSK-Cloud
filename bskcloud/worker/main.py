"""Worker process: consume jobs from RabbitMQ and run them.

* ``basic_qos(prefetch_count=1, global_qos=True)``: a worker holds at most one
  unacknowledged message, so a busy worker never hoards jobs.
* Deliveries are acknowledged only after the job's result is committed.
* SIGTERM (Kubernetes scale-down, pod deletion) drains: stop taking new jobs,
  finish the current one, exit. A second SIGTERM/SIGINT aborts the current job
  and requeues it without charging an attempt.
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import socket
import sys
import time
import uuid
from collections import deque
from typing import Any, Optional

from ..config import Settings, get_settings
from ..logging_setup import setup_logging
from ..queue import connection_parameters, declare_topology
from ..services import Services
from .executor import InlineExecutor, ProcessExecutor
from .processor import Decision, JobProcessor

log = logging.getLogger("bskcloud.worker")


def _preload_basilisk() -> bool:
    """Warm the current process (used with the ``fork`` start method and by tests)."""
    from .preload import preload

    return preload()


class Worker:
    def executor_warm(self) -> None:
        """Start the fork server (or preload this process) before taking jobs."""
        t0 = time.monotonic()
        if isinstance(self.executor, ProcessExecutor):
            self.executor.warm()
        else:
            _preload_basilisk()
        log.info("simulation runtime ready", extra={"seconds": round(time.monotonic() - t0, 2),
                                                    "start_method": getattr(self.executor, "method", "inline")})

    def __init__(self, settings: Settings, services: Optional[Services] = None):
        self.settings = settings
        self.worker_id = settings.worker_id or f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:4]}"
        self.services = services or Services.from_settings(settings)
        if settings.worker_isolation == "inline":
            self.executor = InlineExecutor(settings, self.services.state, self.services.storage)
        else:
            self.executor = ProcessExecutor(settings)
        self.processor = JobProcessor(self.services, self.executor, self.worker_id)
        self.pending: deque = deque()
        self.stopping = False
        self.conn = None
        self.channel = None
        self._last_heartbeat = 0.0
        self._started = time.time()
        queues = {q.strip() for q in settings.worker_queues.split(",") if q.strip()}
        self.queues = []
        if "jobs" in queues:
            self.queues.append(settings.jobs_queue)
        if "aggregate" in queues:
            self.queues.append(settings.aggregate_queue)

    # ------------------------------------------------------------------ signals

    def install_signal_handlers(self) -> None:
        def handler(signum, _frame):
            if not self.stopping:
                log.info("signal received; draining (finishing current job)", extra={"signal": signum})
                self.stopping = True
            else:
                log.warning("second signal; aborting current job", extra={"signal": signum})
                self.executor.abort = True

        signal.signal(signal.SIGTERM, handler)
        signal.signal(signal.SIGINT, handler)

    # ------------------------------------------------------------------ amqp

    def _on_message(self, channel, method, properties, body) -> None:
        # Never process inside the pika callback: just hand the delivery to the main loop.
        self.pending.append((method, properties, body))

    def _wait(self, seconds: float) -> None:
        """Service AMQP heartbeats while a simulation runs in the child process."""
        try:
            if self.conn is not None and self.conn.is_open:
                self.conn.process_data_events(time_limit=seconds)
            else:
                time.sleep(seconds)
        except Exception:
            time.sleep(seconds)
        self._heartbeat()

    def _heartbeat(self, force: bool = False) -> None:
        now = time.time()
        if not force and now - self._last_heartbeat < 5.0:
            return
        self._last_heartbeat = now
        try:
            self.services.state.worker_heartbeat(self.worker_id, {
                "host": socket.gethostname(),
                "pid": os.getpid(),
                "status": "busy" if self.processor.current_job else ("draining" if self.stopping else "idle"),
                "job_id": self.processor.current_job,
                "jobs_done": self.processor.jobs_done,
                "jobs_failed": self.processor.jobs_failed,
                "started": self._started,
            })
        except Exception:
            log.debug("heartbeat failed", exc_info=True)

    def _settle(self, method, decision: Decision) -> None:
        try:
            if decision is Decision.ACK:
                self.channel.basic_ack(method.delivery_tag)
            elif decision is Decision.REQUEUE:
                self.channel.basic_nack(method.delivery_tag, requeue=True)
            else:
                self.channel.basic_reject(method.delivery_tag, requeue=False)  # -> dead-letter exchange
        except Exception:
            # Channel is gone: the broker will redeliver; idempotency makes that safe.
            log.warning("could not settle delivery (channel closed); it will be redelivered", exc_info=True)

    def _dispatch(self, method, properties, body) -> None:
        if method.routing_key == self.settings.aggregate_queue or properties.type == "bskcloud.v1.AggregateJob":
            decision = self.processor.process_aggregate(body, method.redelivered)
        else:
            decision = self.processor.process_simjob(body, method.redelivered, wait_fn=self._wait)
        self._settle(method, decision)

    def _connect(self) -> None:
        import pika

        self.conn = pika.BlockingConnection(connection_parameters(self.settings.amqp_url, heartbeat=30))
        self.channel = self.conn.channel()
        declare_topology(self.channel, self.settings)
        self.channel.basic_qos(prefetch_count=self.settings.worker_prefetch, global_qos=True)
        for q in self.queues:
            self.channel.basic_consume(q, on_message_callback=self._on_message, auto_ack=False)
        log.info("worker connected", extra={"queues": self.queues, "worker_id": self.worker_id})

    def run(self) -> None:
        import pika.exceptions

        backoff = 1.0
        while not self.stopping:
            try:
                self._connect()
                backoff = 1.0
                while not self.stopping:
                    self.conn.process_data_events(time_limit=1.0)
                    while self.pending and not self.stopping:
                        method, props, body = self.pending.popleft()
                        self._dispatch(method, props, body)
                    self._heartbeat()
                # Drain: give back anything prefetched but not started.
                while self.pending:
                    method, _, _ = self.pending.popleft()
                    self.channel.basic_nack(method.delivery_tag, requeue=True)
            except (pika.exceptions.AMQPConnectionError, pika.exceptions.ChannelClosed,
                    pika.exceptions.StreamLostError, ConnectionError) as exc:
                self.pending.clear()  # unacked deliveries are requeued by the broker
                if self.stopping:
                    break
                log.warning("lost RabbitMQ connection (%s); reconnecting in %.0fs", exc.__class__.__name__, backoff)
                time.sleep(backoff)
                backoff = min(backoff * 2, 30.0)
            finally:
                try:
                    if self.conn is not None and self.conn.is_open:
                        self.conn.close()
                except Exception:
                    pass
        self._heartbeat(force=True)
        try:
            self.services.state.r.hdel("workers", self.worker_id)
        except Exception:
            pass
        log.info("worker stopped", extra={"jobs_done": self.processor.jobs_done})


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="BSK-Cloud simulation worker")
    parser.add_argument("--queues", help="comma list: jobs,aggregate (default from BSK_WORKER_QUEUES)")
    parser.add_argument("--isolation", choices=["process", "inline"])
    args = parser.parse_args(argv)
    settings = get_settings()
    if args.queues:
        settings.worker_queues = args.queues
    if args.isolation:
        settings.worker_isolation = args.isolation
    setup_logging("worker", settings.log_level, settings.log_json)
    worker = Worker(settings)
    worker.executor_warm()
    worker.install_signal_handlers()
    worker.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
