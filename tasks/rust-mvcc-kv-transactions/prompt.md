# Repair the MVCC transaction engine

This Rust 2021, standard-library-only package implements an embedded,
single-threaded multi-version key/value database. Clients model concurrency by
interleaving transactions against one `Database`. The smoke tests work, but
snapshot reads, conflict checks, partial undo, and storage maintenance interact
incorrectly. Repair the implementation, preserving the public API below.

Do not modify **Cargo.toml** or **tests/smoke.rs**. Do not add dependencies,
network access, unsafe code, subprocesses, or environment-dependent behavior.
You may edit/add `src/` modules and add your own tests. Everything must build
offline with `cargo test --offline` and with
`rustc --edition 2021 --crate-type rlib --crate-name mvcc_kv src/lib.rs`.
Compilation must be warning-free. Hidden behavioral tests are not in the workspace.

## Public API (re-exported from `mvcc_kv`)

```rust
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum MvccError {
    UnknownTransaction,
    WriteConflict,
    UnknownSavepoint,
    InvalidSavepoint,
    Io(String),
}
pub type Result<T> = std::result::Result<T, MvccError>;
// MvccError implements Display, std::error::Error, and From<std::io::Error>.

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Transaction { pub id: u64, pub start_ts: u64 }
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Version { pub commit_ts: u64, pub value: Option<String> }
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Snapshot {
    pub read_ts: u64,
    pub entries: std::collections::BTreeMap<String, String>,
}
impl Snapshot {
    pub fn get(&self, key: &str) -> Option<&str>;
    pub fn len(&self) -> usize;
    pub fn is_empty(&self) -> bool;
}
pub struct Database { /* private fields */ }
impl Database {
    pub fn memory() -> Self;
    pub fn open(path: impl AsRef<std::path::Path>) -> Result<Self>;
    pub fn current_ts(&self) -> u64;
    pub fn active_count(&self) -> usize;
    pub fn begin(&mut self) -> Result<Transaction>;
    pub fn get(&self, tx: &Transaction, key: &str) -> Result<Option<String>>;
    pub fn put(&mut self, tx: &Transaction, key: &str, value: &str) -> Result<()>;
    pub fn delete(&mut self, tx: &Transaction, key: &str) -> Result<()>;
    pub fn savepoint(&mut self, tx: &Transaction, name: &str) -> Result<()>;
    pub fn rollback_to(&mut self, tx: &Transaction, name: &str) -> Result<()>;
    pub fn commit(&mut self, tx: &Transaction) -> Result<u64>;
    pub fn abort(&mut self, tx: &Transaction) -> Result<()>;
    pub fn gc(&mut self) -> usize;
    pub fn history(&self, key: &str) -> Vec<Version>;
    pub fn scan(&self, tx: &Transaction, prefix: &str) -> Result<Vec<(String, String)>>;
    pub fn snapshot(&self, tx: &Transaction) -> Result<Snapshot>;
}
```

## Transaction and timestamp contract

- The logical clock starts at zero. Each successful `begin` and `commit`,
  including read-only commit, increments it by **exactly one**.
  `begin` returns `id == start_ts == new_clock`; `commit` returns its new
  commit timestamp. Other successful operations do not change the clock.
  Inputs are small enough that timestamp/length overflow is out of scope.
- Handles must match both fields of an active transaction. Every operation
  taking a handle returns `UnknownTransaction` for an invalid, committed,
  aborted, or mismatched handle, before doing anything else.
- `abort` discards all private writes and locks. `commit` publishes the final
  write set atomically, drops savepoints and locks, and invalidates the handle.
  Conflict errors are **not** automatic aborts: the transaction remains active,
  with all earlier valid writes intact and no new write/lock from the failure.
- Empty strings, Unicode, NUL, and newlines are valid keys and values.
  No data normalization is allowed. `delete` of an absent key is valid.

## Snapshot isolation, scans, and conflicts

- Own uncommitted writes take precedence, including own deletes. Otherwise,
  return the value of the newest committed version with
  `commit_ts <= tx.start_ts`. A visible tombstone (`value: None`) stops the
  search: never fall back to an older value. If no visible version exists,
  return `None`. Another transaction's uncommitted writes are never visible.
- A key committed after a reader began must stay invisible to that reader.
  `scan` follows exactly the same visibility rules, returns keys matching the
  literal prefix in Rust string order, once each, and omits deleted keys.
  The empty prefix matches all keys. `snapshot` materializes the same view
  into `entries`, with `read_ts == tx.start_ts`; it must not change after
  later writes, commit, abort, or GC.
- Writes are nonblocking and first-committer-wins. Both `put` and `delete`
  must return `WriteConflict` if (a) another active transaction holds the key's
  write lock, or (b) the newest committed version of the key, **including a
  tombstone**, has `commit_ts > tx.start_ts`. In particular, releasing an
  active lock after commit must NOT let a stale transaction overwrite a
  post-snapshot committed value. Repeated writes by the same owner are valid.
- `history` returns physical committed versions in increasing commit timestamp
  order, including tombstones, excluding private writes. It returns an empty
  vector for an unknown or fully reclaimed key.

## Named savepoints

- `savepoint(tx, name)` records the current undo position. An empty name is
  `InvalidSavepoint`, with no state change. Reusing a name removes that marker
  and appends a new marker at the current position; other markers remain.
- `rollback_to(tx, name)` returns `UnknownSavepoint` without mutation for a
  missing marker. Otherwise it reverses **only** operations after that marker,
  in reverse order. It restores the exact prior private state: a private
  value, a private tombstone, or no private entry. For example,
  `put(k,"before"); SAVEPOINT s; put(k,"after"); delete(k); ROLLBACK TO s`
  must leave private `k == "before"`.
- Keep locks for every key still present in the restored private write set,
  including restored tombstones. Release this transaction's locks for keys
  with no remaining private entry. Never release somebody else's locks.
- Remove markers created after the target marker; **retain the target** so it
  can be used again. The transaction stays open and committable.
  Rollback-to does not change committed data or timestamps.

## Garbage collection

- `gc()` returns the exact number of physical versions removed and is
  idempotent without intervening changes.
- With active transactions, let `W = min(active start_ts)`. For each key,
  preserve **all** versions with timestamps `> W` and the newest version
  `<= W` (the anchor), if any. Remove only older superseded versions.
  If every version is newer than `W`, keep them all.
- Exception: if the **latest** version is a tombstone whose timestamp is
  `<= W`, the whole chain is obsolete and may/must be removed. All active
  readers already see absence. A tombstone newer than `W` must remain,
  together with any anchor needed by older readers.
- With no active transactions, keep only the latest value version, or remove
  the entire chain if the latest is a tombstone.
- GC must not mutate active write sets, locks, clocks, or WAL bytes. GC is
  in-memory reclamation, not WAL compaction: reopening replays the full
  committed history in the valid WAL prefix, including versions previously
  reclaimed in memory.

## WAL durability and crash recovery

Keep the existing interoperable binary format (all integers little-endian):

```
frame = u32(payload_length) | u32(FNV1a(payload)) | payload
begin payload = b'B' | u64(id)
commit payload = b'C' | u64(id) | u64(commit_ts) | u32(write_count) | entries...
entry = string(key) | u8(value_tag) | [string(value) if value_tag == 1]
string = u32(UTF8_byte_length) | UTF8_bytes
value_tag: 0 = tombstone, 1 = value
FNV1a: start 2166136261, then for each byte: (hash XOR byte) * 16777619 modulo 2^32
```

- `open` creates the WAL if absent. A successful `begin` durably appends a
  begin record; a successful `commit` durably appends its complete final write
  set before publishing. Write/savepoint/abort operations append no records.
  Commit sets use key order and never duplicate keys.
- Replay valid frames strictly in file order, preserving their **exact**
  timestamps and version values. Begin IDs must exceed the recovered clock.
  A commit must name a previously seen, not-yet-committed begin ID, and its
  commit timestamp must exceed the recovered clock. A begin does not require
  a later commit: aborted and abandoned transactions never publish writes.
  Reopened engines have zero active handles and zero locks.
- Preserve the clock from every valid begin or commit, including begins
  for aborted/abandoned transactions. The next begin/commit increments that
  maximum by one; do not reconstruct timestamps from the number of commits.
- Stop at the **first** incomplete, oversized (>16 MiB payload), bad-checksum,
  malformed, or semantically invalid frame. Ignore everything after it;
  never scan forward seeking another frame. A frame must be fully validated
  before any of its changes become visible. Valid prefixes must survive
  torn headers, torn payloads, and corrupt commit payloads.
- Physically truncate the ignored suffix before returning from `open` so new
  commits remain recoverable on subsequent reopen. Do not discard any valid
  prefix history or reset its clock. I/O errors become `Io(String)`.
- One engine owns a WAL at a time; process locking, multi-process contention,
  injected partial write system-call failures, malicious files, and payloads
  larger than 16 MiB generated by clients are out of scope.

Repair all these invariants together. In particular, saving a reader's snapshot
is not enough if GC removes its anchor, and releasing write locks at commit is
not enough to enforce first-committer-wins.