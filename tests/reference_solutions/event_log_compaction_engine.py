"""Known-correct repair overlay; the protected smoke test is deliberately absent."""

REFERENCE_FILES: dict[str, str] = {
    "logstore/record.py": '''"""Length-delimited JSON records with a CRC32 trailer."""

import json
import struct
import zlib
from dataclasses import dataclass

MAX_PAYLOAD = 1024 * 1024


@dataclass(frozen=True)
class Record:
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
    validate(record)
    payload = json.dumps(vars(record), ensure_ascii=False, separators=(",", ":")).encode()
    if len(payload) > MAX_PAYLOAD:
        raise ValueError("record too large")
    return struct.pack(">I", len(payload)) + payload + struct.pack(">I", zlib.crc32(payload))


def read_frame(stream):
    """Normalize malformed frames to ValueError for the recovery boundary."""
    header = stream.read(4)
    if not header:
        return None
    try:
        length = struct.unpack(">I", header)[0]
        if length > MAX_PAYLOAD:
            raise ValueError("record too large")
        payload = stream.read(length)
        if len(payload) != length:
            raise ValueError("partial payload")
        checksum = struct.unpack(">I", stream.read(4))[0]
        if zlib.crc32(payload) != checksum:
            raise ValueError("CRC mismatch")
        record = Record(**json.loads(payload))
        validate(record)
    except (ValueError, TypeError, UnicodeError, struct.error) as exc:
        raise ValueError("invalid frame") from exc
    return record
''',
    "logstore/segment.py": '''"""Segment I/O and atomic JSON manifest publication."""

import json
import os
from pathlib import Path

from .record import encode, read_frame


def segment_path(directory, segment_id):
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
    """Truncate only an explicitly repairable suffix, at the last valid end."""
    with Path(path).open("r+b" if repair_tail else "rb") as stream:
        while True:
            offset = stream.tell()
            try:
                record = read_frame(stream)
            except ValueError:
                if not repair_tail:
                    raise
                stream.truncate(offset)
                stream.flush()
                os.fsync(stream.fileno())
                return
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
''',
    "logstore/index.py": '''"""Latest-record lookup, shared by recovery and ordinary writes."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Entry:
    segment_id: int
    offset: int
    seq: int
    is_tombstone: bool


class KeyIndex:
    def __init__(self):
        self.entries = {}
        self.rebuild_work = 0
        self.max_seq = 0

    def apply(self, segment_id, offset, record):
        self.max_seq = max(self.max_seq, record.seq)
        previous = self.entries.get(record.key)
        if previous is None or record.seq > previous.seq:
            self.entries[record.key] = Entry(
                segment_id, offset, record.seq, record.op == "DELETE"
            )

    def rebuild(self, records):
        self.entries.clear()
        self.max_seq = 0
        self.rebuild_work = 0
        for segment_id, offset, record in records:
            self.rebuild_work += 1
            self.apply(segment_id, offset, record)

    def live_keys(self):
        return sorted(key for key, entry in self.entries.items() if not entry.is_tombstone)
''',
    "logstore/compactor.py": '''"""Prepare a compacted segment; the engine owns manifest publication."""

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
            if record.op == "DELETE" and not retain_tombstones:
                continue
            stream.write(encode(record))
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(pending, output)
    return output_id
''',
    "logstore/engine.py": '''"""Single-writer segmented KV engine with an authoritative manifest."""

import json
from pathlib import Path

from .compactor import build_compacted
from .index import KeyIndex
from .record import Record, read_frame
from .segment import append, publish_manifest, scan, segment_path


class LogStore:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.index = KeyIndex()
        self.segments = []
        self.active = 0
        self.next_seq = 1

    @classmethod
    def open(cls, directory):
        store = cls(directory)
        store.directory.mkdir(parents=True, exist_ok=True)
        manifest = store.directory / "manifest.json"
        if not manifest.exists():
            segment_path(store.directory, 1).touch()
            publish_manifest(store.directory, [1], 1, 1)
        store.recover()
        return store

    def _records(self):
        for segment_id in self.segments:
            path = segment_path(self.directory, segment_id)
            for offset, record in scan(path, repair_tail=(segment_id == self.active)):
                yield segment_id, offset, record

    def recover(self):
        """Reload committed segment membership and reconstruct the index."""
        manifest = json.loads((self.directory / "manifest.json").read_text())
        self.segments = manifest["segments"]
        self.active = manifest["active"]
        self.index.rebuild(self._records())
        self.next_seq = max(manifest["next_seq"], self.index.max_seq + 1)
        return self

    def _append(self, op, key, value=None):
        record = Record(op, self.next_seq, key, value)
        offset = append(segment_path(self.directory, self.active), record)
        self.index.apply(self.active, offset, record)
        self.next_seq += 1
        return record.seq

    def put(self, key, value):
        return self._append("PUT", key, value)

    def delete(self, key):
        return self._append("DELETE", key)

    def get(self, key, default=None):
        entry = self.index.entries.get(key)
        if entry is None or entry.is_tombstone:
            return default
        with segment_path(self.directory, entry.segment_id).open("rb") as stream:
            stream.seek(entry.offset)
            return read_frame(stream).value

    def keys(self):
        return self.index.live_keys()

    def _new_id(self):
        # Include orphan files so failed preparations never collide with new IDs.
        ids = [int(path.stem.split("-")[1]) for path in self.directory.glob("seg-*.log")]
        return max(ids, default=0) + 1

    def roll_segment(self):
        new_id = self._new_id()
        segment_path(self.directory, new_id).touch()
        # Manifest order is logical age; compacted outputs may have larger IDs.
        segments = [*self.segments, new_id]
        publish_manifest(self.directory, segments, new_id, self.next_seq)
        self.segments = segments
        self.active = new_id
        return new_id

    def compact(self, segment_ids=None):
        """Replace a contiguous selected range with one compacted segment."""
        selected = list(self.segments if segment_ids is None else segment_ids)
        positions = [self.segments.index(sid) for sid in selected if sid in self.segments]
        if (
            not selected
            or len(positions) != len(selected)
            or positions != list(range(positions[0], positions[0] + len(positions)))
        ):
            raise ValueError("select a nonempty contiguous range in manifest order")
        retain = positions[0] > 0
        if self.active in selected:
            self.roll_segment()
        output_id = self._new_id()
        build_compacted(self.directory, selected, output_id, retain)
        start = positions[0]
        end = start + len(selected)
        remaining = self.segments[:start] + [output_id] + self.segments[end:]
        # Publish first: an interruption leaves either old or new complete membership.
        publish_manifest(self.directory, remaining, self.active, self.next_seq)
        for segment_id in selected:
            segment_path(self.directory, segment_id).unlink()
        self.recover()
        return output_id

    def stats(self):
        return {
            "segments": list(self.segments),
            "active_segment": self.active,
            "live_keys": len(self.keys()),
            "next_seq": self.next_seq,
            "rebuild_work": self.index.rebuild_work,
        }
''',
}
