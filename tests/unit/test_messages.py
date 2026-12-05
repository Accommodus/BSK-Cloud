"""Protobuf SimJob encoding."""

import pytest

from bskcloud.messages import (
    MessageDecodeError, SimJobMsg, decode_aggregate, decode_simjob, encode_aggregate, encode_simjob,
)


def test_simjob_round_trip_preserves_types():
    params = {"template": "attitude_rw", "reaction_wheels": {"initial_speeds_rpm": [100, 200.5, -3]},
              "simulation": {"vizard": False, "duration_s": 600}, "name": "x", "control": {"Ki": None}}
    msg = SimJobMsg(job_id="j1", template="attitude_rw", params=params, seed=123, sweep_id="s1", run_index=7,
                    output_prefix="jobs/j1/", user_id="u", trace_id="t")
    out = decode_simjob(encode_simjob(msg))
    assert out.params == params
    assert isinstance(out.params["simulation"]["duration_s"], int)
    assert (out.job_id, out.sweep_id, out.run_index, out.seed, out.output_prefix) == ("j1", "s1", 7, 123, "jobs/j1/")
    assert out.schema_version == 1


def test_single_job_has_no_sweep():
    out = decode_simjob(encode_simjob(SimJobMsg(job_id="j", template="orbit", params={})))
    assert out.sweep_id is None


def test_garbage_is_rejected():
    with pytest.raises(MessageDecodeError):
        decode_simjob(b"\xff\xff\xff not protobuf")
    with pytest.raises(MessageDecodeError, match="missing"):
        decode_simjob(b"")


def test_aggregate_round_trip():
    pb = decode_aggregate(encode_aggregate("sweep-1", "worker-a"))
    assert pb.sweep_id == "sweep-1" and pb.requested_by == "worker-a" and pb.requested_at_ms > 0
    with pytest.raises(MessageDecodeError):
        decode_aggregate(b"")
