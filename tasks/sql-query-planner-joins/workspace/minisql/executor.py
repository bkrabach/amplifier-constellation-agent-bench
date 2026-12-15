"""Nested-loop execution with expression evaluation and grouped projection."""
import operator

from .ast_nodes import Agg, BinOp, Coalesce, Col, IsNull, Lit, UnaryOp, contains_aggregate

COMPARISONS = {"=": operator.eq, "!=": operator.ne, "<": operator.lt,
               "<=": operator.le, ">": operator.gt, ">=": operator.ge}


def evaluate(expr, row, group=None):
    if isinstance(expr, Lit):
        return expr.value
    if isinstance(expr, Col):
        if expr.name in row:
            return row[expr.name]
        matches = [v for k, v in row.items() if k.endswith("." + expr.name)]
        if len(matches) != 1:
            raise ValueError(f"Unknown or ambiguous column: {expr.name}")
        return matches[0]
    if isinstance(expr, IsNull):
        result = evaluate(expr.arg, row, group) is None
        return not result if expr.negate else result
    if isinstance(expr, Coalesce):
        return next((v for arg in expr.args if (v := evaluate(arg, row, group))), None)
    if isinstance(expr, UnaryOp):
        return not evaluate(expr.arg, row, group)
    if isinstance(expr, BinOp):
        left, right = evaluate(expr.left, row, group), evaluate(expr.right, row, group)
        if expr.op == "AND":
            return left and right
        if expr.op == "OR":
            return left or right
        return COMPARISONS[expr.op](left, right)
    if isinstance(expr, Agg):
        members = group or [row]
        values = [evaluate(expr.arg, r) for r in members] if expr.arg else members
        if expr.op == "COUNT":
            return len(values)
        if not values:
            return 0
        if expr.op == "SUM":
            return sum(values)
        if expr.op == "AVG":
            return sum(values) / len(values)
        return (min if expr.op == "MIN" else max)(values)
    raise TypeError(f"Unsupported expression: {expr!r}")


def scan(database, table, predicate=None):
    columns, data = database.tables[table.name]
    result = []
    for original in data:
        row = {f"{table.alias}.{c}": original.get(c) for c in columns}
        if predicate is None or evaluate(predicate, row) is True:
            result.append(row)
    return result


def execute(database, plan):
    query = plan.query
    rows = scan(database, query.table)
    for join in query.joins:
        right = scan(database, join.table, plan.scan_filters.get(join.table.alias))
        columns = database.tables[join.table.name][0]
        padding = {f"{join.table.alias}.{c}": None for c in columns}
        joined = []
        for left in rows:
            matches = [left | r for r in right if evaluate(join.on, left | r) is True]
            joined.extend(matches or ([left | padding] if join.kind == "LEFT" else []))
        rows = joined
    if query.where is not None:
        rows = [r for r in rows if evaluate(query.where, r) is True]
    aggregated = bool(query.group_by) or any(contains_aggregate(e) for e, _ in query.items)
    aggregated = aggregated or (query.having is not None and contains_aggregate(query.having))
    groups = {}
    if aggregated:
        for row in rows:
            key = tuple(evaluate(e, row) for e in query.group_by)
            groups.setdefault(key, []).append(row)
        units = [(members[0], members) for members in groups.values()]
    else:
        units = [(row, None) for row in rows]
    projected = []
    for row, group in units:
        if query.having is not None and evaluate(query.having, row) is not True:
            continue
        output = {name: evaluate(expr, row, group) for expr, name in query.items}
        projected.append((output, row, group))
    # Stable sorts implement lexicographic ORDER BY; NULL is last in both directions.
    for item in reversed(query.order_by):
        present, missing = [], []
        for entry in projected:
            output, row, group = entry
            value = evaluate(item.expr, row | output, group)
            (missing if value is None else present).append((value, entry))
        present.sort(key=lambda pair: pair[0], reverse=item.descending)
        projected = [entry for _, entry in present + missing]
    return [output for output, _, _ in projected]
