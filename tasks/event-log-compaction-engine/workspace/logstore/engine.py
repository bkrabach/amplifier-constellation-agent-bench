"""Single-writer segmented KV engine with an authoritative manifest."""

import json
from pathlib import Path

from .compactor import build_compacted
from .index import KeyIndex
from .record import Record, read_frame
from .segment import append, publish_manifest, scan, segment_path


class LogStore:
    """Append operations are durable before their in-memory index is updated.

    Only the manifest determines which physical segment files belong to a store.
    """

    def __init__(self, directory):
        self.directory = Path(directory)
        self.index = KeyIndex()
        self.segments = []
        self.active = 0
        self.next_seq = 1

    @classmethod
    def open(cls, directory):
        """Create an empty store or reconstruct the previously committed one."""
        store = cls(directory)
        store.directory.mkdir(parents=True, exist_ok=True)
        manifest = store.directory / "manifest.json"
        if not manifest.exists():
            segment_path(store.directory, 1).touch()
            publish_manifest(store.directory, [1], 1, 1)
        store.recover()
        return store

    def _records(self):
        """Replay physical locations without assuming ID order implies seq order."""
        for segment_id in self.segments:
            path = segment_path(self.directory, segment_id)
            for offset, record in scan(path):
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
        """Append a replacement value, returning its sequence number."""
        return self._append("PUT", key, value)

    def delete(self, key):
        """Append a tombstone, even for a key that is not currently present."""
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
        # Retire replaced inputs before recording the new membership.
        for segment_id in selected:
            segment_path(self.directory, segment_id).unlink()
        publish_manifest(self.directory, remaining, self.active, self.next_seq)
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
