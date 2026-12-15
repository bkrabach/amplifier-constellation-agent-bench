from minisql import Database


def test_simple_select_and_inner_join():
    db = Database()
    db.register("users", [{"id": 1}, {"id": 2}])
    db.register("orders", [{"uid": 2, "total": 7}])
    assert db.execute("SELECT id FROM users ORDER BY id") == [{"id": 1}, {"id": 2}]
    assert db.execute(
        "SELECT users.id AS uid, orders.total FROM users INNER JOIN orders ON users.id = orders.uid"
    ) == [{"uid": 2, "orders.total": 7}]
