"""Recursive-descent parser; clauses are deliberately separate from planning."""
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
        having = self.expr() if group and self.take("HAVING") else None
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
