"""End-to-end tests against a running deployment (docker compose or GKE).

    docker compose up -d
    BSK_API_URL=http://localhost:8000 BSK_API_KEY=demo-key pytest -m integration
"""

from __future__ import annotations

import io
import os

import pytest

from bskcloud.client import APIError, Client

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.environ.get("BSK_API_URL"), reason="set BSK_API_URL to run against a live stack"),
]


@pytest.fixture(scope="module")
def api():
    with Client(os.environ["BSK_API_URL"], os.environ.get("BSK_API_KEY", "demo-key")) as c:
        yield c


def test_ready(api):
    assert api.health()["status"] == "ok"


def test_auth_required():
    with Client(os.environ["BSK_API_URL"], "not-a-key", max_retries=0) as bad:
        with pytest.raises(APIError) as exc:
            bad.jobs()
    assert exc.value.status_code == 401


def test_attitude_job_end_to_end(api, tmp_path):
    import pandas as pd

    job = api.submit({"template": "attitude_rw", "control": {"pointing_mode": "nadir"},
                      "simulation": {"duration_s": 300, "step_s": 0.1, "log_interval_s": 1, "vizard": True}})
    st = api.wait(job["job_id"], timeout=300)
    assert st["status"] == "DONE", st
    res = api.results(job["job_id"])
    assert {f["kind"] for f in res["files"]} >= {"telemetry", "preview", "vizard"}
    paths = {p.name: p for p in api.download_results(job["job_id"], tmp_path)}
    df = pd.read_parquet(paths["telemetry.parquet"])
    assert len(df) == res["metrics"]["num_samples"] == 301
    assert res["timings"]["queue_wait_s"] is not None


def test_orbit_job_end_to_end(api):
    job = api.submit({"template": "orbit", "environment": {"j2": True},
                      "simulation": {"duration_s": 5800, "step_s": 10, "log_interval_s": 30, "vizard": False}})
    assert api.wait(job["job_id"], timeout=300)["status"] == "DONE"
    m = api.results(job["job_id"])["metrics"]
    assert m["delta_raan_deg"] < 0  # J2 nodal regression (prograde orbit)


def test_sweep_fan_out_and_fan_in(api, tmp_path):
    sw = api.submit_sweep({"name": "integration mc", "kind": "monte_carlo", "num_runs": 12, "seed": 5,
                           "base": {"template": "diagnostic", "work_s": 0.2}})
    st = api.wait_sweep(sw["sweep_id"], timeout=600)
    assert (st["status"], st["done"], st["failed"], st["total"]) == ("DONE", 12, 0, 12)
    res = api.sweep_results(sw["sweep_id"])
    assert res["summary"]["done"] == 12
    jobs = list(api.iter_sweep_jobs(sw["sweep_id"]))
    assert sorted(j["run_index"] for j in jobs) == list(range(12))
    names = {p.name for p in api.download_sweep_results(sw["sweep_id"], tmp_path)}
    assert names == {"summary.json", "results.csv"}


def test_poison_job_is_dead_lettered(api):
    job = api.submit({"template": "diagnostic", "work_s": 0.1, "crash_probability": 1.0})
    st = api.wait(job["job_id"], timeout=300)
    assert st["status"] == "FAILED" and st["attempt"] == 3
    assert "exit code 17" in (st.get("error") or "")


def test_transient_failures_are_retried(api):
    # With p=0.5 per attempt, most of 20 runs succeed within 3 attempts; none may be lost.
    sw = api.submit_sweep({"kind": "monte_carlo", "num_runs": 20, "seed": 11,
                           "base": {"template": "diagnostic", "work_s": 0.05, "fail_probability": 0.5}})
    st = api.wait_sweep(sw["sweep_id"], timeout=600)
    assert st["done"] + st["failed"] == 20
    jobs = list(api.iter_sweep_jobs(sw["sweep_id"]))
    assert any(j["attempts"] > 1 and j["status"] == "DONE" for j in jobs)
    assert all(j["attempts"] == 3 for j in jobs if j["status"] == "FAILED")


def test_sweep_cap_enforced(api):
    me = api.me()
    with pytest.raises(APIError) as exc:
        api.submit_sweep({"kind": "monte_carlo", "num_runs": me["limits"]["max_runs_per_sweep"] + 1,
                          "base": {"template": "diagnostic"}})
    assert exc.value.status_code == 422
