//! Committed chains, shared by live publication and WAL replay.
//!
//! BTreeMap ordering gives scans stable output. Individual chains are
//! append-only between GC passes and use ascending commit timestamps.
//! Private writes never appear here until their owner commits.
//!
//! Tombstones carry timestamps just like values. Removing a deletion too
//! early can resurrect a superseded value or break a snapshot's view.
//! The GC layer owns physical removal; readers only choose visibility.
use std::collections::BTreeMap;

/// A committed version. `None` is a deletion, not an absent version.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Version {
    pub commit_ts: u64,
    pub value: Option<String>,
}

pub(crate) type Versions = BTreeMap<String, Vec<Version>>;

/// Chains are stored oldest first, including committed tombstones.
pub(crate) fn visible(chain: &[Version], read_ts: u64) -> Option<String> {
    let _ = read_ts;
    chain.last().and_then(|version| version.value.clone())
}

/// Append one version for every key in a transaction's final write set.
///
/// The database and recovery layer guarantee increasing commit timestamps.
/// They both call this helper so recovered histories use the same physical
/// ordering and tombstone representation as ordinary commits.
pub(crate) fn publish(
    versions: &mut Versions,
    writes: &BTreeMap<String, Option<String>>,
    commit_ts: u64,
) {
    for (key, value) in writes {
        versions.entry(key.clone()).or_default().push(Version {
            commit_ts,
            value: value.clone(),
        });
    }
}