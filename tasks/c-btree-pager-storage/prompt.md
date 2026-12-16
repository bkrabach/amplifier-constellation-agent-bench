# Repair the fixed-page B+Tree storage engine

This C11/POSIX library is used as a tiny durable index. Small examples pass,
but production workloads with page eviction, interior splits, deletion, range
scans and value replacement lose data or violate tree invariants. Repair the
implementation rather than replacing the page index with an in-memory map,
an append-only operation log, or rebuilding the whole tree on each mutation.
Keep the real bounded LRU cache, local splits, sibling redistribution/merging,
free-page recycling and on-disk page format architecture.

## Public contract (the protected `src/btree_api.h` is authoritative)

- Keys are **all signed `int64_t` values**, including both extremes. Values are
  arbitrary binary strings of **0 through 64 bytes**, not NUL-terminated text.
- Return codes: `BT_OK=0`, `BT_NOT_FOUND=1`, `BT_INVALID=-1`, `BT_IO=-2`,
  `BT_CORRUPT=-3`, `BT_NOMEM=-4`, `BT_BUSY=-5` (all cache frames pinned).
  Normal sequential public operations must never return `BT_BUSY`.
- `btree_open(path, order, pool_pages, &tree)` creates a new index at a missing
  or empty file, or reopens an existing one. `order` is an **even** maximum key
  count from 4 through 16; `pool_pages >= 2` bounds cached 4096-byte data pages,
  excluding the superblock. Reopening requires the same order (otherwise
  `BT_INVALID`), but may use a different cache size. On failure `tree` is NULL.
  NULL output/path, empty path, invalid order/cache arguments are `BT_INVALID`.
- `btree_close(tree)` flushes, closes and releases all owned memory, returning
  any flush/close error. The handle is consumed even on error.
- `btree_put(tree, key, bytes, length)` inserts or **replaces** one value.
  Replacing a key must not add an entry; shorter and empty replacements must
  discard old tails. NULL bytes are allowed only with zero length.
- `btree_get(tree, key, output, &length)` uses input `length` as output capacity.
  On success it copies exactly the stored length (including binary NULs) and
  writes that length. Missing keys return `BT_NOT_FOUND` without changing the
  length. Too-small capacity, or NULL output for a nonempty value, returns
  `BT_INVALID`, writes the required length, and copies nothing. NULL length is
  invalid; NULL output is valid for an empty value.
- `btree_delete(tree, key)` removes exactly one entry, or returns `BT_NOT_FOUND`
  without changing the tree. Rebalance underfull leaves/internal nodes via
  borrowing or merging; update all separator and sibling links. Collapse an
  empty internal root to its only child. An empty tree retains one empty leaf.
- `btree_range_scan(tree, lo, hi, visit, context, &visited)` visits **inclusive**
  `[lo, hi]` in strictly increasing signed-key order, exactly once per key.
  `BTreeCursor` provides `key`, `value[64]`, and `value_len`; it is valid only
  during the callback. A nonzero callback return stops successfully, with the
  stopping entry included in `visited`. `lo > hi` is an empty successful scan.
  `visit` and `visited` must be non-NULL; context may be NULL. Callbacks must
  not mutate/close the tree. Iterate the leaf sibling chain, not all file pages.
- `btree_flush(tree)` writes **all dirty pages**, then the CRC-protected
  superblock (root, allocation/free-list state, order and entry count), and
  synchronizes the file. All completed mutations must survive flush/close
  and reopen. A malformed/truncated/bad-CRC superblock returns `BT_CORRUPT`
  and must not be silently reinitialized. No concurrent handles, WAL,
  transaction rollback, or atomic recovery from a crash *during* mutation
  or flush is required.
- `btree_stats(tree, &stats)` reports entries; height (leaf-only = 1);
  live data pages; free data pages; file pages **including page zero**;
  currently pinned cache pages; and cumulative per-open cache hits, misses,
  evictions, dirty writes. `live_pages + free_pages + 1 == file_pages`.
  There must be zero pins between public calls. Freed pages are reused
  before file growth; stats must describe real storage/cache behavior.
- `btree_verify_invariants(tree)` returns `BT_OK` only for a valid index,
  otherwise `BT_CORRUPT` (or a resource/I/O error). Check strict ordering,
  parent separators **equal to the minimum key of their right child**,
  leaf depths, both directions of leaf links, key totals, unique page
  reachability, and the disjoint/cycle-free free list. Every non-root node
  has `order/2 .. order` keys. The root has at least one key unless it is
  an empty leaf. No allocated page may be orphaned.
- NULL tree, or a NULL required stats/output argument, returns `BT_INVALID`.
  The library must have no process-global index state, leaks, out-of-bounds
  memory accesses, signed-key overflow, or undefined behavior.

## Layout, storage and testing

`src/pager.c` manages fixed 4096-byte pages, reference-counted pins, dirty
writeback and least-recently-used unpinned-frame replacement. Page zero contains
a versioned CRC32 superblock; nodes and free pages occupy subsequent pages.
`src/node.c` handles node serialization, search, split, merge and borrow helpers.
`src/btree.c` handles descent, cascading structural changes and invariant audits.
Transient node copies are fine, but do not retain an unbounded shadow index.
Stress workloads include 500+ keys, height >= 3, a six-page cache, interleaved
replacement/deletion/scan, reopen with changed cache size, and repeated grow /
shrink cycles.

Run **`make test`** for two protected basic smoke tests. GCC compiles every
`src/*.c` with `-std=c11 -O1 -g -Wall -Wextra -Werror
-fsanitize=address,undefined`. No dependencies, network, or generated build
tools are needed. The host verifier additionally checks leaks with
`ASAN_OPTIONS=detect_leaks=1:halt_on_error=1` and halts on undefined behavior.
The smoke target disables only leak detection because solver containers drop
ptrace capabilities. Keep every compiler warning and sanitizer finding fixed.

Do not edit **`Makefile`, `test_smoke.c`, or `src/btree_api.h`**; these are
protected and any modification fails the task. Other implementation files and
your own additional tests may be changed. Hidden verifier files are not part of
the workspace.