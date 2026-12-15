"""In-memory catalog. Inputs are copied so queries never mutate caller data."""
from .executor import execute
from .parser import parse
from .planner import plan


class Database:
    def __init__(self):
        self.tables = {}

    def register(self, name, rows, columns=None):
        data = [dict(row) for row in rows]
        schema = tuple(columns) if columns is not None else tuple(dict.fromkeys(c for row in data for c in row))
        if not schema:
            raise ValueError("Empty tables require explicit columns")
        self.tables[name] = (schema, data)
        return self

    def execute(self, sql):
        return execute(self, plan(parse(sql)))
