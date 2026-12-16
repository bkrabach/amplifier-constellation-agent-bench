"""Independent reference repair for the stdlib-only MVCC task."""

REFERENCE_FILES: dict[str, str] = {
    "src/version.rs": r'''
use std::collections::BTreeMap;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Version {
    pub commit_ts: u64,
    pub value: Option<String>,
}

pub(crate) type Versions = BTreeMap<String, Vec<Version>>;

pub(crate) fn visible(chain: &[Version], read_ts: u64) -> Option<String> {
    chain.iter().rev()
        .find(|version| version.commit_ts <= read_ts)
        .and_then(|version| version.value.clone())
}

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
''',
    "src/tx.rs": r'''
use crate::{MvccError, Result};
use std::collections::{BTreeMap, BTreeSet};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Transaction {
    pub id: u64,
    pub start_ts: u64,
}

struct Undo {
    key: String,
    previous: Option<Option<String>>,
}

struct Savepoint {
    name: String,
    undo_len: usize,
}

pub(crate) struct TxState {
    pub handle: Transaction,
    pub writes: BTreeMap<String, Option<String>>,
    undo: Vec<Undo>,
    savepoints: Vec<Savepoint>,
}

impl TxState {
    pub fn new(handle: Transaction) -> Self {
        Self {
            handle,
            writes: BTreeMap::new(),
            undo: Vec::new(),
            savepoints: Vec::new(),
        }
    }

    pub fn write(&mut self, key: &str, value: Option<String>) {
        let previous = self.writes.insert(key.to_owned(), value);
        self.undo.push(Undo { key: key.to_owned(), previous });
    }

    pub fn savepoint(&mut self, name: &str) -> Result<()> {
        if name.is_empty() {
            return Err(MvccError::InvalidSavepoint);
        }
        self.savepoints.retain(|point| point.name != name);
        self.savepoints.push(Savepoint {
            name: name.to_owned(),
            undo_len: self.undo.len(),
        });
        Ok(())
    }

    pub fn rollback_to(&mut self, name: &str) -> Result<BTreeSet<String>> {
        let index = self.savepoints.iter()
            .position(|point| point.name == name)
            .ok_or(MvccError::UnknownSavepoint)?;
        let position = self.savepoints[index].undo_len;
        while self.undo.len() > position {
            let undo = self.undo.pop().expect("length checked");
            match undo.previous {
                Some(value) => { self.writes.insert(undo.key, value); }
                None => { self.writes.remove(&undo.key); }
            }
        }
        self.savepoints.truncate(index + 1);
        Ok(self.writes.keys().cloned().collect())
    }
}
''',
    "src/gc.rs": r'''
use crate::version::Versions;

pub(crate) fn collect(versions: &mut Versions, watermark: Option<u64>) -> usize {
    let before: usize = versions.values().map(Vec::len).sum();
    let watermark = watermark.unwrap_or(u64::MAX);
    versions.retain(|_, chain| {
        if chain.last().is_some_and(|v| v.value.is_none() && v.commit_ts <= watermark) {
            chain.clear();
        } else if let Some(anchor) = chain.iter().rposition(|v| v.commit_ts <= watermark) {
            chain.drain(..anchor);
        }
        !chain.is_empty()
    });
    before - versions.values().map(Vec::len).sum::<usize>()
}
''',
    "src/db.rs": r'''
use crate::lock_table::LockTable;
use crate::tx::TxState;
use crate::version::{publish, visible, Versions};
use crate::wal::Wal;
use crate::{gc, MvccError, Result, Snapshot, Transaction, Version};
use std::collections::BTreeMap;
use std::path::Path;

pub struct Database {
    versions: Versions,
    transactions: BTreeMap<u64, TxState>,
    locks: LockTable,
    clock: u64,
    wal: Option<Wal>,
}

impl Database {
    pub fn memory() -> Self {
        Self {
            versions: Versions::new(),
            transactions: BTreeMap::new(),
            locks: LockTable::default(),
            clock: 0,
            wal: None,
        }
    }

    pub fn open(path: impl AsRef<Path>) -> Result<Self> {
        let (wal, recovered) = Wal::open(path.as_ref())?;
        Ok(Self {
            versions: recovered.versions,
            clock: recovered.clock,
            wal: Some(wal),
            ..Self::memory()
        })
    }

    pub fn current_ts(&self) -> u64 { self.clock }
    pub fn active_count(&self) -> usize { self.transactions.len() }

    pub fn begin(&mut self) -> Result<Transaction> {
        let timestamp = self.clock + 1;
        if let Some(wal) = &self.wal { wal.begin(timestamp)?; }
        self.clock = timestamp;
        let handle = Transaction { id: timestamp, start_ts: timestamp };
        self.transactions.insert(handle.id, TxState::new(handle));
        Ok(handle)
    }

    fn state(&self, tx: &Transaction) -> Result<&TxState> {
        self.transactions.get(&tx.id)
            .filter(|state| state.handle == *tx)
            .ok_or(MvccError::UnknownTransaction)
    }

    pub fn get(&self, tx: &Transaction, key: &str) -> Result<Option<String>> {
        let state = self.state(tx)?;
        if let Some(value) = state.writes.get(key) { return Ok(value.clone()); }
        Ok(self.versions.get(key).and_then(|chain| visible(chain, tx.start_ts)))
    }

    fn write(&mut self, tx: &Transaction, key: &str, value: Option<String>) -> Result<()> {
        self.state(tx)?;
        if self.versions.get(key).and_then(|chain| chain.last())
            .is_some_and(|version| version.commit_ts > tx.start_ts)
        {
            return Err(MvccError::WriteConflict);
        }
        self.locks.acquire(key, tx.id)?;
        self.transactions.get_mut(&tx.id).unwrap().write(key, value);
        Ok(())
    }

    pub fn put(&mut self, tx: &Transaction, key: &str, value: &str) -> Result<()> {
        self.write(tx, key, Some(value.to_owned()))
    }

    pub fn delete(&mut self, tx: &Transaction, key: &str) -> Result<()> {
        self.write(tx, key, None)
    }

    pub fn savepoint(&mut self, tx: &Transaction, name: &str) -> Result<()> {
        self.state(tx)?;
        self.transactions.get_mut(&tx.id).unwrap().savepoint(name)
    }

    pub fn rollback_to(&mut self, tx: &Transaction, name: &str) -> Result<()> {
        self.state(tx)?;
        let keys = self.transactions.get_mut(&tx.id).unwrap().rollback_to(name)?;
        self.locks.retain_for(tx.id, &keys);
        Ok(())
    }

    pub fn commit(&mut self, tx: &Transaction) -> Result<u64> {
        let state = self.state(tx)?;
        let timestamp = self.clock + 1;
        if let Some(wal) = &self.wal { wal.commit(tx.id, timestamp, &state.writes)?; }
        let state = self.transactions.remove(&tx.id).unwrap();
        publish(&mut self.versions, &state.writes, timestamp);
        self.clock = timestamp;
        self.locks.release(tx.id);
        Ok(timestamp)
    }

    pub fn abort(&mut self, tx: &Transaction) -> Result<()> {
        self.state(tx)?;
        self.transactions.remove(&tx.id);
        self.locks.release(tx.id);
        Ok(())
    }

    pub fn gc(&mut self) -> usize {
        let watermark = self.transactions.values().map(|state| state.handle.start_ts).min();
        gc::collect(&mut self.versions, watermark)
    }

    pub fn history(&self, key: &str) -> Vec<Version> {
        self.versions.get(key).cloned().unwrap_or_default()
    }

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

    pub fn snapshot(&self, tx: &Transaction) -> Result<Snapshot> {
        Ok(Snapshot {
            read_ts: tx.start_ts,
            entries: self.scan(tx, "")?.into_iter().collect(),
        })
    }
}
''',
    "src/wal.rs": r'''
use crate::version::{publish, Versions};
use crate::Result;
use std::collections::{BTreeMap, BTreeSet};
use std::fs::{File, OpenOptions};
use std::io::{Read, Write};
use std::path::{Path, PathBuf};

const MAX_FRAME: usize = 16 * 1024 * 1024;
pub(crate) struct Wal { path: PathBuf }
pub(crate) struct Recovered {
    pub versions: Versions,
    pub clock: u64,
}

fn checksum(bytes: &[u8]) -> u32 {
    bytes.iter().fold(2_166_136_261u32, |hash, byte| {
        (hash ^ u32::from(*byte)).wrapping_mul(16_777_619)
    })
}

fn put_string(out: &mut Vec<u8>, value: &str) {
    out.extend_from_slice(&(value.len() as u32).to_le_bytes());
    out.extend_from_slice(value.as_bytes());
}

struct Cursor<'a> { bytes: &'a [u8], offset: usize }

impl<'a> Cursor<'a> {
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

fn replay(bytes: &[u8], recovered: &mut Recovered, active: &mut BTreeSet<u64>) -> Option<()> {
    let mut input = Cursor { bytes, offset: 0 };
    let tag = *input.take(1)?.first()?;
    let id = input.u64()?;
    if tag == b'B' {
        if id <= recovered.clock || input.offset != bytes.len() { return None; }
        recovered.clock = id;
        active.insert(id);
        return Some(());
    }
    if tag != b'C' || !active.contains(&id) { return None; }
    let commit_ts = input.u64()?;
    if commit_ts <= recovered.clock { return None; }
    let count = input.u32()?;
    let mut writes = BTreeMap::new();
    for _ in 0..count {
        let key = input.string()?;
        let value = match input.take(1)? {
            [0] => None,
            [1] => Some(input.string()?),
            _ => return None,
        };
        if writes.insert(key, value).is_some() { return None; }
    }
    if input.offset != bytes.len() { return None; }
    publish(&mut recovered.versions, &writes, commit_ts);
    recovered.clock = commit_ts;
    active.remove(&id);
    Some(())
}

impl Wal {
    pub fn open(path: &Path) -> Result<(Self, Recovered)> {
        let mut file = OpenOptions::new().read(true).write(true)
            .create(true).truncate(false).open(path)?;
        let mut bytes = Vec::new();
        file.read_to_end(&mut bytes)?;
        let mut recovered = Recovered { versions: Versions::new(), clock: 0 };
        let mut active = BTreeSet::new();
        let mut offset = 0;
        while offset + 8 <= bytes.len() {
            let length = u32::from_le_bytes(bytes[offset..offset + 4].try_into().unwrap()) as usize;
            let expected = u32::from_le_bytes(bytes[offset + 4..offset + 8].try_into().unwrap());
            if length > MAX_FRAME || offset + 8 + length > bytes.len() { break; }
            let payload = &bytes[offset + 8..offset + 8 + length];
            if checksum(payload) != expected || replay(payload, &mut recovered, &mut active).is_none() {
                break;
            }
            offset += 8 + length;
        }
        file.set_len(offset as u64)?;
        file.sync_all()?;
        Ok((Self { path: path.into() }, recovered))
    }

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

    pub fn begin(&self, id: u64) -> Result<()> {
        let mut payload = vec![b'B'];
        payload.extend_from_slice(&id.to_le_bytes());
        self.append(&payload)
    }

    pub fn commit(
        &self, id: u64, commit_ts: u64, writes: &BTreeMap<String, Option<String>>,
    ) -> Result<()> {
        let mut payload = vec![b'C'];
        payload.extend_from_slice(&id.to_le_bytes());
        payload.extend_from_slice(&commit_ts.to_le_bytes());
        payload.extend_from_slice(&(writes.len() as u32).to_le_bytes());
        for (key, value) in writes {
            put_string(&mut payload, key);
            match value {
                None => payload.push(0),
                Some(value) => { payload.push(1); put_string(&mut payload, value); }
            }
        }
        self.append(&payload)
    }
}
''',
}
