"""Immutable query syntax shared by parser, planner, and executor."""
from dataclasses import dataclass


class Expr:
    pass


@dataclass(frozen=True)
class Col(Expr):
    name: str


@dataclass(frozen=True)
class Lit(Expr):
    value: object


@dataclass(frozen=True)
class BinOp(Expr):
    op: str
    left: Expr
    right: Expr


@dataclass(frozen=True)
class UnaryOp(Expr):
    op: str
    arg: Expr


@dataclass(frozen=True)
class IsNull(Expr):
    arg: Expr
    negate: bool = False


@dataclass(frozen=True)
class Coalesce(Expr):
    args: tuple[Expr, ...]


@dataclass(frozen=True)
class Agg(Expr):
    op: str
    arg: Expr | None  # None represents COUNT(*).


@dataclass(frozen=True)
class TableRef:
    name: str
    alias: str


@dataclass(frozen=True)
class Join:
    kind: str
    table: TableRef
    on: Expr


@dataclass(frozen=True)
class OrderItem:
    expr: Expr
    descending: bool = False


@dataclass(frozen=True)
class Select:
    items: tuple[tuple[Expr, str], ...]
    table: TableRef
    joins: tuple[Join, ...]
    where: Expr | None
    group_by: tuple[Expr, ...]
    having: Expr | None
    order_by: tuple[OrderItem, ...]


def children(expr):
    if isinstance(expr, BinOp):
        return (expr.left, expr.right)
    if isinstance(expr, (UnaryOp, IsNull, Agg)):
        return () if expr.arg is None else (expr.arg,)
    return expr.args if isinstance(expr, Coalesce) else ()


def contains_aggregate(expr):
    return isinstance(expr, Agg) or any(contains_aggregate(c) for c in children(expr))
