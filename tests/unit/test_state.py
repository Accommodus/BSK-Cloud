"""Redis bookkeeping. The key property (peer question from Chetan): a job that is
delivered or executed more than once is counted exactly once toward its sweep."""

import fakeredis
import pytest

from bskcloud.state import StateStore


@pytest.fixture
def state():
    return StateStore(fakeredis.FakeRedis(decode_responses=True), ttl_s=600)


def test_duplicate_completions_are_counted_once(state):
    state.init_sweep("s", total=3, user_id="u")
    first = state.record_completion("s", "j1", "done")
    dup = state.record_completion("s", "j1", "done")
    assert first.newly_counted and not dup.newly_counted
    assert dup.finished == 1 and dup.total == 3
    assert not dup.sweep_complete


def test_sweep_completes_exactly_when_all_jobs_finish(state):
    state.init_sweep("s", total=3)
    results = [state.record_completion("s", j, o) for j, o in (("a", "done"), ("b", "failed"), ("a", "done"),
                                                                ("c", "cancelled"), ("c", "cancelled"))]
    complete_and_new = [r for r in results if r.sweep_complete and r.newly_counted]
    assert len(complete_and_new) == 1  # only one caller wins the right to trigger aggregation
    st = state.get_sweep_status("s")
    assert (st["done"], st["failed"], st["cancelled"], st["total"]) == (1, 1, 1, 3)
    assert st["finished_at"] is not None


def test_many_redeliveries_never_inflate_the_counter(state):
    state.init_sweep("s", total=100)
    for _ in range(5):  # every job redelivered 5 times
        for i in range(100):
            state.record_completion("s", f"j{i}", "done")
    st = state.get_sweep_status("s")
    assert st["done"] == 100 and st["total"] == 100


def test_missing_sweep_hash_reports_unknown_total(state):
    r = state.record_completion("gone", "j1", "done")
    assert r.total == -1 and not r.sweep_complete


def test_running_set_tracks_in_flight_jobs(state):
    state.init_sweep("s", total=2)
    state.init_jobs([("a", "s"), ("b", "s")])
    state.set_job_status("a", "RUNNING", sweep_id="s")
    assert state.get_sweep_status("s")["running"] == 1
    state.record_completion("s", "a", "done")
    assert state.get_sweep_status("s")["running"] == 0


def test_conditional_status(state):
    state.init_sweep("s", total=1)
    assert state.set_sweep_status_if("s", "RUNNING", ["QUEUED"])
    assert not state.set_sweep_status_if("s", "RUNNING", ["QUEUED"])
    state.set_sweep_status("s", "CANCELLED")
    assert not state.set_sweep_status_if("s", "AGGREGATING", ["QUEUED", "RUNNING"])
    assert state.get_sweep_status("s")["status"] == "CANCELLED"


def test_attempt_counter(state):
    assert state.get_attempts("j") == 0
    assert state.incr_attempts("j") == 1
    assert state.incr_attempts("j") == 2
    state.decr_attempts("j")
    assert state.get_attempts("j") == 1


def test_cancel_flags(state):
    state.request_cancel(["a", "b"])
    assert state.is_cancelled("a") and not state.is_cancelled("c")


def test_rate_limit(state):
    allowed = [state.hit_rate_limit("k", limit=3)[0] for _ in range(5)]
    assert allowed == [True, True, True, False, False]


def test_rebuild_sweep_from_database_snapshot(state):
    state.rebuild_sweep("s", total=4, status="RUNNING", done=["a", "b"], failed=["c"], cancelled=[])
    st = state.get_sweep_status("s")
    assert (st["done"], st["failed"], st["total"], st["status"]) == (2, 1, 4, "RUNNING")
    assert not state.record_completion("s", "a", "done").newly_counted
    assert state.record_completion("s", "d", "done").sweep_complete


def test_job_status_and_progress(state):
    state.init_jobs([("j", None)], user_id="u")
    assert state.get_job_status("j")["status"] == "QUEUED"
    state.set_job_status("j", "RUNNING", attempt=1)
    state.set_job_progress("j", 0.25)
    st = state.get_job_status("j")
    assert st["status"] == "RUNNING" and st["progress"] == pytest.approx(0.25)
    assert state.get_job_status("unknown") is None


def test_worker_registry(state):
    state.worker_heartbeat("w1", {"current_job": "j"})
    assert [w["worker_id"] for w in state.list_workers()] == ["w1"]
