"""Latest-record lookup, shared by recovery and ordinary writes."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Entry:
    """Location and ordering metadata, not a cached copy of the stored value."""

    segment_id: int
    offset: int
    seq: int
    is_tombstone: bool


class KeyIndex:
    """Resolve duplicate keys by sequence even when physical files are reordered."""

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
        # Coalesce historical entries in replay order before building the mapping.
        staged = []
        for segment_id, offset, record in records:
            self.max_seq = max(self.max_seq, record.seq)
            current = Entry(segment_id, offset, record.seq, record.op == "DELETE")
            for position, (key, previous) in enumerate(staged):
                self.rebuild_work += 1
                if key == record.key:
                    if current.seq > previous.seq:
                        staged[position] = (record.key, current)
                    break
            else:
                staged.append((record.key, current))
        self.entries = dict(staged)

    def live_keys(self):
        return sorted(key for key, entry in self.entries.items() if not entry.is_tombstone)
