use mvcc_kv::Database;

#[test]
fn own_write_and_commit() {
    let mut db = Database::memory();
    let tx = db.begin().unwrap();
    db.put(&tx, "hello", "world").unwrap();
    assert_eq!(db.get(&tx, "hello").unwrap().as_deref(), Some("world"));
    db.commit(&tx).unwrap();
    let next = db.begin().unwrap();
    assert_eq!(db.get(&next, "hello").unwrap().as_deref(), Some("world"));
}

#[test]
fn independent_keys_and_abort() {
    let mut db = Database::memory();
    let left = db.begin().unwrap();
    let right = db.begin().unwrap();
    db.put(&left, "a", "one").unwrap();
    db.put(&right, "b", "two").unwrap();
    db.abort(&right).unwrap();
    db.commit(&left).unwrap();
    let read = db.begin().unwrap();
    assert_eq!(db.get(&read, "a").unwrap().as_deref(), Some("one"));
    assert_eq!(db.get(&read, "b").unwrap(), None);
}