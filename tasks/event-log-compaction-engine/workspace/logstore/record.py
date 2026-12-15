"""Length-delimited JSON records with a CRC32 trailer."""

import json
import struct
import zlib
from dataclasses import dataclass

MAX_PAYLOAD = 1024 * 1024


@dataclass(frozen=True)
class Record:
    """A logical mutation; DELETE carries no user value.

    Sequence numbers survive segment rewrites and define replay precedence.
    """

    op: str
    seq: int
    key: str
    value: str | None = None


def validate(record):
    """Reject values that cannot be represented by the public log format."""
    if record.op not in ("PUT", "DELETE"):
        raise ValueError("unknown operation")
    if type(record.seq) is not int or record.seq < 1:
        raise ValueError("sequence must be a positive integer")
    if not isinstance(record.key, str):
        raise ValueError("key must be a string")
    if record.op == "PUT" and not isinstance(record.value, str):
        raise ValueError("PUT requires a string value")
    if record.op == "DELETE" and record.value is not None:
        raise ValueError("DELETE requires a null value")


def encode(record):
    """Serialize one validated mutation into the stable external frame format."""
    validate(record)
    payload = json.dumps(vars(record), ensure_ascii=False, separators=(",", ":")).encode()
    if len(payload) > MAX_PAYLOAD:
        raise ValueError("record too large")
    return struct.pack(">I", len(payload)) + payload + struct.pack(">I", zlib.crc32(payload))


def read_frame(stream):
    """Decode a frame, returning None only at an exact frame boundary."""
    header = stream.read(4)
    if not header:
        return None
    length = struct.unpack(">I", header)[0]
    if length > MAX_PAYLOAD:
        raise ValueError("record too large")
    payload = stream.read(length)
    checksum = struct.unpack(">I", stream.read(4))[0]
    if zlib.crc32(payload) != checksum:
        raise ValueError("CRC mismatch")
    record = Record(**json.loads(payload))
    validate(record)
    return record
