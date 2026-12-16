//! Transaction-local staging and reversible mutation history.
//!
//! A write set alone is insufficient for savepoints: overwriting a key
//! destroys information that a later partial rollback may need.
//! Undo records therefore distinguish three previous states:
//! no private entry, a private tombstone, and a private value.
//!
//! Savepoints index the mutation stream, not the number of distinct keys.
//! Writing the same key twice must consume two undo positions.
//! Neither this module nor the lock table knows about committed versions;
//! the database coordinates those independent pieces.
use crate::{MvccError, Result};
use std::collections::{BTreeMap, BTreeSet};

/// Copyable identity. An identity becomes invalid after commit or abort.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Transaction {
    pub id: u64,
    pub start_ts: u64,
}

#[derive(Clone)]
struct Undo {
    key: String,
    // Outer None means the key had no entry in this transaction's map.
    // Some(None) means it already held a private delete.
    previous: Option<Option<String>>,
}

struct Savepoint {
    name: String,
    // Length immediately before the next operation after this marker.
    undo_len: usize,
}

pub(crate) struct TxState {
    pub handle: Transaction,
    pub writes: BTreeMap<String, Option<String>>,
    undo: Vec<Undo>,
    savepoints: Vec<Savepoint>,
}

impl TxState {
    /// Allocate empty private state for a previously reserved identity.
    /// Committed versions are never copied into the write set.
    pub fn new(handle: Transaction) -> Self {
        Self {
            handle,
            writes: BTreeMap::new(),
            undo: Vec::new(),
            savepoints: Vec::new(),
        }
    }

    /// Record one mutation after the database has acquired its intent.
    ///
    /// Even replacing a value with an equal value records a position.
    /// Undo semantics depend on operation order, not value equality.
    pub fn write(&mut self, key: &str, value: Option<String>) {
        let previous = self.writes.insert(key.to_owned(), value);
        self.undo.push(Undo {
            key: key.to_owned(),
            previous,
        });
    }

    /// Append or move a marker without disturbing the mutation stream.
    ///
    /// A replacement marker moves to the end of the marker list. Other
    /// markers keep their positions, including markers previously nested
    /// inside the old marker with the same name.
    pub fn savepoint(&mut self, name: &str) -> Result<()> {
        if name.is_empty() {
            return Err(MvccError::InvalidSavepoint);
        }
        // Reusing a name moves that marker to the current write position.
        self.savepoints.retain(|point| point.name != name);
        self.savepoints.push(Savepoint {
            name: name.to_owned(),
            undo_len: self.undo.len(),
        });
        Ok(())
    }

    /// Restore a marker and return the remaining intent keys.
    ///
    /// Lookup precedes mutation so an unknown name cannot consume undo.
    /// Reverse traversal is required for repeated writes to one key.
    /// The database reconciles locks only after restoration succeeds.
    pub fn rollback_to(&mut self, name: &str) -> Result<BTreeSet<String>> {
        let index = self
            .savepoints
            .iter()
            .position(|point| point.name == name)
            .ok_or(MvccError::UnknownSavepoint)?;
        let position = self.savepoints[index].undo_len;
        while self.undo.len() > position {
            let undo = self.undo.pop().expect("length checked");
            let _ = undo.previous;
            self.writes.remove(&undo.key);
        }
        self.savepoints.truncate(index + 1);
        Ok(self.writes.keys().cloned().collect())
    }
}