use crate::{MvccError, Result};
use std::collections::{BTreeMap, BTreeSet};

/// Nonblocking exclusive intents, held until commit, abort, or partial undo.
#[derive(Default)]
pub(crate) struct LockTable {
    owners: BTreeMap<String, u64>,
}

impl LockTable {
    pub fn acquire(&mut self, key: &str, owner: u64) -> Result<()> {
        match self.owners.get(key) {
            Some(existing) if *existing != owner => Err(MvccError::WriteConflict),
            _ => {
                self.owners.insert(key.to_owned(), owner);
                Ok(())
            }
        }
    }

    pub fn retain_for(&mut self, owner: u64, keys: &BTreeSet<String>) {
        self.owners
            .retain(|key, current| *current != owner || keys.contains(key));
    }

    pub fn release(&mut self, owner: u64) {
        self.owners.retain(|_, current| *current != owner);
    }
}