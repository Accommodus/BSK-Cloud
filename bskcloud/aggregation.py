"""Sweep fan-in: summary statistics over all runs of a sweep.

Aggregation is idempotent: it recomputes everything from PostgreSQL and
overwrites ``sweeps/<id>/summary.json`` and ``results.csv``. That is what lets
the worker (and the reconciler) publish an aggregation job more than once
without harm.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import math
from typing import Any, Optional

import numpy as np

from .db import repo
from .db.models import JobStatus, Sweep, SweepStatus
from .services import Services

log = logging.getLogger(__name__)

PERCENTILES = (5, 25, 50, 75, 95)


def describe(values: list[float]) -> dict[str, Any]:
    arr = np.asarray([v for v in values if v is not None and math.isfinite(v)], dtype=float)
    if arr.size == 0:
        return {"count": 0}
    out = {
        "count": int(arr.size),
        "mean": float(arr.mean()),
        "std": float(arr.std(ddof=1)) if arr.size > 1 else 0.0,
        "min": float(arr.min()),
        "max": float(arr.max()),
    }
    for p, v in zip(PERCENTILES, np.percentile(arr, PERCENTILES)):
        out[f"p{p}"] = float(v)
    counts, edges = np.histogram(arr, bins=min(30, max(5, int(math.sqrt(arr.size)))))
    out["histogram"] = {"counts": counts.tolist(), "edges": [float(e) for e in edges]}
    return out


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """rows: one dict per run with 'status', 'metrics', 'overrides', timings."""
    done = [r for r in rows if r["status"] == JobStatus.DONE]
    numeric: dict[str, list[float]] = {}
    boolean: dict[str, list[bool]] = {}
    for r in done:
        for k, v in (r.get("metrics") or {}).items():
            if isinstance(v, bool):
                boolean.setdefault(k, []).append(v)
            elif isinstance(v, (int, float)) and v is not None:
                numeric.setdefault(k, []).append(float(v))
    timing = {
        k: describe([r[k] for r in done if r.get(k) is not None])
        for k in ("queue_wait_s", "run_time_s", "sim_time_s", "upload_time_s")
    }
    for t in timing.values():
        t.pop("histogram", None)
    summary = {
        "runs": len(rows),
        "done": len(done),
        "failed": sum(1 for r in rows if r["status"] == JobStatus.FAILED),
        "cancelled": sum(1 for r in rows if r["status"] == JobStatus.CANCELLED),
        "metrics": {k: describe(v) for k, v in sorted(numeric.items())},
        "fractions": {k: float(np.mean(v)) for k, v in sorted(boolean.items())},
        "timings": timing,
    }
    # Headline numbers the proposal calls out.
    if "wheel_saturated" in boolean:
        summary["fraction_wheel_saturated"] = summary["fractions"]["wheel_saturated"]
    if "final_pointing_error_deg" in numeric:
        summary["final_pointing_error_deg"] = {
            k: summary["metrics"]["final_pointing_error_deg"].get(k) for k in ("mean", "p50", "p95", "max")
        }
    return summary


def results_csv(rows: list[dict[str, Any]]) -> bytes:
    override_keys = sorted({k for r in rows for k in (r.get("overrides") or {})})
    metric_keys = sorted({k for r in rows for k, v in (r.get("metrics") or {}).items() if not isinstance(v, (list, dict))})
    header = ["run_index", "job_id", "status", "seed", *override_keys, *metric_keys,
              "queue_wait_s", "run_time_s", "sim_time_s", "upload_time_s", "attempts", "error"]
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(header)
    for r in rows:
        ov, m = r.get("overrides") or {}, r.get("metrics") or {}
        w.writerow([r["run_index"], r["job_id"], r["status"], r["seed"], *[ov.get(k) for k in override_keys],
                    *[m.get(k) for k in metric_keys], r.get("queue_wait_s"), r.get("run_time_s"),
                    r.get("sim_time_s"), r.get("upload_time_s"), r.get("attempts"), r.get("error") or ""])
    return buf.getvalue().encode()


def collect_rows(services: Services, sweep_id: str) -> list[dict[str, Any]]:
    with services.db.session() as s:
        pairs = repo.sweep_results(s, sweep_id)
        return [
            {
                "run_index": j.run_index,
                "job_id": str(j.id),
                "status": j.status,
                "seed": j.seed,
                "overrides": j.overrides or {},
                "metrics": (r.metrics if r is not None else {}),
                "queue_wait_s": j.queue_wait_s,
                "run_time_s": j.run_time_s,
                "sim_time_s": j.sim_time_s,
                "upload_time_s": j.upload_time_s,
                "attempts": j.attempts,
                "error": j.error,
            }
            for j, r in pairs
        ]


def aggregate_sweep(services: Services, sweep_id: str) -> Optional[dict[str, Any]]:
    """Compute and store a sweep summary. Safe to call repeatedly."""
    with services.db.session() as s:
        sweep: Optional[Sweep] = s.get(Sweep, sweep_id)
        if sweep is None:
            log.warning("aggregation requested for unknown sweep", extra={"sweep_id": sweep_id})
            return None
        counts = repo.sweep_status_counts(s, sweep_id)
    active = sum(counts.get(st, 0) for st in JobStatus.ACTIVE)
    if active:
        # A stale trigger (e.g. Redis counters rebuilt incorrectly); the last job will re-trigger.
        log.info("sweep still has active jobs; skipping aggregation", extra={"sweep_id": sweep_id, "active": active})
        return None

    rows = collect_rows(services, sweep_id)
    summary = summarize(rows)
    summary["sweep_id"] = sweep_id
    keys = {
        "summary": f"sweeps/{sweep_id}/summary.json",
        "csv": f"sweeps/{sweep_id}/results.csv",
    }
    files = []
    data = json.dumps(summary, indent=1).encode()
    files.append({"name": "summary.json", "key": keys["summary"], "content_type": "application/json",
                  "size": services.storage.put_bytes(keys["summary"], data, "application/json"), "kind": "summary"})
    csv_bytes = results_csv(rows)
    files.append({"name": "results.csv", "key": keys["csv"], "content_type": "text/csv",
                  "size": services.storage.put_bytes(keys["csv"], csv_bytes, "text/csv"), "kind": "table"})

    with services.db.session() as s:
        sweep = s.get(Sweep, sweep_id)
        assert sweep is not None
        sweep.summary = summary
        sweep.summary_files = files
        sweep.done_count = summary["done"]
        sweep.failed_count = summary["failed"]
        sweep.cancelled_count = summary["cancelled"]
        final_status = sweep.status if sweep.status == SweepStatus.CANCELLED else SweepStatus.DONE
        if sweep.status not in SweepStatus.TERMINAL:
            sweep.status = SweepStatus.DONE
            from .db.models import utcnow

            sweep.completed_at = utcnow()
    services.state.set_sweep_status(sweep_id, final_status)
    log.info("sweep aggregated", extra={"sweep_id": sweep_id, "done": summary["done"], "failed": summary["failed"]})
    return summary
