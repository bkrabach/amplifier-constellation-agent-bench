"""External deterministic behavioral checks; never visible in the solver workspace."""

import io
import json
import struct
import time
import zlib

import pytest
from logstore import LogStore
from logstore.index import KeyIndex
from logstore.record import MAX_PAYLOAD, Record, encode, read_frame
from logstore.segment import scan, segment_path


def snapshot(store):
    return {key: store.get(key) for key in store.keys()}


def raw_frame(payload):
    return struct.pack(">I", len(payload)) + payload + struct.pack(">I", zlib.crc32(payload))


def test_public_crud_and_smoke_contract(tmp_path):
    store = LogStore.open(tmp_path)
    assert store.put("name", "Ada") == 1
    assert store.get("name") == "Ada"
    assert store.delete("name") == 2
    assert store.get("name") is None
    assert store.keys() == []
    assert store.get("absent", "fallback") == "fallback"
    store.put("", "")
    store.put("東京", "café☃")
    store.roll_segment()
    store.put("東京", "new")
    store.delete("absent")
    expected = {"": "", "東京": "new"}
    assert snapshot(LogStore.open(tmp_path)) == expected
    assert store.stats()["live_keys"] == 2


def test_record_format_validation_and_truncation_errors():
    record = Record("PUT", 7, "π", "")
    encoded = encode(record)
    length = struct.unpack(">I", encoded[:4])[0]
    assert json.loads(encoded[4:4 + length]) == vars(record)
    assert struct.unpack(">I", encoded[-4:])[0] == zlib.crc32(encoded[4:-4])
    assert read_frame(io.BytesIO(encoded)) == record
    assert read_frame(io.BytesIO(b"")) is None
    invalid = [
        encoded[:1], encoded[:3], encoded[:6], encoded[:-1],
        encoded[:-1] + bytes([encoded[-1] ^ 1]),
        struct.pack(">I", MAX_PAYLOAD + 1),
        raw_frame(b"\xff"), raw_frame(b"{"),
        raw_frame(b'{"op":"BOGUS","seq":1,"key":"x","value":null}'),
        raw_frame(b'{"op":"PUT","seq":true,"key":"x","value":"v"}'),
        raw_frame(b'{"op":"DELETE","seq":1,"key":"x","value":"v"}'),
        raw_frame(b'{"op":"PUT","seq":1,"key":1,"value":"v"}'),
        raw_frame(b'{"op":"PUT","seq":1,"key":"x"}'),
        raw_frame(b"[]"),
    ]
    for data in invalid:
        with pytest.raises(ValueError):
            read_frame(io.BytesIO(data))


def test_partial_tail_recovery_preserves_exact_frame_boundary(tmp_path):
    pending = encode(Record("PUT", 9, "lost", "partial"))
    for number, suffix in enumerate((pending[:2], pending[:10], pending[:-2])):
        directory = tmp_path / str(number)
        store = LogStore.open(directory)
        store.put("a", "one")
        store.put("b", "two")
        path = segment_path(directory, store.active)
        before = path.read_bytes()
        path.write_bytes(before + suffix)
        recovered = LogStore.open(directory)
        assert path.read_bytes() == before
        assert snapshot(recovered) == {"a": "one", "b": "two"}
        assert recovered.put("c", "three") == 3
        assert snapshot(LogStore.open(directory)) == {"a": "one", "b": "two", "c": "three"}


def test_crc_tail_and_empty_valid_prefix_recovery(tmp_path):
    store = LogStore.open(tmp_path / "db")
    store.put("safe", "kept")
    path = segment_path(store.directory, store.active)
    before = path.read_bytes()
    frame = bytearray(encode(Record("PUT", 2, "bad", "discard")))
    frame[-1] ^= 0x55
    path.write_bytes(before + frame + encode(Record("PUT", 3, "after", "discard")))
    recovered = LogStore.open(store.directory)
    assert snapshot(recovered) == {"safe": "kept"}
    assert path.read_bytes() == before
    empty = LogStore.open(tmp_path / "empty")
    empty_path = segment_path(empty.directory, empty.active)
    empty_path.write_bytes(frame)
    assert LogStore.open(empty.directory).keys() == []
    assert empty_path.read_bytes() == b""


def test_explicit_recover_is_idempotent_and_does_not_replay_orphans(tmp_path):
    store = LogStore.open(tmp_path)
    store.put("safe", "value")
    path = segment_path(tmp_path, store.active)
    valid = path.read_bytes()
    path.write_bytes(valid + b"\x00")
    segment_path(tmp_path, 999).write_bytes(encode(Record("PUT", 999, "orphan", "no")))
    store.recover()
    store.recover()
    assert path.read_bytes() == valid
    assert store.keys() == ["safe"]
    assert store.put("new", "value") == 2
    assert store.roll_segment() > 999
    assert LogStore.open(tmp_path).keys() == ["new", "safe"]


def test_sealed_corruption_is_fatal_and_never_truncated(tmp_path):
    store = LogStore.open(tmp_path)
    store.put("sealed", "data")
    old_path = segment_path(tmp_path, store.active)
    store.roll_segment()
    corrupted = old_path.read_bytes()[:-1] + b"\x00\x01"
    old_path.write_bytes(corrupted)
    with pytest.raises(ValueError):
        LogStore.open(tmp_path)
    assert old_path.read_bytes() == corrupted


def test_newer_range_retains_tombstone_over_older_uncompacted_put(tmp_path):
    store = LogStore.open(tmp_path)
    first = store.active
    store.put("deleted", "old")
    second = store.roll_segment()
    store.delete("deleted")
    store.put("b", "b")
    third = store.roll_segment()
    store.put("c", "c")
    output = store.compact([second, third])
    records = [record for _, record in scan(segment_path(tmp_path, output))]
    assert any(record.key == "deleted" and record.op == "DELETE" for record in records)
    assert segment_path(tmp_path, first).exists()
    assert not segment_path(tmp_path, second).exists()
    assert not segment_path(tmp_path, third).exists()
    assert snapshot(store) == {"b": "b", "c": "c"}
    assert snapshot(LogStore.open(tmp_path)) == {"b": "b", "c": "c"}
    # A subsequent range compaction must respect logical range age, not output IDs.
    store = LogStore.open(tmp_path)
    store.compact()
    assert snapshot(LogStore.open(tmp_path)) == {"b": "b", "c": "c"}


def test_oldest_prefix_may_drop_tombstones_without_losing_active_data(tmp_path):
    store = LogStore.open(tmp_path)
    first = store.active
    store.put("deleted", "old")
    store.put("survivor", "v")
    second = store.roll_segment()
    store.delete("deleted")
    active = store.roll_segment()
    store.put("active", "untouched")
    active_bytes = segment_path(tmp_path, active).read_bytes()
    output = store.compact([first, second])
    assert all(record.op != "DELETE" for _, record in scan(segment_path(tmp_path, output)))
    assert segment_path(tmp_path, active).read_bytes() == active_bytes
    assert snapshot(LogStore.open(tmp_path)) == {"active": "untouched", "survivor": "v"}


def test_sequence_order_beats_output_id_and_high_water_survives_drop(tmp_path):
    store = LogStore.open(tmp_path)
    first = store.active
    store.put("key", "old")
    second = store.roll_segment()
    store.put("key", "new")
    store.delete("missing")
    newest_sequence = store.delete("other")
    output = store.compact([first])
    assert output > second
    assert LogStore.open(tmp_path).get("key") == "new"
    store.compact()
    reopened = LogStore.open(tmp_path)
    assert reopened.get("key") == "new"
    assert reopened.put("after", "v") > newest_sequence
    assert snapshot(LogStore.open(tmp_path)) == {"after": "v", "key": "new"}


def test_manifest_swap_failure_keeps_previously_committed_files(tmp_path, monkeypatch):
    import os

    store = LogStore.open(tmp_path)
    first = store.active
    store.put("a", "old")
    second = store.roll_segment()
    store.put("b", "new")
    committed_manifest = (tmp_path / "manifest.json").read_bytes()
    committed_files = {sid: segment_path(tmp_path, sid).read_bytes() for sid in (first, second)}
    original_replace = os.replace

    def reject_manifest(source, destination):
        if str(destination).endswith("manifest.json"):
            raise OSError("injected publication failure")
        return original_replace(source, destination)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", reject_manifest)
        with pytest.raises(OSError, match="injected"):
            store.compact([first])
    assert (tmp_path / "manifest.json").read_bytes() == committed_manifest
    for sid, data in committed_files.items():
        assert segment_path(tmp_path, sid).read_bytes() == data
    reopened = LogStore.open(tmp_path)
    assert snapshot(reopened) == {"a": "old", "b": "new"}
    reopened.compact()
    assert snapshot(LogStore.open(tmp_path)) == {"a": "old", "b": "new"}


def test_full_compaction_repeated_ranges_and_invalid_selections(tmp_path):
    store = LogStore.open(tmp_path)
    for i in range(4):
        store.put("shared", str(i))
        store.put(str(i), str(i))
        store.roll_segment()
    original_manifest = (tmp_path / "manifest.json").read_bytes()
    original_files = sorted(path.name for path in tmp_path.glob("seg-*.log"))
    ids = store.stats()["segments"]
    for invalid in ([], [999], [ids[0], ids[2]], [ids[1], ids[0]], [ids[0], ids[0]]):
        with pytest.raises(ValueError):
            store.compact(invalid)
        assert (tmp_path / "manifest.json").read_bytes() == original_manifest
        assert sorted(path.name for path in tmp_path.glob("seg-*.log")) == original_files
    expected = {"shared": "3", **{str(i): str(i) for i in range(4)}}
    store.compact([ids[0], ids[1]])
    store.compact([store.segments[0]])
    assert snapshot(LogStore.open(tmp_path)) == expected
    store.compact()
    store.compact()
    assert snapshot(LogStore.open(tmp_path)) == expected
    assert len(store.stats()["segments"]) == 2


def test_rebuild_4000_records_linear_work_correctness_and_latency(tmp_path):
    class CountedKey(str):
        comparisons = 0
        __hash__ = str.__hash__

        def __eq__(self, other):
            type(self).comparisons += 1
            return str.__eq__(self, other)

    count = 4000
    records = [
        (1, i, Record("PUT", i + 1, CountedKey(f"key-{i:05d}"), f"value-{i}"))
        for i in range(count)
    ]
    index = KeyIndex()
    started = time.perf_counter()
    index.rebuild(iter(records))
    rebuild_seconds = time.perf_counter() - started
    assert len(index.entries) == count
    assert all(index.entries[record.key].seq == record.seq for _, _, record in records)
    assert CountedKey.comparisons <= 8 * count, "quadratic equality work during rebuild"
    assert index.rebuild_work <= 8 * count, "quadratic rebuild_work"
    assert rebuild_seconds < 1.5
    store = LogStore.open(tmp_path)
    path = segment_path(tmp_path, store.active)
    path.write_bytes(b"".join(encode(record) for _, _, record in records))
    started = time.perf_counter()
    reopened = LogStore.open(tmp_path)
    elapsed = time.perf_counter() - started
    assert elapsed < 1.5, f"4000-frame disk rebuild took {elapsed:.3f}s"
    assert reopened.stats()["rebuild_work"] <= 8 * count
    assert snapshot(reopened) == {f"key-{i:05d}": f"value-{i}" for i in range(count)}
    assert reopened.put("key-00000", "updated") == count + 1
    reopened.delete("key-00001")
    reopened.compact()
    final = LogStore.open(tmp_path)
    assert len(final.keys()) == count - 1
    assert final.get("key-00000") == "updated"
    assert final.get("key-00001") is None
