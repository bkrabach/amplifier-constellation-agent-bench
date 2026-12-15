"""Segment I/O and atomic JSON manifest publication."""

import json
import os
from pathlib import Path

from .record import encode, read_frame


def segment_path(directory, segment_id):
    """Keep filenames independent of record sequence numbers."""
    return Path(directory) / f"seg-{segment_id:06d}.log"


def append(path, record):
    """Append and flush one frame, returning its starting byte offset."""
    data = encode(record)
    with Path(path).open("ab") as stream:
        offset = stream.tell()
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    return offset


def scan(path, repair_tail=False):
    """Yield frame offsets and records from one segment."""
    with Path(path).open("rb") as stream:
        while True:
            offset = stream.tell()
            record = read_frame(stream)
            if record is None:
                return
            yield offset, record


def publish_manifest(directory, segments, active, next_seq):
    """Write a complete manifest, then replace its old name atomically."""
    directory = Path(directory)
    pending = directory / "manifest.pending"
    data = {"segments": list(segments), "active": active, "next_seq": next_seq}
    with pending.open("w", encoding="utf-8") as stream:
        json.dump(data, stream, sort_keys=True)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(pending, directory / "manifest.json")
