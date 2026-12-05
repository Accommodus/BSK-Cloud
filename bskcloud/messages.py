"""Protobuf encoding/decoding for queue messages."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Optional

from google.protobuf import json_format
from google.protobuf.struct_pb2 import Struct

from . import proto as simjob_pb2

SCHEMA_VERSION = 1
SIMJOB_TYPE = "bskcloud.v1.SimJob"
AGGREGATE_TYPE = "bskcloud.v1.AggregateJob"
CONTENT_TYPE = "application/x-protobuf"


class MessageDecodeError(ValueError):
    pass


@dataclass
class SimJobMsg:
    job_id: str
    template: str
    params: dict[str, Any]
    seed: int = 0
    sweep_id: Optional[str] = None
    run_index: int = 0
    output_prefix: str = ""
    submitted_at_ms: int = field(default_factory=lambda: int(time.time() * 1000))
    user_id: str = ""
    trace_id: str = ""
    schema_version: int = SCHEMA_VERSION


def _normalize_numbers(value: Any) -> Any:
    """google.protobuf.Struct stores every number as a double; turn 3.0 back into 3."""
    if isinstance(value, dict):
        return {k: _normalize_numbers(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize_numbers(v) for v in value]
    if isinstance(value, float) and value.is_integer() and abs(value) < 2**53:
        return int(value)
    return value


def encode_simjob(msg: SimJobMsg) -> bytes:
    params = Struct()
    params.update(msg.params)
    pb = simjob_pb2.SimJob(
        job_id=msg.job_id,
        sweep_id=msg.sweep_id or "",
        run_index=msg.run_index,
        template=msg.template,
        params=params,
        seed=int(msg.seed),
        output_prefix=msg.output_prefix,
        submitted_at_ms=int(msg.submitted_at_ms),
        user_id=msg.user_id,
        schema_version=msg.schema_version,
        trace_id=msg.trace_id,
    )
    return pb.SerializeToString()


def decode_simjob(data: bytes) -> SimJobMsg:
    pb = simjob_pb2.SimJob()
    try:
        pb.ParseFromString(data)
    except Exception as exc:  # google.protobuf.message.DecodeError
        raise MessageDecodeError(f"cannot decode SimJob: {exc}") from exc
    if not pb.job_id or not pb.template:
        raise MessageDecodeError("SimJob is missing job_id or template")
    params = _normalize_numbers(json_format.MessageToDict(pb.params))
    return SimJobMsg(
        job_id=pb.job_id,
        template=pb.template,
        params=params,
        seed=pb.seed,
        sweep_id=pb.sweep_id or None,
        run_index=pb.run_index,
        output_prefix=pb.output_prefix,
        submitted_at_ms=pb.submitted_at_ms,
        user_id=pb.user_id,
        trace_id=pb.trace_id,
        schema_version=pb.schema_version,
    )


def encode_aggregate(sweep_id: str, requested_by: str) -> bytes:
    return simjob_pb2.AggregateJob(
        sweep_id=sweep_id, requested_at_ms=int(time.time() * 1000), requested_by=requested_by
    ).SerializeToString()


def decode_aggregate(data: bytes) -> simjob_pb2.AggregateJob:
    pb = simjob_pb2.AggregateJob()
    try:
        pb.ParseFromString(data)
    except Exception as exc:
        raise MessageDecodeError(f"cannot decode AggregateJob: {exc}") from exc
    if not pb.sweep_id:
        raise MessageDecodeError("AggregateJob is missing sweep_id")
    return pb
