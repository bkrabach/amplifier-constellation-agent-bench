"""Host-only semantic checks: no agent-visible oracle or network dependencies."""
import runpy
from pathlib import Path

import minisql
from minisql import Database
from minisql.parser import parse
from minisql.planner import plan


def sample():
    db = Database()
    db.register("users", [
        {"id": 1, "team": "a"}, {"id": 2, "team": "a"},
        {"id": 3, "team": "b"}, {"id": 4, "team": None},
    ])
    db.register("orders", [
        {"id": 10, "uid": 1, "status": "active", "val": 5},
        {"id": 11, "uid": 1, "status": "disabled", "val": None},
        {"id": 12, "uid": 2, "status": "disabled", "val": -2},
        {"id": 13, "uid": None, "status": "active", "val": 8},
    ])
    return db


def test_protected_smoke_and_inner_optimization():
    smoke = Path(minisql.__file__).parent.parent / "test_smoke.py"
    runpy.run_path(str(smoke))["test_simple_select_and_inner_join"]()
    sql = ("SELECT u.id, o.val FROM users AS u INNER JOIN orders AS o "
           "ON u.id = o.uid WHERE o.status = 'active'")
    assert sample().execute(sql) == [{"u.id": 1, "o.val": 5}]
    optimized = plan(parse(sql))
    assert "o" in optimized.scan_filters
    assert optimized.query.where is None


def test_left_join_padding_duplicate_pairs_and_null_join_keys():
    db = sample()
    db.register("nullable", [{"id": None}, {"id": 1}])
    assert db.execute(
        "SELECT nullable.id, orders.id AS oid FROM nullable LEFT JOIN orders "
        "ON nullable.id = orders.uid ORDER BY oid"
    ) == [{"nullable.id": 1, "oid": 10}, {"nullable.id": 1, "oid": 11},
          {"nullable.id": None, "oid": None}]
    db.register("nothing", [], columns=["id", "status"])
    assert db.execute(
        "SELECT users.id, nothing.status FROM users LEFT JOIN nothing ON users.id = nothing.id ORDER BY users.id"
    ) == [{"users.id": i, "nothing.status": None} for i in range(1, 5)]


def test_where_is_null_is_post_join_anti_match():
    assert sample().execute(
        "SELECT u.id FROM users AS u LEFT JOIN orders AS o ON u.id = o.uid "
        "WHERE o.id IS NULL ORDER BY u.id"
    ) == [{"u.id": 3}, {"u.id": 4}]
    assert sample().execute(
        "SELECT u.id FROM users AS u LEFT JOIN orders AS o ON u.id = o.uid "
        "WHERE o.val IS NULL ORDER BY u.id"
    ) == [{"u.id": 1}, {"u.id": 3}, {"u.id": 4}]


def test_where_and_on_are_not_interchangeable():
    db = sample()
    prefix = "SELECT u.id, o.id AS oid FROM users AS u LEFT JOIN orders AS o ON u.id = o.uid"
    assert db.execute(prefix + " WHERE o.status = 'active' ORDER BY u.id") == [{"u.id": 1, "oid": 10}]
    assert db.execute(prefix + " AND o.status = 'active' ORDER BY u.id") == [
        {"u.id": 1, "oid": 10}, {"u.id": 2, "oid": None},
        {"u.id": 3, "oid": None}, {"u.id": 4, "oid": None},
    ]
    assert db.execute(prefix + " WHERE o.val > 0") == [{"u.id": 1, "oid": 10}]


def test_chained_left_joins_preserve_unmatched_rows_and_post_filter():
    db = sample()
    db.register("labels", [{"oid": 10, "name": "yes"}, {"oid": 12, "name": "no"}])
    sql = ("SELECT u.id, z.name FROM users AS u LEFT JOIN orders AS o ON u.id = o.uid "
           "LEFT JOIN labels AS z ON o.id = z.oid WHERE z.name IS NULL ORDER BY u.id")
    assert db.execute(sql) == [
        {"u.id": 1, "z.name": None}, {"u.id": 3, "z.name": None}, {"u.id": 4, "z.name": None},
    ]


def test_three_valued_truth_tables_comparisons_and_filtering():
    db = Database().register("one", [{"id": 1}])
    literals = [("TRUE", True), ("FALSE", False), ("NULL", None)]
    for a_sql, a in literals:
        for b_sql, b in literals:
            both = False if a is False or b is False else (None if a is None or b is None else True)
            either = True if a is True or b is True else (None if a is None or b is None else False)
            assert db.execute(f"SELECT {a_sql} AND {b_sql} AS x, {a_sql} OR {b_sql} AS y FROM one") == [
                {"x": both, "y": either},
            ]
        assert db.execute(f"SELECT NOT {a_sql} AS n FROM one") == [{"n": None if a is None else not a}]
    for op in ("=", "!=", "<", "<=", ">", ">="):
        for left, right in (("NULL", "NULL"), ("NULL", "1"), ("1", "NULL")):
            assert db.execute(f"SELECT {left} {op} {right} AS v FROM one") == [{"v": None}]
            assert db.execute(f"SELECT id FROM one WHERE {left} {op} {right}") == []
    assert db.execute("SELECT id FROM one WHERE NOT NULL OR FALSE") == []
    assert db.execute("SELECT NULL IS NULL AS a, NULL IS NOT NULL AS b FROM one") == [{"a": True, "b": False}]
    assert db.execute("SELECT NOT 1 = 2 AND TRUE OR FALSE AS p FROM one") == [{"p": True}]


def test_coalesce_preserves_falsy_values_and_escaped_literals():
    db = Database().register("one", [{"x": None}])
    assert db.execute(
        "select coalesce(x, 0, 99) as a, COALESCE(NULL, FALSE, TRUE) AS b, "
        "COALESCE(NULL, '', 'fallback') AS c, COALESCE(NULL, NULL) AS d, "
        "'can''t' AS e, COALESCE(NULL, -2.5) AS f from one;"
    ) == [{"a": 0, "b": False, "c": "", "d": None, "e": "can't", "f": -2.5}]
    assert db.execute("SELECT COALESCE(x, 0) FROM one") == [{"COALESCE(x, 0)": 0}]


def test_group_count_excludes_null_and_null_keys_share_a_group():
    db = Database().register("t", [
        {"g": "a", "x": None}, {"g": "a", "x": 2}, {"g": None, "x": None},
        {"g": None, "x": 3}, {"g": "b", "x": None},
    ])
    assert db.execute(
        "SELECT g, COUNT(*) AS n, COUNT(x) AS c FROM t GROUP BY g ORDER BY g"
    ) == [{"g": "a", "n": 2, "c": 1}, {"g": "b", "n": 1, "c": 0}, {"g": None, "n": 2, "c": 1}]
    assert db.execute(
        "SELECT g FROM t GROUP BY g HAVING COUNT(*) > 1 ORDER BY g"
    ) == [{"g": "a"}, {"g": None}]


def test_aggregate_values_ignore_null_and_all_null_yields_null():
    db = Database().register("t", [
        {"g": "a", "x": None}, {"g": "a", "x": 2}, {"g": "a", "x": 4},
        {"g": "b", "x": None}, {"g": "b", "x": None},
    ])
    assert db.execute(
        "SELECT g, SUM(x), AVG(x), MIN(x), MAX(x), COUNT(x) FROM t GROUP BY g ORDER BY g"
    ) == [
        {"g": "a", "SUM(x)": 6, "AVG(x)": 3.0, "MIN(x)": 2, "MAX(x)": 4, "COUNT(x)": 2},
        {"g": "b", "SUM(x)": None, "AVG(x)": None, "MIN(x)": None, "MAX(x)": None, "COUNT(x)": 0},
    ]
    assert db.execute("SELECT COUNT(COALESCE(x, 0)) AS n FROM t") == [{"n": 5}]


def test_empty_global_group_versus_empty_grouped_query_and_having():
    db = Database().register("empty_t", [], columns=["x"])
    expected = [{"COUNT(*)": 0, "COUNT(x)": 0, "SUM(x)": None, "AVG(x)": None, "MIN(x)": None, "MAX(x)": None}]
    sql = "SELECT COUNT(*), COUNT(x), SUM(x), AVG(x), MIN(x), MAX(x) FROM empty_t"
    assert db.execute(sql) == expected
    assert db.execute(sql + " HAVING COUNT(*) = 0") == expected
    assert db.execute(sql + " HAVING SUM(x) > 0") == []
    assert db.execute(sql + " GROUP BY x") == []
    assert db.execute("SELECT x FROM empty_t") == []
    db.register("t", [{"x": 9}])
    assert db.execute("SELECT COUNT(*) AS n, SUM(x) AS s FROM t WHERE x < 0") == [{"n": 0, "s": None}]


def test_having_uses_complete_group_and_nested_aggregate_expressions():
    db = Database().register("t", [
        {"g": "a", "x": 2}, {"g": "a", "x": 4},
        {"g": "b", "x": None}, {"g": "c", "x": 8},
    ])
    assert db.execute(
        "SELECT g, COALESCE(SUM(x), 0) AS s FROM t GROUP BY g "
        "HAVING SUM(x) >= 6 AND COUNT(x) >= 2 ORDER BY g"
    ) == [{"g": "a", "s": 6}]
    assert db.execute(
        "SELECT g FROM t GROUP BY g HAVING SUM(x) IS NULL OR NOT (AVG(x) > 3) ORDER BY g"
    ) == [{"g": "a"}, {"g": "b"}]
    assert db.execute("SELECT COUNT(*) AS n FROM t HAVING COUNT(x) = 3") == [{"n": 4}]
    assert db.execute("SELECT 'ok' AS v FROM t HAVING COUNT(*) = 4") == [{"v": "ok"}]
    assert sample().execute(
        "SELECT u.team AS team, COUNT(*) AS n, COUNT(o.val) AS observed, "
        "COALESCE(SUM(o.val), 0) AS total FROM users AS u LEFT JOIN orders AS o ON u.id = o.uid "
        "WHERE o.status = 'active' OR o.id IS NULL GROUP BY u.team "
        "HAVING COALESCE(SUM(o.val), 0) >= 0 ORDER BY team"
    ) == [
        {"team": "a", "n": 1, "observed": 1, "total": 5},
        {"team": "b", "n": 1, "observed": 0, "total": 0},
        {"team": None, "n": 1, "observed": 0, "total": 0},
    ]


def test_order_aliases_multiple_keys_nulls_last_stability_and_no_mutation():
    original = [
        {"g": "b", "x": 1}, {"g": "a", "x": None}, {"g": "a", "x": 3},
        {"g": None, "x": 9}, {"g": "a", "x": 2},
    ]
    db = Database().register("t", original)
    assert db.execute("SELECT g AS k, x AS v FROM t ORDER BY k ASC, v DESC") == [
        {"k": "a", "v": 3}, {"k": "a", "v": 2}, {"k": "a", "v": None},
        {"k": "b", "v": 1}, {"k": None, "v": 9},
    ]
    assert db.execute("SELECT x FROM t ORDER BY g DESC") == [
        {"x": 1}, {"x": None}, {"x": 3}, {"x": 2}, {"x": 9},
    ]
    assert db.execute("SELECT g, SUM(x) AS total FROM t GROUP BY g ORDER BY SUM(x) DESC") == [
        {"g": None, "total": 9}, {"g": "a", "total": 5}, {"g": "b", "total": 1},
    ]
    assert db.execute("SELECT g, x FROM t") == original
    assert original[1]["x"] is None
