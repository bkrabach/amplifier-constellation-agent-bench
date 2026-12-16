//! Detached read results for callers that do not need a live handle.
//!
//! Unlike a transaction identity, a materialized snapshot owns its data.
//! It does not hold a GC watermark slot or any write intents.
//! Mutating its public entries affects only that copy.
use std::collections::BTreeMap;

/// Materialized transaction view, independent of later writes and GC.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Snapshot {
    pub read_ts: u64,
    pub entries: BTreeMap<String, String>,
}

impl Snapshot {
    /// Borrow a value from the materialized map.
    ///
    /// A missing key is absence, because tombstones have already been
    /// resolved while the database constructed the view.
    pub fn get(&self, key: &str) -> Option<&str> {
        self.entries.get(key).map(String::as_str)
    }

    /// Count visible values, excluding deletion markers.
    pub fn len(&self) -> usize {
        self.entries.len()
    }

    /// Report whether the view has any visible values.
    pub fn is_empty(&self) -> bool {
        self.entries.is_empty()
    }
}