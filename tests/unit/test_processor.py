"""Worker message handling: exactly-once results under redelivery, retries and crashes.

These tests drive ``JobProcessor`` directly with the message bodies the API
published, replaying RabbitMQ behaviour (requeue, dead-letter, redelivery after
a lost ack) by hand.
"""

from __future__ import annotations

from sqlalchemy import func, select

from bskcloud.db.models import Job, JobAttempt, Result
from bskcloud.messages import decode_simjob
from bskcloud.worker.executor import InlineExecutor, Outcome
from bskcloud.worker.processor import Decision, JobProcessor
from tests.conftest import drain

API = "/api/v1"
DIAG = {"template": "diagnostic", "work_s": 0.01}


def submit(client, scenario=None, **kw) -> str:
    r = client.post(f"{API}/simulations", json={"scenario": scenario or DIAG, **kw})
    assert r.status_code == 202, r.text
    return r.json()["job_id"]


def pop(services):
    return services.queue.queues[services.settings.jobs_queue].popleft()


def attempts_by_outcome(services, job_id):
    with services.db.session() as s:
        rows = s.scalars(select(JobAttempt).where(JobAttempt.job_id == job_id).order_by(JobAttempt.id))
        return [a.outcome for a in rows]


def result_count(services, job_id):
    with services.db.session() as s:
        return s.scalar(select(func.count()).select_from(Result).where(Result.job_id == job_id))


def db_job(services, job_id) -> Job:
    with services.db.session() as s:
        return s.get(Job, job_id)


class ScriptedExecutor:
    """Returns pre-programmed outcomes, falling back to the real inline executor."""

    def __init__(self, services, outcomes):
        self.inner = InlineExecutor(services.settings, services.state, services.storage)
        self.outcomes = list(outcomes)
        self.calls = 0

    def run(self, msg, attempt, wait_fn):
        self.calls += 1
        if self.outcomes:
            o = self.outcomes.pop(0)
            if o is not None:
                return o
        return self.inner.run(msg, attempt, wait_fn)


def processor_with(services, outcomes) -> tuple[JobProcessor, ScriptedExecutor]:
    ex = ScriptedExecutor(services, outcomes)
    return JobProcessor(services, ex, "test-worker"), ex


# --------------------------------------------------------------------------- happy path / duplicates


def test_success_then_lost_ack_redelivery_is_not_rerun(client, services):
    """Worker commits the result, then dies before basic_ack: RabbitMQ redelivers."""
    job_id = submit(client)
    m = pop(services)
    proc, ex = processor_with(services, [])
    assert proc.process_simjob(m.body, wait_fn=lambda s: None) is Decision.ACK
    assert proc.process_simjob(m.body, redelivered=True, wait_fn=lambda s: None) is Decision.ACK
    assert ex.calls == 1  # the simulation ran once
    assert result_count(services, job_id) == 1
    assert attempts_by_outcome(services, job_id) == ["succeeded", "duplicate"]
    assert db_job(services, job_id).attempts == 1


def test_duplicate_deliveries_do_not_inflate_sweep_counters(client, services):
    """Chetan's question: retried/duplicated jobs must not double-count toward fan-in."""
    r = client.post(f"{API}/sweeps", json={"kind": "monte_carlo", "num_runs": 4, "base": DIAG})
    sid = r.json()["sweep_id"]
    msgs = list(services.queue.queues[services.settings.jobs_queue])
    services.queue.queues[services.settings.jobs_queue].clear()
    proc, _ = processor_with(services, [])
    # Every message delivered three times (e.g. two lost acks each).
    for m in msgs[:3]:
        for i in range(3):
            assert proc.process_simjob(m.body, redelivered=i > 0, wait_fn=lambda s: None) is Decision.ACK
    st = services.state.get_sweep_status(sid)
    assert st["done"] == 3 and st["status"] == "RUNNING"
    assert not services.queue.queues[services.settings.aggregate_queue]  # not complete yet
    proc.process_simjob(msgs[3].body, wait_fn=lambda s: None)
    proc.process_simjob(msgs[3].body, redelivered=True, wait_fn=lambda s: None)
    st = services.state.get_sweep_status(sid)
    assert st["done"] == 4 and st["status"] == "AGGREGATING"
    agg = services.queue.queues[services.settings.aggregate_queue]
    # The first completion requests aggregation; a duplicate that arrives before the
    # summary exists may request it again (in case the first worker died before
    # publishing). Aggregation is idempotent, so extra requests are harmless.
    assert 1 <= len(agg) <= 2
    while agg:
        assert proc.process_aggregate(agg.popleft().body) is Decision.ACK
    assert client.get(f"{API}/sweeps/{sid}").json()["status"] == "DONE"
    # Once summarized, further duplicates no longer trigger aggregation.
    proc.process_simjob(msgs[0].body, redelivered=True, wait_fn=lambda s: None)
    assert not agg
    summary = client.get(f"{API}/sweeps/{sid}/results").json()["summary"]
    assert summary["runs"] == 4 and summary["done"] == 4


def test_aggregation_is_idempotent(client, services, processor):
    sid = client.post(f"{API}/sweeps", json={"kind": "monte_carlo", "num_runs": 3, "base": DIAG}).json()["sweep_id"]
    drain(services, processor)
    first = client.get(f"{API}/sweeps/{sid}/results").json()["summary"]
    from bskcloud.messages import encode_aggregate
    assert processor.process_aggregate(encode_aggregate(sid, "test")) is Decision.ACK
    assert client.get(f"{API}/sweeps/{sid}/results").json()["summary"]["done"] == first["done"] == 3


def test_conditional_done_update_rejects_a_second_writer(client, services):
    """Two workers executed the same job (e.g. a consumer timeout): only one result row survives."""
    from bskcloud.db import repo

    job_id = submit(client)
    with services.db.session() as s:
        assert repo.mark_running(s, job_id, "w1", 1, __import__("bskcloud.db.models", fromlist=["utcnow"]).utcnow())
    timings = {"queue_wait_s": 0.1, "run_time_s": 1.0, "sim_time_s": 0.5, "upload_time_s": 0.1}
    with services.db.session() as s:
        assert repo.complete_job(s, job_id, None, {"m": 1}, [], "w1", 1, timings) is True
    with services.db.session() as s:
        assert repo.complete_job(s, job_id, None, {"m": 2}, [], "w2", 1, timings) is False
    assert result_count(services, job_id) == 1
    with services.db.session() as s:
        assert s.get(Result, job_id).metrics == {"m": 1}


# --------------------------------------------------------------------------- retries and the DLQ


def test_transient_failure_is_retried_then_succeeds(client, services):
    job_id = submit(client)
    proc, ex = processor_with(services, [Outcome("error", error="RuntimeError: transient")])
    decisions = drain(services, proc)
    assert decisions == [Decision.REQUEUE, Decision.ACK]
    assert db_job(services, job_id).status == "DONE"
    assert attempts_by_outcome(services, job_id) == ["retrying", "succeeded"]
    res = client.get(f"{API}/jobs/{job_id}/results").json()
    assert res["attempts"] == 2


def test_permanent_failure_goes_to_dead_letter_after_three_attempts(client, services):
    job_id = submit(client, {**DIAG, "fail_probability": 1.0})
    proc = JobProcessor(services, InlineExecutor(services.settings, services.state, services.storage), "w")
    decisions = drain(services, proc)
    assert decisions == [Decision.REQUEUE, Decision.REQUEUE, Decision.DEAD_LETTER]
    assert len(services.queue.queues["sim.jobs.dead"]) == 1
    job = db_job(services, job_id)
    assert job.status == "FAILED" and job.attempts == 3 and "injected failure" in job.error
    st = client.get(f"{API}/jobs/{job_id}").json()
    assert st["status"] == "FAILED" and st["attempt"] == 3
    assert attempts_by_outcome(services, job_id) == ["retrying", "retrying", "dead_lettered"]


def test_crash_outcomes_count_as_attempts(client, services):
    job_id = submit(client)
    crash = Outcome("crashed", error="simulation process died (exit code -9)", exit_code=-9)
    proc, ex = processor_with(services, [crash, crash, crash])
    assert drain(services, proc) == [Decision.REQUEUE, Decision.REQUEUE, Decision.DEAD_LETTER]
    assert db_job(services, job_id).status == "FAILED"


def test_poison_job_that_kills_the_worker_is_dead_lettered(client, services):
    """If the whole worker dies mid-job, no outcome is recorded; the Redis attempt
    counter (incremented *before* running) still stops the redelivery loop."""
    job_id = submit(client)
    m = pop(services)
    for _ in range(3):  # three workers died while running it
        services.state.incr_attempts(job_id)
    proc, ex = processor_with(services, [])
    assert proc.process_simjob(m.body, redelivered=True, wait_fn=lambda s: None) is Decision.DEAD_LETTER
    assert ex.calls == 0
    job = db_job(services, job_id)
    assert job.status == "FAILED" and "giving up after 3 attempts" in job.error


def test_attempt_of_a_killed_worker_is_recorded_as_lost(client, services):
    """A worker that is SIGKILLed mid-run leaves its attempt row open; the redelivered
    attempt closes it as lost so the attempt history does not show phantom runs."""
    from bskcloud.db import repo

    job_id = submit(client)
    m = pop(services)
    services.state.incr_attempts(job_id)  # the dead worker had started attempt 1
    with services.db.session() as s:
        repo.start_attempt(s, job_id, 1, "dead-worker", redelivered=False)
    proc, _ = processor_with(services, [])
    assert proc.process_simjob(m.body, redelivered=True, wait_fn=lambda s: None) is Decision.ACK
    assert attempts_by_outcome(services, job_id) == ["lost", "succeeded"]


def test_timeout_outcome_is_retried(client, services):
    job_id = submit(client)
    proc, _ = processor_with(services, [Outcome("timeout", error="attempt exceeded 3600 s wall clock")])
    assert drain(services, proc) == [Decision.REQUEUE, Decision.ACK]
    assert db_job(services, job_id).status == "DONE"


def test_worker_shutdown_requeues_without_charging_an_attempt(client, services):
    job_id = submit(client)
    proc, _ = processor_with(services, [Outcome("aborted", error="worker shutting down")])
    assert drain(services, proc) == [Decision.REQUEUE, Decision.ACK]
    job = db_job(services, job_id)
    assert job.status == "DONE" and job.attempts == 1
    assert attempts_by_outcome(services, job_id) == ["requeued", "succeeded"]


# --------------------------------------------------------------------------- bad messages and cancellation


def test_undecodable_message_is_dead_lettered(processor):
    assert processor.process_simjob(b"\x00garbage") is Decision.DEAD_LETTER


def test_unknown_job_is_dead_lettered(client, services, processor):
    job_id = submit(client)
    m = pop(services)
    with services.db.session() as s:
        s.delete(s.get(Job, job_id))
    assert processor.process_simjob(m.body, wait_fn=lambda s: None) is Decision.DEAD_LETTER


def test_cancelled_job_is_acked_without_running(client, services):
    job_id = submit(client)
    client.delete(f"{API}/jobs/{job_id}")
    proc, ex = processor_with(services, [])
    assert drain(services, proc) == [Decision.ACK]
    assert ex.calls == 0 and result_count(services, job_id) == 0


def test_cancellation_during_run(client, services):
    job_id = submit(client)
    proc, _ = processor_with(services, [Outcome("cancelled", error="cancelled by user")])
    # The API marks the job cancelled while it runs; the worker then reports "cancelled".
    m = pop(services)
    client.delete(f"{API}/jobs/{job_id}")
    assert proc.process_simjob(m.body, wait_fn=lambda s: None) is Decision.ACK
    assert db_job(services, job_id).status == "CANCELLED"


def test_published_message_carries_the_job_parameters(client, services):
    job_id = submit(client, {**DIAG, "output_kb": 3}, seed=77)
    msg = decode_simjob(pop(services).body)
    assert msg.job_id == job_id and msg.seed == 77 and msg.params["output_kb"] == 3
    assert msg.output_prefix == f"jobs/{job_id}/"


def test_attempts_endpoint_reports_exactly_once_results(client, services):
    sid = client.post(f"{API}/sweeps", json={"kind": "monte_carlo", "num_runs": 3, "base": DIAG}).json()["sweep_id"]
    msgs = list(services.queue.queues[services.settings.jobs_queue])
    proc, _ = processor_with(services, [Outcome("crashed", error="died", exit_code=-9)])
    drain(services, proc)
    for m in msgs:  # every message redelivered once more after completion
        proc.process_simjob(m.body, redelivered=True, wait_fn=lambda s: None)
    rep = client.get(f"{API}/sweeps/{sid}/attempts").json()
    assert rep["results"] == 3 and rep["job_status"] == {"DONE": 3}
    assert rep["attempt_outcomes"] == {"retrying": 1, "succeeded": 3, "duplicate": 3}
    assert rep["redelivered_attempts"] == 3
