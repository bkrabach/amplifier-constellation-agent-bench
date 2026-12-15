"""Known-good semantic repair; never overlays the protected smoke test."""

REFERENCE_FILES: dict[str, str] = {
    "minisql/planner.py": '''"""Move safe table-local filters closer to scans."""
from dataclasses import dataclass, replace

from .ast_nodes import Col, children


@dataclass(frozen=True)
class Plan:
    query: object
    scan_filters: dict


def references(expr):
    if isinstance(expr, Col):
        return {expr.name.split(".")[0]} if "." in expr.name else {"?"}
    return set().union(*(references(c) for c in children(expr)))


def plan(query):
    filters = {}
    where = query.where
    # A right-side scan restriction is not a replacement for a post-LEFT filter.
    if where is not None and all(j.kind == "INNER" for j in query.joins):
        refs = references(where)
        for join in query.joins:
            if refs == {join.table.alias}:
                filters[join.table.alias] = where
                where = None
                break
    return Plan(replace(query, where=where), filters)
''',
    "minisql/executor.py": '''"""Nested-loop execution with SQL three-valued and aggregate semantics."""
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
        for arg in expr.args:
            value = evaluate(arg, row, group)
            if value is not None:
                return value
        return None
    if isinstance(expr, UnaryOp):
        value = evaluate(expr.arg, row, group)
        return None if value is None else not value
    if isinstance(expr, BinOp):
        left, right = evaluate(expr.left, row, group), evaluate(expr.right, row, group)
        if expr.op == "AND":
            if left is False or right is False:
                return False
            return None if left is None or right is None else True
        if expr.op == "OR":
            if left is True or right is True:
                return True
            return None if left is None or right is None else False
        if left is None or right is None:
            return None
        return COMPARISONS[expr.op](left, right)
    if isinstance(expr, Agg):
        members = group if group is not None else [row]
        if expr.arg is None:
            return len(members)
        values = [evaluate(expr.arg, r) for r in members]
        values = [value for value in values if value is not None]
        if expr.op == "COUNT":
            return len(values)
        if not values:
            return None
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
        if not query.group_by:
            groups[()] = []
        for row in rows:
            key = tuple(evaluate(e, row) for e in query.group_by)
            groups.setdefault(key, []).append(row)
        units = [(members[0] if members else {}, members) for members in groups.values()]
    else:
        units = [(row, None) for row in rows]
    projected = []
    for row, group in units:
        if query.having is not None and evaluate(query.having, row, group) is not True:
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
''',
    "minisql/parser.py": r'''"""Recursive-descent parser; clauses are deliberately separate from planning."""
import re

from .ast_nodes import Agg, BinOp, Coalesce, Col, IsNull, Join, Lit, OrderItem, Select, TableRef, UnaryOp

TOKEN = re.compile(r"\s*('(?:''|[^'])*'|-?\d+(?:\.\d+)?|[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)?|!=|<=|>=|[=<>(),*;])")


def label(expr):
    if isinstance(expr, Col):
        return expr.name
    if isinstance(expr, Lit):
        if expr.value is None:
            return "NULL"
        if isinstance(expr.value, bool):
            return str(expr.value).upper()
        return "'" + expr.value.replace("'", "''") + "'" if isinstance(expr.value, str) else str(expr.value)
    if isinstance(expr, Agg):
        return f"{expr.op}({'*' if expr.arg is None else label(expr.arg)})"
    if isinstance(expr, Coalesce):
        return "COALESCE(" + ", ".join(map(label, expr.args)) + ")"
    if isinstance(expr, IsNull):
        return f"({label(expr.arg)} IS {'NOT ' if expr.negate else ''}NULL)"
    if isinstance(expr, UnaryOp):
        return f"(NOT {label(expr.arg)})"
    return f"({label(expr.left)} {expr.op} {label(expr.right)})"


class Parser:
    def __init__(self, sql):
        self.tokens = []
        pos = 0
        while sql[pos:].strip():
            match = TOKEN.match(sql, pos)
            if match is None:
                raise ValueError(f"Invalid SQL at position {pos}")
            self.tokens.append(match[1])
            pos = match.end()
        self.tokens.append("<EOF>")
        self.i = 0

    def peek(self):
        return self.tokens[self.i].upper()

    def take(self, token):
        if self.peek() == token:
            self.i += 1
            return True
        return False

    def expect(self, token):
        if not self.take(token):
            raise ValueError(f"Expected {token}, got {self.tokens[self.i]}")

    def identifier(self):
        name = self.tokens[self.i]
        if not re.fullmatch(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)?", name):
            raise ValueError(f"Expected identifier, got {name}")
        self.i += 1
        return name

    def series(self, parse):
        result = [parse()]
        while self.take(","):
            result.append(parse())
        return tuple(result)

    def table(self):
        name = self.identifier()
        return TableRef(name, self.identifier() if self.take("AS") else name)

    def item(self):
        expr = self.expr()
        return expr, self.identifier() if self.take("AS") else label(expr)

    def order(self):
        expr = self.expr()
        descending = self.take("DESC")
        if not descending:
            self.take("ASC")
        return OrderItem(expr, descending)

    def parse(self):
        self.expect("SELECT")
        items = self.series(self.item)
        self.expect("FROM")
        table = self.table()
        joins = []
        while self.peek() in ("JOIN", "INNER", "LEFT"):
            kind = "LEFT" if self.take("LEFT") else "INNER"
            self.take("INNER")
            self.expect("JOIN")
            other = self.table()
            self.expect("ON")
            joins.append(Join(kind, other, self.expr()))
        where = self.expr() if self.take("WHERE") else None
        group = ()
        if self.take("GROUP"):
            self.expect("BY")
            group = self.series(self.expr)
        having = self.expr() if self.take("HAVING") else None
        order = ()
        if self.take("ORDER"):
            self.expect("BY")
            order = self.series(self.order)
        self.take(";")
        self.expect("<EOF>")
        return Select(items, table, tuple(joins), where, group, having, order)

    def expr(self, level=0):
        operators = (("OR",), ("AND",), ("NOT",), ("=", "!=", "<", "<=", ">", ">="))
        if level == len(operators):
            return self.atom()
        if level == 2:
            return UnaryOp("NOT", self.expr(level)) if self.take("NOT") else self.expr(level + 1)
        left = self.expr(level + 1)
        if level == 3 and self.take("IS"):
            negate = self.take("NOT")
            self.expect("NULL")
            return IsNull(left, negate)
        while self.peek() in operators[level]:
            op = self.tokens[self.i].upper()
            self.i += 1
            left = BinOp(op, left, self.expr(level + 1))
        return left

    def atom(self):
        if self.take("("):
            expr = self.expr()
            self.expect(")")
            return expr
        token = self.tokens[self.i]
        self.i += 1
        if token.upper() in ("NULL", "TRUE", "FALSE"):
            return Lit({"NULL": None, "TRUE": True, "FALSE": False}[token.upper()])
        if token.startswith("'"):
            return Lit(token[1:-1].replace("''", "'"))
        if re.fullmatch(r"-?\d+(?:\.\d+)?", token):
            return Lit(float(token) if "." in token else int(token))
        if not re.fullmatch(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)?", token):
            raise ValueError(f"Expected expression, got {token}")
        if not self.take("("):
            return Col(token)
        op = token.upper()
        if op == "COALESCE":
            args = self.series(self.expr)
            self.expect(")")
            return Coalesce(args)
        if op not in ("COUNT", "SUM", "AVG", "MIN", "MAX"):
            raise ValueError(f"Unsupported function: {token}")
        arg = None if self.take("*") else self.expr()
        if arg is None and op != "COUNT":
            raise ValueError("Only COUNT accepts *")
        self.expect(")")
        return Agg(op, arg)


def parse(sql):
    return Parser(sql).parse()
''',
}
