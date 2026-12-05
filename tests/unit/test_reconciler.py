"""Reconciler: repairs the system after broker outages, Redis loss and lost messages."""

import datetime as dt

from sqlalchemy import update

from bskcloud.db.models import Job
from bskcloud.reconciler import Reconciler
from tests.conftest import drain

API = "/api/v1"
DIAG = {"template": "diagnostic", "work_s": 0.01}


def test_jobs_lost_in_a_broker_outage_are_republished(client, services, processor):
    services.queue.fail_next = 10  # broker down during submission (publisher retries exhausted)
    r = client.post(f"{API}/simulations", json={"scenario": DIAG})
    assert r.status_code == 202 and r.json()["queued"] is False  # accepted: it is durable in PostgreSQL
    job_id = r.json()["job_id"]
    services.queue.fail_next = 0
    rec = Reconciler(services)
    assert rec.republish_unpublished() == 0  # still inside the grace period
    services.settings.unpublished_grace_s = 0
    assert rec.republish_unpublished() == 1
    assert rec.republish_unpublished() == 0  # published_at now set
    drain(services, processor)
    assert client.get(f"{API}/jobs/{job_id}").json()["status"] == "DONE"


def test_sweep_counters_rebuilt_after_redis_loss(client, services, processor):
    sid = client.post(f"{API}/sweeps", json={"kind": "monte_carlo", "num_runs": 4, "base": DIAG}).json()["sweep_id"]
    q = services.queue.queues[services.settings.jobs_queue]
    first_two = [q.popleft(), q.popleft()]
    for m in first_two:
        processor.process_simjob(m.body, wait_fn=lambda s: None)
    services.state.r.flushall()  # Redis restarted without persistence
    assert Reconciler(services).run_once()["rebuilt_sweeps"] == 1
    st = services.state.get_sweep_status(sid)
    assert (st["done"], st["total"]) == (2, 4)
    for m in first_two:  # redeliveries after the rebuild are still not double-counted
        processor.process_simjob(m.body, redelivered=True, wait_fn=lambda s: None)
    assert services.state.get_sweep_status(sid)["done"] == 2
    drain(services, processor)
    assert client.get(f"{API}/sweeps/{sid}").json()["status"] == "DONE"


def test_lost_aggregation_message_is_recovered(client, services, processor):
    sid = client.post(f"{API}/sweeps", json={"kind": "monte_carlo", "num_runs": 3, "base": DIAG}).json()["sweep_id"]
    q = services.queue.queues[services.settings.jobs_queue]
    while q:
        processor.process_simjob(q.popleft().body, wait_fn=lambda s: None)
    services.queue.queues[services.settings.aggregate_queue].clear()  # message lost
    rec = Reconciler(services)
    assert rec.trigger_missing_aggregations() == 0  # recent completions: give the normal path time
    with services.db.session() as s:
        s.execute(update(Job).where(Job.sweep_id == sid).values(
            finished_at=dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=1)))
    assert rec.trigger_missing_aggregations() == 1
    drain(services, processor)
    assert client.get(f"{API}/sweeps/{sid}").json()["status"] == "DONE"
    assert rec.trigger_missing_aggregations() == 0  # summary exists now
