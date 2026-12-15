"""Move table-local filters closer to scans to reduce join work."""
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
    if where is not None:
        refs = references(where)
        for join in query.joins:
            if refs == {join.table.alias}:
                filters[join.table.alias] = where
                where = None
                break
    return Plan(replace(query, where=where), filters)
