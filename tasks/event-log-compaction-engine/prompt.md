# Repair the segmented log store

The `logstore` package is a Python 3.12, standard-library-only append-only KV
store. Fix its crash recovery, range compaction, and index rebuild. Preserve the
public API, file format, and `test_smoke.py` (which is protected). No dependencies
or sleeps are needed. The workload is offline and single-writer; concurrency
between processes and arbitrary filesystem/hardware failures are out of scope.

## Public contract

`LogStore.open(path)` creates or reopens a directory. `put(key, value)` and
`delete(key)` append a record and return its increasing integer sequence number.
Keys and values are strings, including empty strings and Unicode. `get(key,
default=None)` returns the current string or the default; `keys()` returns
sorted nondeleted keys. Deleting a missing key is permitted. `roll_segment()`
seals the active segment and creates another one. `recover()` rebuilds in-memory
state from committed files. `compact(segment_ids=None)` compacts a contiguous,
nonempty range of committed segment IDs (default: all current segments).
Selecting the active segment first rolls it, leaving a new empty active segment
outside the range. Invalid selections raise `ValueError` without changing data.
`stats()` returns `segments`, `active_segment`, `live_keys`, `next_seq`, and
`rebuild_work` (key comparisons/lookups performed by the most recent rebuild).
Keep `Record`, `encode`, `read_frame`, `segment_path`, `scan`, `Entry`, and
`KeyIndex` available in their existing modules.

## On-disk and recovery semantics

Files are `seg-000001.log`, etc. Every frame is:

1. Four-byte **unsigned big-endian** JSON payload length.
2. UTF-8 JSON object with `op` (`"PUT"` or `"DELETE"`), positive integer `seq`,
   string `key`, and `value` (string for PUT, null for DELETE).
3. Four-byte **unsigned big-endian CRC32 of the payload bytes**.

The maximum payload length is 1 MiB. `read_frame(stream)` returns `None` only
for clean EOF; malformed, oversized, partial, invalid-JSON/schema, or bad-CRC
frames must raise `ValueError`, never leak `struct.error`/Unicode exceptions.
`scan(path, repair_tail=False)` yields `(frame_start_offset, Record)` pairs.
In repair mode, the **first invalid frame and every subsequent byte** are a
discardable tail: preserve every preceding complete valid frame and truncate
exactly to the end offset of the last valid frame (zero if none). This applies
only to the active segment during `open()`/`recover()`. Corruption in a sealed
segment must raise `ValueError` and leave its bytes untouched. After recovery,
appending and repeated recovery/reopen must work without losing valid records.

`manifest.json` is authoritative: its `segments` list, `active` ID, and
`next_seq` high-water mark define committed state. Orphan files not named by it
must not be replayed. Sequence order, **not numeric segment ID**, determines the
winning record: a compacted output has a newer segment ID but can contain older
records. Never renumber record sequences, and never reuse a sequence after
compaction removes the highest-sequence tombstone.

## Compaction invariants

For every key, emit only its highest-sequence record within the selected range.
An output file must be fully written/fsynced and atomically renamed before an
atomic manifest replacement publishes it. Only **after** that manifest commit
may the replaced files be unlinked. A failed manifest replacement must leave
the previously committed data reopenable. An uncommitted output is only an
orphan, not live data. Directory fsync/power-loss durability of rename itself is
outside this exercise; ordering and atomic `os.replace` publication are required.

Drop tombstones **only if no older uncompacted segment remains** (the selection
is a prefix starting at the oldest committed segment). Otherwise retain
tombstones in the compacted output, even if their deleted PUT is outside the
range. For example, PUT in segment 1, DELETE in 2, active data in 3: compacting
2..3 must not resurrect the key from 1 after reopen. Compacting 1..2 may drop
that tombstone, but must preserve all data in unselected segment 3. Higher-seq
updates in unselected segments must always win over the compacted output.

## Complexity

`KeyIndex.rebuild(iterable_of_(segment_id, offset, Record))` must be expected
O(N) dictionary-based work, not a growing list search per record. Rebuilding
4,000 records must preserve all values and complete below a generous 1.5 seconds
on ordinary CI hardware (normally well below 0.25s). Algorithmic checks also
count key equality operations and `rebuild_work`: at most 8N operations, making
this requirement deterministic rather than just a timing contest. Compaction
must likewise select per-key winners in expected O(N) work.

Run `pytest -q` for the visible smoke test. Additional external tests exercise
torn tails, CRC errors, range boundaries, restart ordering, failed publication,
and the 4,000-record rebuild.