"""RabbitMQ topology and publishing.

Topology (all durable)::

    exchange "bsk" (direct)
      ├── sim.jobs       (x-max-priority, dead-letters to bsk.dlx/sim.jobs.dead)
      └── sim.aggregate  (dead-letters to bsk.dlx/sim.aggregate.dead)
    exchange "bsk.dlx" (direct)
      ├── sim.jobs.dead
      └── sim.aggregate.dead

Messages are persistent and published with publisher confirms, so a job the
API reports as accepted is on disk in the broker.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Optional, Protocol

from .config import Settings
from .messages import AGGREGATE_TYPE, CONTENT_TYPE, SIMJOB_TYPE, encode_aggregate

log = logging.getLogger(__name__)


@dataclass
class OutgoingMessage:
    body: bytes
    routing_key: str
    priority: int = 0
    message_id: str = ""
    type: str = SIMJOB_TYPE
    headers: dict[str, Any] = field(default_factory=dict)


class JobQueue(Protocol):
    def publish(self, messages: list[OutgoingMessage]) -> None: ...

    def publish_aggregate(self, sweep_id: str, requested_by: str) -> None: ...

    def stats(self) -> dict[str, Any]: ...

    def ping(self) -> bool: ...


def declare_topology(channel: Any, settings: Settings) -> None:
    channel.exchange_declare(settings.exchange, exchange_type="direct", durable=True)
    channel.exchange_declare(settings.dead_letter_exchange, exchange_type="direct", durable=True)
    for queue, extra in (
        (settings.jobs_queue, {"x-max-priority": settings.queue_max_priority}),
        (settings.aggregate_queue, {}),
    ):
        dead = f"{queue}.dead"
        channel.queue_declare(dead, durable=True)
        channel.queue_bind(dead, settings.dead_letter_exchange, routing_key=dead)
        args = {"x-dead-letter-exchange": settings.dead_letter_exchange, "x-dead-letter-routing-key": dead, **extra}
        channel.queue_declare(queue, durable=True, arguments=args)
        channel.queue_bind(queue, settings.exchange, routing_key=queue)


def connection_parameters(url: str, heartbeat: int = 60):
    import pika

    params = pika.URLParameters(url)
    params.heartbeat = heartbeat
    params.blocked_connection_timeout = 300
    params.connection_attempts = 3
    params.retry_delay = 2
    params.client_properties = {"connection_name": "bskcloud"}
    return params


class RabbitQueue:
    """Thread-safe publisher (a lock serializes access to one pika connection)."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self._lock = threading.Lock()
        self._conn = None
        self._ch = None

    def _connect(self) -> None:
        import pika

        self._conn = pika.BlockingConnection(connection_parameters(self.settings.amqp_url))
        self._ch = self._conn.channel()
        declare_topology(self._ch, self.settings)
        self._ch.confirm_delivery()

    def _ensure(self) -> None:
        if self._conn is None or self._conn.is_closed or self._ch is None or self._ch.is_closed:
            self._connect()
        else:
            # Service heartbeats on an otherwise idle publisher connection.
            self._conn.process_data_events(time_limit=0)

    def _reset(self) -> None:
        try:
            if self._conn is not None and self._conn.is_open:
                self._conn.close()
        except Exception:
            pass
        self._conn = self._ch = None

    def _with_retry(self, fn):
        with self._lock:
            for attempt in range(3):
                try:
                    self._ensure()
                    return fn()
                except Exception as exc:  # connection dropped, broker restarted, ...
                    import pika.exceptions as pe

                    if isinstance(exc, (pe.UnroutableError, pe.NackError)) or attempt == 2:
                        self._reset()
                        raise
                    log.warning("rabbitmq publish failed (%s); reconnecting", exc.__class__.__name__)
                    self._reset()
                    time.sleep(0.5 * (attempt + 1))

    def publish(self, messages: list[OutgoingMessage]) -> None:
        import pika

        def _do():
            for m in messages:
                props = pika.BasicProperties(
                    content_type=CONTENT_TYPE,
                    delivery_mode=pika.DeliveryMode.Persistent,
                    priority=max(0, min(self.settings.queue_max_priority, m.priority)),
                    message_id=m.message_id or None,
                    type=m.type,
                    timestamp=int(time.time()),
                    headers=m.headers or None,
                )
                self._ch.basic_publish(self.settings.exchange, m.routing_key, m.body, properties=props,
                                       mandatory=True)

        if messages:
            self._with_retry(_do)

    def publish_aggregate(self, sweep_id: str, requested_by: str) -> None:
        self.publish([OutgoingMessage(encode_aggregate(sweep_id, requested_by), self.settings.aggregate_queue,
                                      message_id=f"agg-{sweep_id}", type=AGGREGATE_TYPE)])

    def _queue_names(self) -> tuple[str, ...]:
        return (self.settings.jobs_queue, self.settings.aggregate_queue, f"{self.settings.jobs_queue}.dead",
                f"{self.settings.aggregate_queue}.dead")

    def stats(self) -> dict[str, Any]:
        """Per-queue depth. With the management API configured this includes unacknowledged
        (in-flight) messages and rates; otherwise only ready messages and consumers."""
        if self.settings.rabbitmq_management_url:
            try:
                return management_stats(self.settings.rabbitmq_management_url, self._queue_names())
            except Exception as exc:  # fall back to AMQP
                log.debug("management API unavailable (%s); using passive declare", exc)

        def _do():
            out = {}
            for q in self._queue_names():
                res = self._ch.queue_declare(q, passive=True)
                out[q] = {"ready": res.method.message_count, "consumers": res.method.consumer_count}
            return out

        return self._with_retry(_do)

    def ping(self) -> bool:
        return self._with_retry(lambda: True)

    def close(self) -> None:
        with self._lock:
            self._reset()


def management_stats(url: str, queues: tuple[str, ...], vhost: str = "/") -> dict[str, Any]:
    """Queue statistics from the RabbitMQ management API (``http://user:pass@host:15672``)."""
    from urllib.parse import quote, urlsplit

    import httpx

    parts = urlsplit(url)
    auth = (parts.username or "guest", parts.password or "guest")
    base = f"{parts.scheme}://{parts.hostname}:{parts.port or 15672}"
    out: dict[str, Any] = {}
    with httpx.Client(base_url=base, auth=auth, timeout=5, trust_env=False) as client:
        for q in queues:
            r = client.get(f"/api/queues/{quote(vhost, safe='')}/{quote(q, safe='')}")
            r.raise_for_status()
            d = r.json()
            ms = d.get("message_stats") or {}
            out[q] = {
                "ready": d.get("messages_ready", 0),
                "unacked": d.get("messages_unacknowledged", 0),
                "consumers": d.get("consumers", 0),
                "publish_rate": (ms.get("publish_details") or {}).get("rate", 0.0),
                "ack_rate": (ms.get("ack_details") or {}).get("rate", 0.0),
            }
    return out


class InMemoryQueue:
    """Test double with the same interface; messages accumulate in deques."""

    def __init__(self, settings: Optional[Settings] = None):
        self.settings = settings or Settings()
        self.queues: dict[str, deque[OutgoingMessage]] = {
            self.settings.jobs_queue: deque(),
            self.settings.aggregate_queue: deque(),
        }
        self.fail_next = 0

    def publish(self, messages: list[OutgoingMessage]) -> None:
        if self.fail_next:
            self.fail_next -= 1
            raise ConnectionError("simulated broker outage")
        for m in messages:
            self.queues.setdefault(m.routing_key, deque()).append(m)

    def publish_aggregate(self, sweep_id: str, requested_by: str) -> None:
        self.publish([OutgoingMessage(encode_aggregate(sweep_id, requested_by), self.settings.aggregate_queue,
                                      type=AGGREGATE_TYPE)])

    def stats(self) -> dict[str, Any]:
        return {q: {"ready": len(d), "consumers": 0} for q, d in self.queues.items()}

    def ping(self) -> bool:
        return True
