from logstore import LogStore


def test_simple_lifecycle(tmp_path):
    store = LogStore.open(tmp_path / "db")
    store.put("name", "Ada")
    assert store.get("name") == "Ada"
    store.delete("name")
    assert store.get("name") is None
    assert store.keys() == []
