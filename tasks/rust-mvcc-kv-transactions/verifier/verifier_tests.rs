use mvcc_kv::{Database, MvccError, Transaction};
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, Ordering};

fn put(db: &mut Database, key: &str, value: &str) -> u64 {
    let tx = db.begin().unwrap();
    db.put(&tx, key, value).unwrap();
    db.commit(&tx).unwrap()
}

fn value(db: &Database, tx: &Transaction, key: &str) -> Option<String> {
    db.get(tx, key).unwrap()
}

fn frame(payload: &[u8]) -> Vec<u8> {
    let checksum = payload.iter().fold(2_166_136_261u32, |hash, byte| {
        (hash ^ u32::from(*byte)).wrapping_mul(16_777_619)
    });
    let mut result = (payload.len() as u32).to_le_bytes().to_vec();
    result.extend_from_slice(&checksum.to_le_bytes());
    result.extend_from_slice(payload);
    result
}

fn begin_payload(id: u64) -> Vec<u8> {
    let mut result = vec![b'B'];
    result.extend_from_slice(&id.to_le_bytes());
    result
}

fn commit_payload(id: u64, timestamp: u64, count: u32, entries: &[u8]) -> Vec<u8> {
    let mut result = vec![b'C'];
    result.extend_from_slice(&id.to_le_bytes());
    result.extend_from_slice(&timestamp.to_le_bytes());
    result.extend_from_slice(&count.to_le_bytes());
    result.extend_from_slice(entries);
    result
}

struct LogPath(PathBuf);

impl LogPath {
    fn new() -> Self {
        static NEXT: AtomicU64 = AtomicU64::new(0);
        Self(std::env::temp_dir().join(format!(
            "mvcc-verifier-{}-{}.wal",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        )))
    }

    fn append(&self, bytes: &[u8]) {
        let mut file = OpenOptions::new().append(true).open(&self.0).unwrap();
        file.write_all(bytes).unwrap();
        file.sync_all().unwrap();
    }
}

impl Drop for LogPath {
    fn drop(&mut self) {
        let _ = fs::remove_file(&self.0);
    }
}

#[test]
fn basic_lifecycle() {
    let mut db = Database::memory();
    assert_eq!(db.current_ts(), 0);
    let tx = db.begin().unwrap();
    assert_eq!((tx.id, tx.start_ts, db.active_count()), (1, 1, 1));
    assert_eq!(value(&db, &tx, "missing"), None);
    db.put(&tx, "", "").unwrap();
    assert_eq!(value(&db, &tx, ""), Some("".into()));
    let ts = db.commit(&tx).unwrap();
    assert_eq!(ts, 2);
    assert_eq!(db.get(&tx, ""), Err(MvccError::UnknownTransaction));
    assert_eq!(db.abort(&tx), Err(MvccError::UnknownTransaction));
    let tx = db.begin().unwrap();
    db.put(&tx, "abort", "invisible").unwrap();
    let fake = Transaction { id: tx.id, start_ts: 0 };
    assert_eq!(db.put(&fake, "bad", "bad"), Err(MvccError::UnknownTransaction));
    db.abort(&tx).unwrap();
    assert_eq!(db.active_count(), 0);
    assert!(db.history("abort").is_empty());
    let read_only = db.begin().unwrap();
    let before = db.current_ts();
    assert_eq!(db.commit(&read_only).unwrap(), before + 1);
    assert_eq!(db.commit(&read_only), Err(MvccError::UnknownTransaction));
    assert_eq!(db.delete(&read_only, "k"), Err(MvccError::UnknownTransaction));
    assert_eq!(db.savepoint(&read_only, ""), Err(MvccError::UnknownTransaction));
    assert_eq!(db.rollback_to(&read_only, "absent"), Err(MvccError::UnknownTransaction));
    assert_eq!(db.snapshot(&read_only), Err(MvccError::UnknownTransaction));
}

#[test]
fn repeatable_reads() {
    let mut db = Database::memory();
    put(&mut db, "k", "old");
    let reader = db.begin().unwrap();
    assert_eq!(value(&db, &reader, "k"), Some("old".into()));
    put(&mut db, "k", "new");
    put(&mut db, "fresh", "future");
    assert_eq!(value(&db, &reader, "k"), Some("old".into()));
    assert_eq!(value(&db, &reader, "fresh"), None);
    let later = db.begin().unwrap();
    assert_eq!(value(&db, &later, "k"), Some("new".into()));
}

#[test]
fn tombstones_and_own_writes() {
    let mut db = Database::memory();
    put(&mut db, "k", "one");
    let old = db.begin().unwrap();
    let delete = db.begin().unwrap();
    db.delete(&delete, "k").unwrap();
    assert_eq!(value(&db, &delete, "k"), None);
    assert_eq!(value(&db, &old, "k"), Some("one".into()));
    db.commit(&delete).unwrap();
    assert_eq!(value(&db, &old, "k"), Some("one".into()));
    let deleted = db.begin().unwrap();
    put(&mut db, "k", "three");
    assert_eq!(value(&db, &deleted, "k"), None);
    db.put(&old, "private", "own").unwrap();
    assert_eq!(value(&db, &old, "private"), Some("own".into()));
    assert_eq!(value(&db, &deleted, "private"), None);
}

#[test]
fn snapshot_scan() {
    let mut db = Database::memory();
    put(&mut db, "p/a", "A");
    put(&mut db, "p/b", "B");
    let tx = db.begin().unwrap();
    let frozen = db.snapshot(&tx).unwrap();
    db.delete(&tx, "p/b").unwrap();
    db.put(&tx, "p/c", "C").unwrap();
    put(&mut db, "p/d", "D");
    assert_eq!(db.scan(&tx, "p/").unwrap(), vec![
        ("p/a".into(), "A".into()), ("p/c".into(), "C".into())
    ]);
    assert_eq!((frozen.len(), frozen.is_empty(), frozen.get("p/b")), (2, false, Some("B")));
    assert_eq!(frozen.read_ts, tx.start_ts);
    assert_eq!(frozen.get("p/d"), None);
    db.abort(&tx).unwrap();
    assert_eq!(db.scan(&tx, ""), Err(MvccError::UnknownTransaction));
}

#[test]
fn active_lock_conflicts() {
    let mut db = Database::memory();
    let a = db.begin().unwrap();
    let b = db.begin().unwrap();
    db.put(&a, "k", "a").unwrap();
    assert_eq!(db.delete(&b, "k"), Err(MvccError::WriteConflict));
    assert_eq!(value(&db, &b, "k"), None);
    db.put(&b, "other", "ok").unwrap();
    db.put(&a, "k", "a2").unwrap();
    db.abort(&a).unwrap();
    db.put(&b, "k", "b").unwrap();
    db.commit(&b).unwrap();
}

#[test]
fn committed_conflicts() {
    let mut db = Database::memory();
    let stale = db.begin().unwrap();
    put(&mut db, "k", "winner");
    assert_eq!(db.put(&stale, "k", "clobber"), Err(MvccError::WriteConflict));
    assert_eq!(db.delete(&stale, "k"), Err(MvccError::WriteConflict));
    db.put(&stale, "unrelated", "valid").unwrap();
    db.commit(&stale).unwrap();
    let reader = db.begin().unwrap();
    assert_eq!(value(&db, &reader, "k"), Some("winner".into()));
    let stale = db.begin().unwrap();
    let deleter = db.begin().unwrap();
    db.delete(&deleter, "k").unwrap();
    db.commit(&deleter).unwrap();
    assert_eq!(db.put(&stale, "k", "resurrect"), Err(MvccError::WriteConflict));
}

#[test]
fn savepoint_restore() {
    let mut db = Database::memory();
    put(&mut db, "deleted", "base");
    let tx = db.begin().unwrap();
    db.put(&tx, "k", "before").unwrap();
    db.delete(&tx, "deleted").unwrap();
    db.savepoint(&tx, "s").unwrap();
    db.put(&tx, "k", "after").unwrap();
    db.delete(&tx, "k").unwrap();
    db.put(&tx, "deleted", "temporary").unwrap();
    db.put(&tx, "new", "undo").unwrap();
    db.rollback_to(&tx, "s").unwrap();
    assert_eq!(value(&db, &tx, "k"), Some("before".into()));
    assert_eq!(value(&db, &tx, "deleted"), None);
    assert_eq!(value(&db, &tx, "new"), None);
    db.commit(&tx).unwrap();
    let tx = db.begin().unwrap();
    assert_eq!(value(&db, &tx, "k"), Some("before".into()));
}

#[test]
fn savepoint_lock_scope() {
    let mut db = Database::memory();
    let a = db.begin().unwrap();
    let b = db.begin().unwrap();
    db.put(&a, "held", "original").unwrap();
    db.savepoint(&a, "s").unwrap();
    db.put(&a, "held", "replacement").unwrap();
    db.delete(&a, "released").unwrap();
    db.rollback_to(&a, "s").unwrap();
    assert_eq!(db.put(&b, "held", "bad"), Err(MvccError::WriteConflict));
    db.put(&b, "released", "ok").unwrap();
    db.commit(&b).unwrap();
    db.commit(&a).unwrap();
}

#[test]
fn nested_savepoints() {
    let mut db = Database::memory();
    let tx = db.begin().unwrap();
    assert_eq!(db.savepoint(&tx, ""), Err(MvccError::InvalidSavepoint));
    db.savepoint(&tx, "outer").unwrap();
    db.put(&tx, "k", "v1").unwrap();
    db.savepoint(&tx, "inner").unwrap();
    db.put(&tx, "k", "v2").unwrap();
    assert_eq!(db.rollback_to(&tx, "absent"), Err(MvccError::UnknownSavepoint));
    assert_eq!(value(&db, &tx, "k"), Some("v2".into()));
    db.rollback_to(&tx, "inner").unwrap();
    assert_eq!(value(&db, &tx, "k"), Some("v1".into()));
    db.put(&tx, "k", "again").unwrap();
    db.rollback_to(&tx, "inner").unwrap();
    assert_eq!(value(&db, &tx, "k"), Some("v1".into()));
    db.rollback_to(&tx, "outer").unwrap();
    assert_eq!(db.rollback_to(&tx, "inner"), Err(MvccError::UnknownSavepoint));
    db.put(&tx, "k", "replacement-marker").unwrap();
    db.savepoint(&tx, "outer").unwrap();
    db.put(&tx, "k", "later").unwrap();
    db.rollback_to(&tx, "outer").unwrap();
    assert_eq!(value(&db, &tx, "k"), Some("replacement-marker".into()));
    db.commit(&tx).unwrap();
}

#[test]
fn gc_watermarks() {
    let mut db = Database::memory();
    put(&mut db, "k", "v0");
    put(&mut db, "k", "v1");
    let first = db.begin().unwrap();
    put(&mut db, "k", "v2");
    let second = db.begin().unwrap();
    put(&mut db, "k", "v3");
    assert_eq!(db.gc(), 1);
    assert_eq!(db.history("k").len(), 3);
    assert_eq!(value(&db, &first, "k"), Some("v1".into()));
    assert_eq!(value(&db, &second, "k"), Some("v2".into()));
    db.abort(&first).unwrap();
    assert_eq!(db.gc(), 1);
    assert_eq!(value(&db, &second, "k"), Some("v2".into()));
    db.abort(&second).unwrap();
    assert_eq!(db.gc(), 1);
    assert_eq!(db.gc(), 0);
    assert_eq!(db.history("k").len(), 1);
}

#[test]
fn gc_tombstones() {
    let mut db = Database::memory();
    let empty = db.begin().unwrap();
    put(&mut db, "new", "future");
    assert_eq!(db.gc(), 0);
    assert_eq!(value(&db, &empty, "new"), None);
    db.abort(&empty).unwrap();
    let old = db.begin().unwrap();
    let del = db.begin().unwrap();
    db.delete(&del, "new").unwrap();
    db.commit(&del).unwrap();
    assert_eq!(db.gc(), 0);
    assert_eq!(value(&db, &old, "new"), Some("future".into()));
    db.abort(&old).unwrap();
    let sees_deleted = db.begin().unwrap();
    assert_eq!(db.gc(), 2);
    assert!(db.history("new").is_empty());
    assert_eq!(value(&db, &sees_deleted, "new"), None);
    db.abort(&sees_deleted).unwrap();
    let tx = db.begin().unwrap();
    db.delete(&tx, "never").unwrap();
    db.commit(&tx).unwrap();
    assert_eq!(db.gc(), 1);
}

#[test]
fn wal_roundtrip() {
    let path = LogPath::new();
    let mut db = Database::open(&path.0).unwrap();
    let first = put(&mut db, "k\0λ", "first\nvalue");
    let tx = db.begin().unwrap();
    db.put(&tx, "k\0λ", "second").unwrap();
    db.put(&tx, "", "").unwrap();
    let second = db.commit(&tx).unwrap();
    let expected = db.history("k\0λ");
    drop(db);
    let mut db = Database::open(&path.0).unwrap();
    assert_eq!(db.current_ts(), second);
    assert_eq!(db.history("k\0λ"), expected);
    assert_eq!(expected.iter().map(|v| v.commit_ts).collect::<Vec<_>>(), vec![first, second]);
    assert_eq!(db.active_count(), 0);
    let tx = db.begin().unwrap();
    assert_eq!(tx.start_ts, second + 1);
    assert_eq!(value(&db, &tx, "k\0λ"), Some("second".into()));
    assert_eq!(value(&db, &tx, ""), Some("".into()));
    let invalid_path = path.0.join("missing-parent");
    assert!(matches!(Database::open(invalid_path), Err(MvccError::Io(_))));
}

#[test]
fn wal_torn_tail() {
    let path = LogPath::new();
    let mut db = Database::open(&path.0).unwrap();
    put(&mut db, "k", "durable");
    let expected = db.history("k");
    let ts = db.current_ts();
    drop(db);
    let valid = fs::read(&path.0).unwrap();
    // Test incomplete header and incomplete payload independently.
    for suffix in [&[5u8, 0, 0][..], &[5, 0, 0, 0, 0, 0, 0, 0, 1][..]] {
        fs::write(&path.0, &valid).unwrap();
        path.append(suffix);
        let mut reopened = Database::open(&path.0).unwrap();
        assert_eq!(reopened.current_ts(), ts);
        assert_eq!(reopened.history("k"), expected);
        assert_eq!(fs::metadata(&path.0).unwrap().len(), valid.len() as u64);
        put(&mut reopened, "after", "tail");
        drop(reopened);
        let mut again = Database::open(&path.0).unwrap();
        let tx = again.begin().unwrap();
        assert_eq!(value(&again, &tx, "after"), Some("tail".into()));
        assert_eq!(value(&again, &tx, "k"), Some("durable".into()));
    }
}

#[test]
fn wal_corrupt_tail() {
    let path = LogPath::new();
    let mut db = Database::open(&path.0).unwrap();
    let committed = put(&mut db, "k", "kept");
    let valid_len = fs::metadata(&path.0).unwrap().len();
    put(&mut db, "bad", "corrupt-frame");
    drop(db);
    let mut bytes = fs::read(&path.0).unwrap();
    *bytes.last_mut().unwrap() ^= 0x80;
    fs::write(&path.0, &bytes).unwrap();
    let mut db = Database::open(&path.0).unwrap();
    // The second begin frame remains valid, even though its commit is corrupt.
    assert_eq!(db.current_ts(), committed + 1);
    assert!(fs::metadata(&path.0).unwrap().len() > valid_len);
    assert_eq!(db.active_count(), 0);
    let tx = db.begin().unwrap();
    assert_eq!(value(&db, &tx, "k"), Some("kept".into()));
    assert_eq!(value(&db, &tx, "bad"), None);
    put(&mut db, "new", "valid");
    drop(db);
    let mut db = Database::open(&path.0).unwrap();
    let tx = db.begin().unwrap();
    assert_eq!(value(&db, &tx, "new"), Some("valid".into()));
    drop(db);

    // The checksum is not a substitute for semantic validation. Each
    // malformed frame is followed by a valid-looking frame that must NOT
    // be used as a resynchronization point.
    let mut original = Database::memory();
    let expected_ts = put(&mut original, "prefix", "kept");
    assert_eq!(expected_ts, 2);
    fs::write(&path.0, []).unwrap();
    let mut prefix_db = Database::open(&path.0).unwrap();
    put(&mut prefix_db, "prefix", "kept");
    drop(prefix_db);
    let prefix = fs::read(&path.0).unwrap();
    let reserve = frame(&begin_payload(3));
    let mut unknown_tag = begin_payload(3);
    unknown_tag[0] = b'X';
    let mut trailing_begin = begin_payload(3);
    trailing_begin.push(0);
    let bad_entry = [3, 0, 0, 0, b'b', b'a', b'd', 2];
    let duplicate_entries = [
        3, 0, 0, 0, b'd', b'u', b'p', 0,
        3, 0, 0, 0, b'd', b'u', b'p', 0,
    ];
    let partially_valid_entries = [
        2, 0, 0, 0, b'o', b'k', 0,
        1, 0, 0, 0, 0xff, 0,
    ];
    let cases = vec![
        (Vec::new(), frame(&unknown_tag)),
        (Vec::new(), frame(&begin_payload(2))),
        (Vec::new(), frame(&trailing_begin)),
        (Vec::new(), frame(&commit_payload(999, 4, 0, &[]))),
        (reserve.clone(), frame(&commit_payload(3, 2, 0, &[]))),
        (reserve.clone(), frame(&commit_payload(3, 4, 1, &bad_entry))),
        (reserve.clone(), frame(&commit_payload(3, 4, 2, &duplicate_entries))),
        (reserve.clone(), frame(&commit_payload(3, 4, 2, &partially_valid_entries))),
        (reserve.clone(), frame(&commit_payload(3, 4, 0, &[1]))),
        (Vec::new(), [((16 * 1024 * 1024 + 1) as u32).to_le_bytes(), [0; 4]].concat()),
    ];
    for (valid_suffix, invalid) in cases {
        let mut bytes = prefix.clone();
        bytes.extend_from_slice(&valid_suffix);
        let expected_len = bytes.len();
        bytes.extend_from_slice(&invalid);
        bytes.extend_from_slice(&frame(&begin_payload(100)));
        fs::write(&path.0, bytes).unwrap();
        let mut recovered = Database::open(&path.0).unwrap();
        assert_eq!(recovered.current_ts(), if valid_suffix.is_empty() { 2 } else { 3 });
        assert_eq!(recovered.history("prefix"), original.history("prefix"));
        assert!(recovered.history("ok").is_empty(), "malformed frame published partially");
        assert_eq!(fs::metadata(&path.0).unwrap().len(), expected_len as u64);
        put(&mut recovered, "after-invalid", "ok");
        drop(recovered);
        let mut again = Database::open(&path.0).unwrap();
        let tx = again.begin().unwrap();
        assert_eq!(value(&again, &tx, "after-invalid"), Some("ok".into()));
    }
}

#[test]
fn composed_recovery_gc() {
    let path = LogPath::new();
    let mut db = Database::open(&path.0).unwrap();
    put(&mut db, "k", "v1");
    let reader = db.begin().unwrap();
    let writer = db.begin().unwrap();
    db.put(&writer, "k", "v2").unwrap();
    db.savepoint(&writer, "durable").unwrap();
    db.put(&writer, "k", "discard").unwrap();
    db.put(&writer, "undo", "discard").unwrap();
    db.rollback_to(&writer, "durable").unwrap();
    let committed = db.commit(&writer).unwrap();
    let wal_before_gc = fs::read(&path.0).unwrap();
    assert_eq!(db.gc(), 0);
    assert_eq!(fs::read(&path.0).unwrap(), wal_before_gc);
    assert_eq!(value(&db, &reader, "k"), Some("v1".into()));
    db.abort(&reader).unwrap();
    let aborted = db.begin().unwrap();
    db.put(&aborted, "aborted", "no").unwrap();
    db.abort(&aborted).unwrap();
    let abandoned = db.begin().unwrap();
    db.put(&abandoned, "pending", "no").unwrap();
    let high = db.current_ts();
    let expected = db.history("k");
    drop(db);
    let mut db = Database::open(&path.0).unwrap();
    assert_eq!(db.current_ts(), high);
    assert!(high > committed);
    assert_eq!(db.active_count(), 0);
    assert_eq!(db.history("k"), expected);
    let tx = db.begin().unwrap();
    assert_eq!(value(&db, &tx, "k"), Some("v2".into()));
    for key in ["undo", "aborted", "pending"] {
        assert_eq!(value(&db, &tx, key), None);
    }
    assert_eq!(db.gc(), 1);
    db.put(&tx, "pending", "reacquired").unwrap();
    db.commit(&tx).unwrap();
}