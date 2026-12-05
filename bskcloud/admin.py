"""``bskcloud-admin``: operator commands that talk to the datastores directly.

    bskcloud-admin init-db
    bskcloud-admin create-user alice --max-runs-per-sweep 500 --max-active-jobs 200
    bskcloud-admin list-users
    bskcloud-admin disable-user alice
    bskcloud-admin dlq --limit 5          # peek at dead-lettered jobs (left in place)

Configuration comes from the same BSK_* environment variables as the services.
"""

from __future__ import annotations

import argparse
import json
import secrets
import sys
from typing import Any

from sqlalchemy import select

from .config import get_settings


def _db():
    from .db.session import Database

    return Database(get_settings().database_url, pool_size=2)


def cmd_init_db(a: argparse.Namespace) -> int:
    _db()  # creates the tables (idempotent)
    print("tables ready")
    return 0


def cmd_create_user(a: argparse.Namespace) -> int:
    from .db import repo
    from .db.models import User

    key = a.key or "bsk_" + secrets.token_urlsafe(24)
    with _db().session() as s:
        if s.scalar(select(User).where(User.name == a.name)) is not None:
            print(f"user {a.name} exists", file=sys.stderr)
            return 1
        s.add(User(name=a.name, api_key_hash=repo.hash_api_key(key), api_key_prefix=key[:8], role=a.role,
                   max_runs_per_sweep=a.max_runs_per_sweep, max_active_jobs=a.max_active_jobs,
                   rate_limit_per_minute=a.rate_limit))
    print(key)
    print(f"created {a.role} {a.name}; the key above is shown only once", file=sys.stderr)
    return 0


def cmd_set_disabled(a: argparse.Namespace) -> int:
    from .db.models import User

    with _db().session() as s:
        u = s.scalar(select(User).where(User.name == a.name))
        if u is None:
            print(f"no such user {a.name}", file=sys.stderr)
            return 1
        u.disabled = a.disable
    print(f"{a.name} {'disabled' if a.disable else 'enabled'} (API caches expire within 30 s)")
    return 0


def cmd_list_users(a: argparse.Namespace) -> int:
    from .db import repo
    from .db.models import User

    with _db().session() as s:
        users = list(s.scalars(select(User).order_by(User.created_at)))
        rows = [{"name": u.name, "role": u.role, "key": u.api_key_prefix + "...", "disabled": u.disabled,
                 "max_runs_per_sweep": u.max_runs_per_sweep, "max_active_jobs": u.max_active_jobs,
                 "rate_limit_per_minute": u.rate_limit_per_minute, "active_jobs": repo.count_active_jobs(s, u.id)}
                for u in users]
    print(json.dumps(rows, indent=2))
    return 0


def cmd_dlq(a: argparse.Namespace) -> int:
    """Print dead-lettered messages without removing them.

    Messages are fetched unacknowledged and returned to the queue when the
    channel closes, so this is read-only.
    """
    import pika

    from .messages import MessageDecodeError, decode_aggregate, decode_simjob
    from .queue import connection_parameters, declare_topology

    settings = get_settings()
    conn = pika.BlockingConnection(connection_parameters(settings.amqp_url))
    ch = conn.channel()
    declare_topology(ch, settings)
    out: list[dict[str, Any]] = []
    for queue in (f"{settings.jobs_queue}.dead", f"{settings.aggregate_queue}.dead"):
        depth = ch.queue_declare(queue, durable=True, passive=True).method.message_count
        print(f"{queue}: {depth} message(s)", file=sys.stderr)
        for _ in range(min(a.limit, depth)):
            method, props, body = ch.basic_get(queue, auto_ack=False)
            if method is None:
                break
            entry: dict[str, Any] = {"queue": queue, "type": props.type}
            try:
                if queue.startswith(settings.jobs_queue):
                    m = decode_simjob(body)
                    entry.update(job_id=m.job_id, sweep_id=m.sweep_id, template=m.template, run_index=m.run_index)
                else:
                    entry.update(sweep_id=decode_aggregate(body).sweep_id)
            except MessageDecodeError as exc:
                entry["decode_error"] = str(exc)
            deaths = (props.headers or {}).get("x-death") or []
            if deaths:
                entry["x_death"] = [{"reason": d.get("reason"), "count": d.get("count"),
                                     "queue": d.get("queue")} for d in deaths]
            out.append(entry)
    ch.close()  # returns every fetched message to its queue
    conn.close()
    print(json.dumps(out, indent=2, default=str))
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="bskcloud-admin", description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init-db", help="create the database tables").set_defaults(fn=cmd_init_db)
    sp = sub.add_parser("create-user", help="create a user and print its API key")
    sp.add_argument("name")
    sp.add_argument("--role", choices=["user", "admin"], default="user")
    sp.add_argument("--key", help="use this API key instead of generating one")
    sp.add_argument("--max-runs-per-sweep", type=int)
    sp.add_argument("--max-active-jobs", type=int)
    sp.add_argument("--rate-limit", type=int, help="requests per minute")
    sp.set_defaults(fn=cmd_create_user)
    sp = sub.add_parser("disable-user")
    sp.add_argument("name")
    sp.set_defaults(fn=cmd_set_disabled, disable=True)
    sp = sub.add_parser("enable-user")
    sp.add_argument("name")
    sp.set_defaults(fn=cmd_set_disabled, disable=False)
    sub.add_parser("list-users").set_defaults(fn=cmd_list_users)
    sp = sub.add_parser("dlq", help="peek at dead-lettered messages (read-only)")
    sp.add_argument("--limit", type=int, default=20)
    sp.set_defaults(fn=cmd_dlq)
    a = p.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
