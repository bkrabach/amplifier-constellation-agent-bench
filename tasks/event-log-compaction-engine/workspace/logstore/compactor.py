"""Prepare a compacted segment; the engine owns manifest publication."""

import os

from .record import encode
from .segment import scan, segment_path


def build_compacted(directory, selected, output_id, retain_tombstones):
    """Write latest selected records without modifying any input segment."""
    latest = {}
    for segment_id in selected:
        for _, record in scan(segment_path(directory, segment_id)):
            previous = latest.get(record.key)
            if previous is None or record.seq > previous.seq:
                latest[record.key] = record
    output = segment_path(directory, output_id)
    pending = output.with_suffix(".pending")
    with pending.open("wb") as stream:
        for record in latest.values():
            if record.op == "DELETE":
                continue
            stream.write(encode(record))
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(pending, output)
    return output_id
