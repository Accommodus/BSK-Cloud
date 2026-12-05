"""Sweep statistics."""

import csv
import io

import numpy as np
import pytest

from bskcloud.aggregation import describe, results_csv, summarize


def test_describe_matches_numpy():
    vals = list(np.random.default_rng(0).normal(5, 2, 500))
    d = describe(vals + [float("nan"), None])
    assert d["count"] == 500
    assert d["mean"] == pytest.approx(np.mean(vals))
    assert d["std"] == pytest.approx(np.std(vals, ddof=1))
    assert d["p50"] == pytest.approx(np.median(vals))
    assert d["p95"] == pytest.approx(np.percentile(vals, 95))
    assert sum(d["histogram"]["counts"]) == 500
    assert describe([]) == {"count": 0}


def rows():
    out = []
    for i in range(10):
        out.append({"run_index": i, "job_id": f"j{i}", "seed": i, "status": "DONE" if i < 8 else "FAILED",
                    "overrides": {"control.K": float(i)},
                    "metrics": {"final_pointing_error_deg": 0.1 * i, "wheel_saturated": i % 4 == 0,
                                "pointing_mode": "nadir"} if i < 8 else {},
                    "queue_wait_s": 0.5, "run_time_s": 1.0 + i, "sim_time_s": 0.5, "upload_time_s": 0.1,
                    "attempts": 1, "error": None if i < 8 else "boom"})
    return out


def test_summarize():
    s = summarize(rows())
    assert (s["runs"], s["done"], s["failed"]) == (10, 8, 2)
    assert s["metrics"]["final_pointing_error_deg"]["count"] == 8
    assert s["metrics"]["final_pointing_error_deg"]["max"] == pytest.approx(0.7)
    assert s["fraction_wheel_saturated"] == pytest.approx(2 / 8)
    assert "pointing_mode" not in s["metrics"]  # strings are not aggregated
    assert s["timings"]["run_time_s"]["mean"] == pytest.approx(np.mean([1.0 + i for i in range(8)]))


def test_results_csv():
    table = list(csv.DictReader(io.StringIO(results_csv(rows()).decode())))
    assert len(table) == 10
    assert table[3]["control.K"] == "3.0" and table[9]["error"] == "boom"
    assert "final_pointing_error_deg" in table[0]
