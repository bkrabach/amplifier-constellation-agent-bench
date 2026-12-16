//! Coordination layer for transaction state, committed chains, and WAL I/O.
//!
//! No operation takes a lock on the database object itself: Rust's mutable
//! borrow controls engine access. The lock table instead represents logical
//! ownership across transaction calls, including calls separated by other
//! clients' reads, writes, and commits.
//!
//! Read-only transactions still occupy a snapshot slot. They therefore
//! participate in the GC watermark until explicitly committed or aborted.
//! Dropping a copied handle cannot implicitly abort a transaction.
//!
//! The WAL is optional so memory-only users exercise exactly the same
//! transaction machinery without filesystem setup.
use crate::lock_table::LockTable;
use crate::tx::TxState;
use crate::version::{publish, visible, Versions};
use crate::wal::Wal;
use crate::{gc, MvccError, Result, Snapshot, Transaction, Version};
use std::collections::BTreeMap;
use std::path::Path;

/// An engine owns one WAL and may host many interleaved active transactions.
/// Sharing a WAL path between simultaneously open engines is unsupported.
pub struct Database {
    versions: Versions,
    transactions: BTreeMap<u64, TxState>,
    locks: LockTable,
    clock: u64,
    wal: Option<Wal>,
}

impl Database {
    /// Construct an empty, nondurable engine.
    ///
    /// The first begin reserves timestamp one. There are initially no
    /// committed chains, locks, transaction identities, or savepoints.
    pub fn memory() -> Self {
        Self {
            versions: Versions::new(),
            transactions: BTreeMap::new(),
            locks: LockTable::default(),
            clock: 0,
            wal: None,
        }
    }

    /// Open or create a WAL-backed engine.
    ///
    /// All transaction state is reconstructed from the valid log prefix.
    /// Private write sets are intentionally not resurrected after a crash.
    /// The caller must ensure exclusive ownership of this path.
    ///
    /// Returns an I/O error if the file cannot be opened or made durable.
    pub fn open(path: impl AsRef<Path>) -> Result<Self> {
        let (wal, recovered) = Wal::open(path.as_ref())?;
        Ok(Self {
            versions: recovered.versions,
            clock: recovered.clock,
            wal: Some(wal),
            ..Self::memory()
        })
    }

    /// Return the last timestamp allocated by a begin or commit.
    ///
    /// This includes identities reserved by transactions that later abort.
    /// Reads and maintenance operations do not allocate timestamps.
    pub fn current_ts(&self) -> u64 {
        self.clock
    }

    /// Count live transaction identities, including read-only clients.
    pub fn active_count(&self) -> usize {
        self.transactions.len()
    }

    /// Reserve a new snapshot and identity.
    ///
    /// A WAL-backed begin must reserve its timestamp durably before the
    /// handle escapes. Otherwise a crash could cause identity reuse.
    /// There is no implicit transaction scope tied to a Rust stack frame.
    pub fn begin(&mut self) -> Result<Transaction> {
        let timestamp = self.clock + 1;
        if let Some(wal) = &self.wal {
            wal.begin(timestamp)?;
        }
        self.clock = timestamp;
        let handle = Transaction {
            id: timestamp,
            start_ts: timestamp,
        };
        self.transactions.insert(handle.id, TxState::new(handle));
        Ok(handle)
    }

    /// Resolve both parts of a handle before touching mutable state.
    ///
    /// Checking the ID alone would allow a forged snapshot timestamp to
    /// alter the isolation policy of an existing transaction.
    fn state(&self, tx: &Transaction) -> Result<&TxState> {
        self.transactions
            .get(&tx.id)
            .filter(|state| state.handle == *tx)
            .ok_or(MvccError::UnknownTransaction)
    }

    /// Read one key in the transaction's private view.
    ///
    /// Looking up the private map returns a nested option. The outer option
    /// indicates that the key was written by this transaction; the inner
    /// option distinguishes a value from a private deletion.
    ///
    /// A private tombstone must not fall through to the committed chain.
    /// Reads never acquire write intents.
    pub fn get(&self, tx: &Transaction, key: &str) -> Result<Option<String>> {
        let state = self.state(tx)?;
        if let Some(value) = state.writes.get(key) {
            return Ok(value.clone());
        }
        Ok(self
            .versions
            .get(key)
            .and_then(|chain| visible(chain, tx.start_ts)))
    }

    /// Centralize the mutation path for put and delete.
    ///
    /// Lock acquisition must happen before adding an undo record, so a
    /// rejected write has no private-state side effects.
    fn write(&mut self, tx: &Transaction, key: &str, value: Option<String>) -> Result<()> {
        self.state(tx)?;
        // Exclusive intents prevent concurrent writers from sharing a key.
        self.locks.acquire(key, tx.id)?;
        self.transactions.get_mut(&tx.id).unwrap().write(key, value);
        Ok(())
    }

    /// Stage a value, replacing this transaction's previous private value.
    ///
    /// An empty value is distinct from a deletion.
    /// Successful writes keep their intent until commit, abort, or undo.
    pub fn put(&mut self, tx: &Transaction, key: &str, value: &str) -> Result<()> {
        self.write(tx, key, Some(value.to_owned()))
    }

    /// Stage a deletion, even when the key is currently absent.
    ///
    /// Deletions participate in the same locking and versioning protocol
    /// as ordinary values. A commit publishes a tombstone version.
    pub fn delete(&mut self, tx: &Transaction, key: &str) -> Result<()> {
        self.write(tx, key, None)
    }

    /// Record a named position in the private undo stream.
    ///
    /// Markers are transaction-local; different clients may use the same
    /// names. A marker does not allocate a timestamp or write to the WAL.
    pub fn savepoint(&mut self, tx: &Transaction, name: &str) -> Result<()> {
        self.state(tx)?;
        self.transactions.get_mut(&tx.id).unwrap().savepoint(name)
    }

    /// Undo writes after a marker, then reconcile this owner's intents.
    ///
    /// The undo layer returns the keys in its restored private map, not
    /// merely the keys changed since the marker. This distinction matters
    /// when a key was written on both sides of the savepoint.
    ///
    /// The target marker remains usable after a successful rollback.
    pub fn rollback_to(&mut self, tx: &Transaction, name: &str) -> Result<()> {
        self.state(tx)?;
        let keys = self.transactions.get_mut(&tx.id).unwrap().rollback_to(name)?;
        self.locks.retain_for(tx.id, &keys);
        Ok(())
    }

    /// Publish a transaction and return its commit timestamp.
    ///
    /// The WAL commit contains only the final write set; intermediate
    /// values, undone mutations, and marker metadata are not persisted.
    /// Durable publication precedes removal of private state and locks.
    ///
    /// Even an empty write set receives a commit timestamp.
    pub fn commit(&mut self, tx: &Transaction) -> Result<u64> {
        let state = self.state(tx)?;
        let timestamp = self.clock + 1;
        if let Some(wal) = &self.wal {
            wal.commit(tx.id, timestamp, &state.writes)?;
        }
        let state = self.transactions.remove(&tx.id).unwrap();
        publish(&mut self.versions, &state.writes, timestamp);
        self.clock = timestamp;
        self.locks.release(tx.id);
        Ok(timestamp)
    }

    /// Forget private state without publishing any committed versions.
    ///
    /// Begin identities remain reserved in the WAL. No abort record is
    /// necessary because only complete commit records publish data.
    pub fn abort(&mut self, tx: &Transaction) -> Result<()> {
        self.state(tx)?;
        self.transactions.remove(&tx.id);
        self.locks.release(tx.id);
        Ok(())
    }

    /// Reclaim obsolete in-memory versions against the oldest active view.
    ///
    /// Transaction-local writes are outside committed chains and cannot
    /// be reclaimed here. The WAL is deliberately left unchanged; reopening
    /// an engine reconstructs its un-compacted durable history.
    pub fn gc(&mut self) -> usize {
        let watermark = self
            .transactions
            .values()
            .map(|state| state.handle.start_ts)
            .min();
        gc::collect(&mut self.versions, watermark)
    }

    /// Copy the physical version chain, including deletion markers.
    ///
    /// This diagnostic view is independent of any transaction snapshot.
    /// Entries are in increasing commit order and may shrink after GC.
    pub fn history(&self, key: &str) -> Vec<Version> {
        self.versions.get(key).cloned().unwrap_or_default()
    }

    /// Collect a prefix view in deterministic key order.
    ///
    /// The key universe includes private insertions. Values are resolved
    /// through the same path as individual gets so scans cannot invent
    /// different tombstone or snapshot visibility rules.
    ///
    /// Prefixes are literal strings, not glob patterns or path components.
    pub fn scan(&self, tx: &Transaction, prefix: &str) -> Result<Vec<(String, String)>> {
        let state = self.state(tx)?;
        let mut keys: std::collections::BTreeSet<&String> = self.versions.keys().collect();
        keys.extend(state.writes.keys());
        let mut result = Vec::new();
        for key in keys {
            if key.starts_with(prefix) {
                if let Some(value) = self.get(tx, key)? {
                    result.push((key.clone(), value));
                }
            }
        }
        Ok(result)
    }

    /// Materialize a detached copy of the complete transaction view.
    ///
    /// Later operations cannot mutate the returned map. The transaction's
    /// start timestamp remains attached for diagnostics.
    pub fn snapshot(&self, tx: &Transaction) -> Result<Snapshot> {
        Ok(Snapshot {
            read_ts: tx.start_ts,
            entries: self.scan(tx, "")?.into_iter().collect(),
        })
    }
}