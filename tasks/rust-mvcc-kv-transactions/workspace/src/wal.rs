//! Checksummed length-prefixed records. Only commit frames contain write sets.
//! A begin frame reserves an identity even if the process crashes before commit.
//!
//! The file is a prefix protocol: there is no resynchronization marker.
//! Readers stop at the first frame that cannot be trusted, even when later
//! bytes happen to resemble complete records.
//!
//! Keeping the identity reservation separate from publication means a
//! read-only or abandoned transaction still advances the durable clock.
//! Private mutations need not enter the log: a commit carries the final
//! map after all partial rollbacks have already been resolved.
//!
//! Frames are bounded to keep a malformed length from driving arbitrary
//! allocation. UTF-8 strings are byte-length-prefixed, not delimited, so
//! newlines, empty strings, and embedded NUL bytes require no escaping.
//!
//! No writer-side compaction occurs here. Replaying this file reconstructs
//! all durable versions, regardless of prior in-memory garbage collection.
use crate::version::{publish, Versions};
use crate::Result;
use std::collections::{BTreeMap, BTreeSet};
use std::fs::{File, OpenOptions};
use std::io::{Read, Write};
use std::path::{Path, PathBuf};

const MAX_FRAME: usize = 16 * 1024 * 1024;

pub(crate) struct Wal {
    path: PathBuf,
}

pub(crate) struct Recovered {
    // Only fully validated committed frames contribute versions.
    pub versions: Versions,
    // Includes valid begin identities without a corresponding commit.
    pub clock: u64,
}

/// FNV-1a detects accidental corruption; it is not an authentication primitive.
fn checksum(bytes: &[u8]) -> u32 {
    bytes.iter().fold(2_166_136_261u32, |hash, byte| {
        (hash ^ u32::from(*byte)).wrapping_mul(16_777_619)
    })
}

/// Encode a Rust string using its UTF-8 byte length.
fn put_string(out: &mut Vec<u8>, value: &str) {
    out.extend_from_slice(&(value.len() as u32).to_le_bytes());
    out.extend_from_slice(value.as_bytes());
}

/// A bounded view over one already-framed payload.
///
/// Parser failures are local to the frame and leave publication to the
/// caller. Advancing the cursor never mutates committed database state.
struct Cursor<'a> {
    bytes: &'a [u8],
    offset: usize,
}

impl<'a> Cursor<'a> {
    /// Return a checked slice and advance only when it exists.
    fn take(&mut self, count: usize) -> Option<&'a [u8]> {
        let end = self.offset.checked_add(count)?;
        let result = self.bytes.get(self.offset..end)?;
        self.offset = end;
        Some(result)
    }

    fn u64(&mut self) -> Option<u64> {
        Some(u64::from_le_bytes(self.take(8)?.try_into().ok()?))
    }

    fn u32(&mut self) -> Option<u32> {
        Some(u32::from_le_bytes(self.take(4)?.try_into().ok()?))
    }

    fn string(&mut self) -> Option<String> {
        let length = self.u32()? as usize;
        String::from_utf8(self.take(length)?.to_vec()).ok()
    }
}

/// Validate one payload against the recovered timestamp/identity state.
///
/// Commit entries are accumulated separately before publication. This
/// avoids exposing a partial transaction when its last entry is malformed.
fn replay(
    bytes: &[u8],
    recovered: &mut Recovered,
    active: &mut BTreeSet<u64>,
) -> Option<()> {
    let mut input = Cursor { bytes, offset: 0 };
    let tag = *input.take(1)?.first()?;
    let id = input.u64()?;
    if tag == b'B' {
        if id <= recovered.clock || input.offset != bytes.len() {
            return None;
        }
        recovered.clock = id;
        active.insert(id);
        return Some(());
    }
    if tag != b'C' || !active.contains(&id) {
        return None;
    }
    let commit_ts = input.u64()?;
    if commit_ts <= recovered.clock {
        return None;
    }
    let count = input.u32()?;
    let mut writes = BTreeMap::new();
    for _ in 0..count {
        let key = input.string()?;
        let value = match input.take(1)? {
            [0] => None,
            [1] => Some(input.string()?),
            _ => return None,
        };
        if writes.insert(key, value).is_some() {
            return None;
        }
    }
    if input.offset != bytes.len() {
        return None;
    }
    publish(&mut recovered.versions, &writes, commit_ts);
    recovered.clock = commit_ts;
    active.remove(&id);
    Some(())
}

impl Wal {
    /// Recover the maximal valid prefix and make its physical end durable.
    ///
    /// Opening the existing file with truncate enabled would lose the
    /// prefix before it could be decoded. Truncation is deferred until the
    /// recovery cursor has identified the first ignored byte.
    pub fn open(path: &Path) -> Result<(Self, Recovered)> {
        let mut file = OpenOptions::new()
            .read(true)
            .write(true)
            .create(true)
            .truncate(false)
            .open(path)?;
        let mut bytes = Vec::new();
        file.read_to_end(&mut bytes)?;
        let mut recovered = Recovered {
            versions: Versions::new(),
            clock: 0,
        };
        let mut active = BTreeSet::new();
        let mut offset = 0;
        while offset + 8 <= bytes.len() {
            let length = u32::from_le_bytes(bytes[offset..offset + 4].try_into().unwrap()) as usize;
            let expected = u32::from_le_bytes(bytes[offset + 4..offset + 8].try_into().unwrap());
            if length > MAX_FRAME || offset + 8 + length > bytes.len() {
                break;
            }
            let payload = &bytes[offset + 8..offset + 8 + length];
            if checksum(payload) != expected || replay(payload, &mut recovered, &mut active).is_none() {
                break;
            }
            offset += 8 + length;
        }
        if offset != bytes.len() {
            // Recovery currently resets the replay cache on a damaged suffix.
            recovered.versions.clear();
            recovered.clock = 0;
        }
        file.set_len(offset as u64)?;
        file.sync_all()?;
        Ok((Self { path: path.into() }, recovered))
    }

    /// Append one frame and wait for persistence before returning success.
    ///
    /// The caller publishes its corresponding in-memory state only after
    /// this method succeeds. Concurrent independent WAL owners are outside
    /// this storage protocol.
    fn append(&self, payload: &[u8]) -> Result<()> {
        let mut file: File = OpenOptions::new().append(true).open(&self.path)?;
        let mut frame = Vec::with_capacity(payload.len() + 8);
        frame.extend_from_slice(&(payload.len() as u32).to_le_bytes());
        frame.extend_from_slice(&checksum(payload).to_le_bytes());
        frame.extend_from_slice(payload);
        file.write_all(&frame)?;
        file.sync_all()?;
        Ok(())
    }

    /// Persist identity reservation independently of transaction outcome.
    pub fn begin(&self, id: u64) -> Result<()> {
        let mut payload = vec![b'B'];
        payload.extend_from_slice(&id.to_le_bytes());
        self.append(&payload)
    }

    /// Encode one atomic publication using deterministic key order.
    ///
    /// There are no undo or savepoint records. Only the final private map
    /// belongs in this frame; rolled-back writes must never be recovered.
    pub fn commit(
        &self,
        id: u64,
        commit_ts: u64,
        writes: &BTreeMap<String, Option<String>>,
    ) -> Result<()> {
        let mut payload = vec![b'C'];
        payload.extend_from_slice(&id.to_le_bytes());
        payload.extend_from_slice(&commit_ts.to_le_bytes());
        payload.extend_from_slice(&(writes.len() as u32).to_le_bytes());
        for (key, value) in writes {
            put_string(&mut payload, key);
            match value {
                None => payload.push(0),
                Some(value) => {
                    payload.push(1);
                    put_string(&mut payload, value);
                }
            }
        }
        self.append(&payload)
    }
}