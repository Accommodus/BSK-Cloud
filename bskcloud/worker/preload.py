"""Warm-up imported once per process that forks simulation children.

With the default ``forkserver`` start method this module is imported by the
multiprocessing fork server: a small, single-threaded process started next to
the worker. Every job is forked from it, so children start with Basilisk and
the output writers already loaded, and they never inherit the worker's own
threads or locks (pika, boto3 transfer pools, pyarrow's thread pool), the
classic cause of fork-after-threads deadlocks.

With ``fork`` the worker calls :func:`preload` itself before forking.
"""

from __future__ import annotations

import logging

log = logging.getLogger("bskcloud.worker")


def preload() -> bool:
    """Import Basilisk and warm the single-threaded output writers. Returns False without Basilisk."""
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot  # noqa: F401
        import pyarrow.parquet  # noqa: F401  (imported only: using it here would start threads)

        try:  # pyarrow imports pandas lazily on first use; importing it starts no threads
            import pandas  # noqa: F401
            import pyarrow.pandas_compat  # noqa: F401
        except ImportError:
            pass

        from ..sim import attitude, diagnostic, orbit  # noqa: F401
        from ..sim.outputs import warm_up

        warm_up()
        _warm_storage_client()
        return True
    except ImportError as exc:
        log.warning("Basilisk templates unavailable (%s); only the diagnostic template will run", exc)
        return False


def _warm_storage_client() -> None:
    """Load the object-store client libraries and service models once.

    boto3 caches parsed service models on its default session; creating one
    client here means every child creates its own S3 client from that cache
    (no network calls, no threads, so it is safe to fork afterwards).
    """
    try:
        from ..config import get_settings

        s = get_settings()
        if s.storage_backend == "s3":
            import boto3

            boto3.client("s3", region_name=s.s3_region, endpoint_url=s.s3_endpoint_url,
                         aws_access_key_id="warm-up", aws_secret_access_key="warm-up")
        elif s.storage_backend == "gcs":
            import google.cloud.storage  # noqa: F401
    except Exception as exc:  # never fatal: children simply start colder
        log.debug("storage warm-up skipped: %s", exc)


BASILISK_AVAILABLE = preload()
