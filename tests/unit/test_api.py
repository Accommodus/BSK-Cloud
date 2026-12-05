"""REST API: auth, validation, limits (peer feedback from George), quotas and lifecycle."""

import pytest

from bskcloud.messages import decode_simjob
from bskcloud.submission import PRIORITY_SINGLE, PRIORITY_SWEEP
from tests.conftest import ADMIN_KEY, drain

API = "/api/v1"
DIAG = {"template": "diagnostic", "work_s": 0.01}
ORBIT_SHORT = {"template": "orbit", "simulation": {"duration_s": 100, "step_s": 10, "log_interval_s": 10}}


def jobs_queue(services):
    return services.queue.queues[services.settings.jobs_queue]


# ------------------------------------------------------------------ auth


def test_public_endpoints_need_no_key(client):
    client.headers.pop("X-API-Key")
    assert client.get("/healthz").status_code == 200
    assert {t["name"] for t in client.get(f"{API}/templates").json()} >= {"orbit", "attitude_rw"}
    assert client.get(f"{API}/templates/orbit").json()["schema"]["title"] == "OrbitScenario"
    assert client.post(f"{API}/validate", json=ORBIT_SHORT).json()["valid"] is True


def test_protected_endpoints_need_a_valid_key(client):
    client.headers.pop("X-API-Key")
    assert client.post(f"{API}/simulations", json={"scenario": DIAG}).status_code == 401
    assert client.get(f"{API}/jobs", headers={"X-API-Key": "wrong"}).status_code == 401
    assert client.get(f"{API}/jobs", headers={"Authorization": "Bearer test-demo-key"}).status_code == 200


def test_admin_only_endpoints(client):
    assert client.post(f"{API}/admin/users", json={"name": "bob"}).status_code == 403
    r = client.post(f"{API}/admin/users", json={"name": "bob", "max_runs_per_sweep": 5},
                    headers={"X-API-Key": ADMIN_KEY})
    assert r.status_code == 201
    bob_key = r.json()["api_key"]
    me = client.get(f"{API}/me", headers={"X-API-Key": bob_key}).json()
    assert me["name"] == "bob" and me["limits"]["max_runs_per_sweep"] == 5
    assert client.post(f"{API}/admin/users/bob/disable", headers={"X-API-Key": ADMIN_KEY}).status_code == 200
    from bskcloud.api.deps import auth_cache
    auth_cache.clear()
    assert client.get(f"{API}/me", headers={"X-API-Key": bob_key}).status_code == 401


# ------------------------------------------------------------------ single runs


def test_submit_queues_a_protobuf_message(client, services):
    r = client.post(f"{API}/simulations", json={"scenario": ORBIT_SHORT, "seed": 9,
                                                "overrides": {"orbit.inc_deg": 98}})
    assert r.status_code == 202, r.text
    body = r.json()
    assert body["queued"] and r.headers["Location"] == body["status_url"]
    [m] = jobs_queue(services)
    assert m.priority == PRIORITY_SINGLE
    msg = decode_simjob(m.body)
    assert msg.job_id == body["job_id"] and msg.seed == 9 and msg.params["orbit"]["inc_deg"] == 98
    st = client.get(body["status_url"]).json()
    assert st["status"] == "QUEUED" and st["source"] == "redis"


def test_invalid_scenarios_are_rejected_before_queueing(client, services):
    bad = [{"scenario": {"template": "orbit", "orbit": {"sma_km": 6000}}},
           {"scenario": ORBIT_SHORT, "overrides": {"orbit.nope": 1}},
           {"scenario": ORBIT_SHORT, "overrides": {"template": "diagnostic"}},
           {"scenario": {"template": "nope"}},
           {}]
    for body in bad:
        assert client.post(f"{API}/simulations", json=body).status_code == 422, body
    assert not jobs_queue(services)


def test_deployment_duration_limit(client, services):
    services.settings.max_duration_s = 1000
    r = client.post(f"{API}/simulations", json={"scenario": {**ORBIT_SHORT, "simulation": {
        "duration_s": 5000, "step_s": 10, "log_interval_s": 10}}})
    assert r.status_code == 422 and "limit" in r.text


def test_request_size_limit(client):
    r = client.post(f"{API}/simulations", content=b"{" + b" " * 2_000_000 + b"}",
                    headers={"Content-Type": "application/json"})
    assert r.status_code == 413


def test_job_visibility_is_per_user(client):
    job_id = client.post(f"{API}/simulations", json={"scenario": DIAG}).json()["job_id"]
    other = client.post(f"{API}/admin/users", json={"name": "eve"}, headers={"X-API-Key": ADMIN_KEY}).json()
    assert client.get(f"{API}/jobs/{job_id}", headers={"X-API-Key": other["api_key"]}).status_code == 404
    assert client.get(f"{API}/jobs/{job_id}", headers={"X-API-Key": ADMIN_KEY}).status_code == 200
    assert client.get(f"{API}/jobs/not-a-uuid").status_code == 404


def test_results_before_completion_is_409(client):
    job_id = client.post(f"{API}/simulations", json={"scenario": DIAG}).json()["job_id"]
    assert client.get(f"{API}/jobs/{job_id}/results").status_code == 409


def test_full_lifecycle_with_signed_downloads(client, services, processor):
    job_id = client.post(f"{API}/simulations", json={"scenario": {**DIAG, "output_kb": 4}}).json()["job_id"]
    drain(services, processor)
    st = client.get(f"{API}/jobs/{job_id}").json()
    assert st["status"] == "DONE" and st["progress"] == 1.0
    res = client.get(f"{API}/jobs/{job_id}/results").json()
    assert res["attempts"] == 1 and res["metrics"]["work_s"] == pytest.approx(0.01)
    assert res["timings"]["queue_wait_s"] is not None
    for f in res["files"]:
        r = client.get(f["url"].replace("http://testserver", ""))
        assert r.status_code == 200 and len(r.content) == f["size"]
    listed = client.get(f"{API}/jobs").json()
    assert listed["total"] == 1 and listed["items"][0]["status"] == "DONE"
    assert client.get(f"{API}/jobs/{job_id}/scenario").json()["scenario"]["template"] == "diagnostic"


def test_status_falls_back_to_database_when_redis_is_lost(client, services, processor):
    job_id = client.post(f"{API}/simulations", json={"scenario": DIAG}).json()["job_id"]
    drain(services, processor)
    services.state.r.flushall()
    st = client.get(f"{API}/jobs/{job_id}").json()
    assert st["status"] == "DONE" and st["source"] == "database"
    assert client.get(f"{API}/jobs/{job_id}").json()["source"] == "redis"  # cache re-seeded


def test_cancel_queued_job(client, services, processor):
    job_id = client.post(f"{API}/simulations", json={"scenario": DIAG}).json()["job_id"]
    assert client.delete(f"{API}/jobs/{job_id}").json()["cancelled"] is True
    drain(services, processor)  # the worker acknowledges the cancelled job without running it
    assert client.get(f"{API}/jobs/{job_id}").json()["status"] == "CANCELLED"
    assert client.delete(f"{API}/jobs/{job_id}").json()["cancelled"] is False


def test_rerun_copies_the_scenario(client, services):
    job_id = client.post(f"{API}/simulations", json={"scenario": DIAG, "seed": 5}).json()["job_id"]
    r = client.post(f"{API}/jobs/{job_id}/rerun")
    assert r.status_code == 202 and r.json()["job_id"] != job_id
    assert len(jobs_queue(services)) == 2


def test_saved_scenarios(client, services):
    r = client.post(f"{API}/scenarios", json={"name": "my orbit", "scenario": ORBIT_SHORT})
    assert r.status_code == 201
    sid = r.json()["id"]
    assert [s["id"] for s in client.get(f"{API}/scenarios").json()] == [sid]
    r = client.post(f"{API}/simulations", json={"scenario_id": sid, "overrides": {"orbit.ecc": 0.01}})
    assert r.status_code == 202
    assert decode_simjob(jobs_queue(services)[0].body).params["orbit"]["ecc"] == 0.01
    assert client.delete(f"{API}/scenarios/{sid}").status_code == 200


# ------------------------------------------------------------------ limits on sweeps (George's concern)


def mc_body(n, **extra):
    return {"name": "mc", "kind": "monte_carlo", "num_runs": n, "base": DIAG, **extra}


def test_sweep_cap_rejects_before_anything_is_created(client, services):
    r = client.post(f"{API}/sweeps", json=mc_body(10_000))
    assert r.status_code == 422 and "limit is 200" in r.text
    assert not jobs_queue(services)
    assert client.get(f"{API}/sweeps").json()["total"] == 0


def test_per_user_sweep_cap(client):
    key = client.post(f"{API}/admin/users", json={"name": "carol", "max_runs_per_sweep": 3},
                      headers={"X-API-Key": ADMIN_KEY}).json()["api_key"]
    assert client.post(f"{API}/sweeps", json=mc_body(4), headers={"X-API-Key": key}).status_code == 422
    assert client.post(f"{API}/sweeps", json=mc_body(3), headers={"X-API-Key": key}).status_code == 202


def test_active_job_quota(client, services):
    key = client.post(f"{API}/admin/users", json={"name": "dan", "max_active_jobs": 5},
                      headers={"X-API-Key": ADMIN_KEY}).json()["api_key"]
    h = {"X-API-Key": key}
    assert client.post(f"{API}/sweeps", json=mc_body(4), headers=h).status_code == 202
    r = client.post(f"{API}/sweeps", json=mc_body(2), headers=h)
    assert r.status_code == 429 and "quota" in r.text
    assert client.post(f"{API}/simulations", json={"scenario": DIAG}, headers=h).status_code == 202
    assert client.post(f"{API}/simulations", json={"scenario": DIAG}, headers=h).status_code == 429


def test_submission_rate_limit(client, services):
    services.settings.submit_rate_limit_per_minute = 3
    codes = [client.post(f"{API}/simulations", json={"scenario": DIAG}).status_code for _ in range(5)]
    assert codes == [202, 202, 202, 429, 429]
    r = client.post(f"{API}/simulations", json={"scenario": DIAG})
    assert "Retry-After" in r.headers


def test_sweep_with_invalid_generated_runs(client, services):
    body = {"kind": "monte_carlo", "num_runs": 30, "seed": 1,
            "base": {**ORBIT_SHORT, "orbit": {"sma_km": 6600, "ecc": 0}},
            "dispersions": [{"path": "orbit.sma_km", "distribution": "normal", "std": 500}]}
    r = client.post(f"{API}/sweeps", json=body)
    assert r.status_code == 422 and r.json()["detail"]["invalid_runs"]
    assert not jobs_queue(services)


def test_sweep_dry_run(client, services):
    r = client.post(f"{API}/sweeps?dry_run=true", json={
        "kind": "grid", "base": ORBIT_SHORT, "parameters": [{"path": "orbit.inc_deg", "values": [0, 45, 90]}]})
    assert r.status_code == 200 and r.json()["total_runs"] == 3
    assert not jobs_queue(services)


def test_sweep_lifecycle(client, services, processor):
    r = client.post(f"{API}/sweeps", json=mc_body(6, seed=3))
    assert r.status_code == 202
    sid = r.json()["sweep_id"]
    assert {m.priority for m in jobs_queue(services)} == {PRIORITY_SWEEP}
    assert client.get(f"{API}/sweeps/{sid}/results").status_code == 409
    drain(services, processor)
    st = client.get(f"{API}/sweeps/{sid}").json()
    assert (st["status"], st["done"], st["total"], st["progress"]) == ("DONE", 6, 6, 1.0)
    res = client.get(f"{API}/sweeps/{sid}/results").json()
    assert res["summary"]["done"] == 6 and {f["name"] for f in res["files"]} == {"summary.json", "results.csv"}
    jobs = client.get(f"{API}/sweeps/{sid}/jobs").json()
    assert jobs["total"] == 6 and all(j["metrics"] for j in jobs["items"])
    assert client.get(f"{API}/sweeps/{sid}/spec").json()["spec"]["num_runs"] == 6


def test_cancel_sweep(client, services, processor):
    sid = client.post(f"{API}/sweeps", json=mc_body(5)).json()["sweep_id"]
    assert client.delete(f"{API}/sweeps/{sid}").json()["cancelled_jobs"] == 5
    drain(services, processor)
    st = client.get(f"{API}/sweeps/{sid}").json()
    assert st["status"] == "CANCELLED" and st["cancelled"] == 5


def test_system_stats(client):
    stats = client.get(f"{API}/system/stats", headers={"X-API-Key": ADMIN_KEY}).json()
    assert "queues" in stats and "workers" in stats
