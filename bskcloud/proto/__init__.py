"""Protobuf message classes for the queue messages.

The schema lives in ``proto/bskcloud/v1/simjob.proto``; ``make proto`` compiles
it to the binary descriptor ``simjob.desc`` shipped with this package. Message
classes are built from that descriptor at import time instead of importing
protoc-generated ``*_pb2.py`` code, which hard-fails when the protobuf runtime
is even one patch release older than the protoc that generated it (and the
API and worker images pin different protobuf versions through their
dependencies).
"""

from __future__ import annotations

from importlib import resources

from google.protobuf import descriptor_pb2, descriptor_pool, message_factory
from google.protobuf import struct_pb2  # noqa: F401  (registers the google/protobuf/struct.proto dependency)


def _load():
    fds = descriptor_pb2.FileDescriptorSet()
    fds.ParseFromString(resources.files(__package__).joinpath("simjob.desc").read_bytes())
    pool = descriptor_pool.Default()
    for fdp in fds.file:
        try:
            pool.FindFileByName(fdp.name)
        except KeyError:
            pool.Add(fdp)
    return {
        name: message_factory.GetMessageClass(pool.FindMessageTypeByName(f"bskcloud.v1.{name}"))
        for name in ("SimJob", "AggregateJob")
    }


_classes = _load()
SimJob = _classes["SimJob"]
AggregateJob = _classes["AggregateJob"]

__all__ = ["SimJob", "AggregateJob"]
