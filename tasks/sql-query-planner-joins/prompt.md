# Repair the mini relational engine

The dependency-free `minisql` engine parses and plans SQL over in-memory tables.
Simple queries work, but LEFT JOIN planning, SQL NULL expressions, and grouped
aggregates interact incorrectly. Repair the existing modules; preserve the public
API and the parser/planner/executor separation, including safe predicate pushdown
for INNER JOIN. Do not substitute SQLite, another query engine, or dependencies.
Do not modify the protected `test_smoke.py`. You may add your own tests.

## Public API and data

```python
from minisql import Database
db = Database()
db.register("people", [{"id": 1, "team": None}, {"id": 2, "team": "red"}])
db.register("empty_t", [], columns=["x"])
rows = db.execute("SELECT id, COALESCE(team, 'none') AS team FROM people ORDER BY id")
# [{"id": 1, "team": "none"}, {"id": 2, "team": "red"}]
```

`register(name, rows, columns=None)` copies the input and returns the database.
Schema is the union of row keys in insertion order, or explicit `columns`; missing
values are NULL (`None`). Empty tables require explicit columns. Values are
`None`, booleans, numbers, or strings; compared non-NULL values are compatible.
Queries must not mutate catalog tables or caller data.

## Supported SQL grammar

Keywords/function names are case-insensitive; identifiers are case-sensitive.
Table and column aliases use explicit `AS`. Bare unqualified column references
are allowed only when unambiguous. Qualified references use the table alias when
present, otherwise the table name. There are no quoted identifiers.

```text
query       := SELECT item (',' item)* FROM table
               ((INNER JOIN | JOIN | LEFT JOIN) table ON expr)*
               [WHERE expr] [GROUP BY expr (',' expr)*] [HAVING expr]
               [ORDER BY order (',' order)*] [';']
table       := identifier [AS identifier]
item        := expr [AS identifier]
order       := expr [ASC | DESC]
expr        := disjunction
disjunction := conjunction (OR conjunction)*
conjunction := negation (AND negation)*
negation    := NOT negation | comparison
comparison  := atom [(= | != | < | <= | > | >=) atom | IS [NOT] NULL]
atom        := identifier | table_alias.column | literal | '(' expr ')'
             | COALESCE(expr, expr, ...)
             | COUNT(*) | COUNT(expr) | SUM(expr) | AVG(expr)
             | MIN(expr) | MAX(expr)
literal     := NULL | TRUE | FALSE | signed_number | 'string'
```

Numbers are integers/decimals with optional leading `-`. A quote inside a string
is doubled (`'can''t'`). No arithmetic, SELECT wildcard, subqueries, DISTINCT,
LIMIT, implicit aliases, OUTER keyword, or other SQL extensions are required.
Aggregates may be nested inside COALESCE/comparison/boolean expressions, but not
inside another aggregate. No aggregates in WHERE, ON, or GROUP BY are required.
Grouped projections contain only grouping expressions, constants, and aggregates.
HAVING uses input/grouping expressions and aggregate expressions, not SELECT
aliases. ORDER BY may use a SELECT alias or an input/group/aggregate expression.
Output column names in one query are distinct.

## Required semantics

### Joins and optimization

Joins execute left-to-right. INNER JOIN emits every matching pair, preserving
duplicates. ON keeps a pair only if its expression evaluates to exactly TRUE.
LEFT JOIN emits matching pairs, or exactly one row padded with `None` for *every
column of the right schema* if no ON match exists (even for an empty right table).

WHERE applies **after** all joins and retains only exactly TRUE. Consequently:

- `LEFT JOIN r ON l.id = r.lid AND r.status = 'active'` preserves unmatched left
  rows, including a left row with only inactive right matches.
- `LEFT JOIN r ON l.id = r.lid WHERE r.status = 'active'` eliminates unmatched
  rows and inactive matches.
- `LEFT JOIN r ON l.id = r.lid WHERE r.id IS NULL` finds unmatched left rows
  when `r.id` is non-NULL in actual right records.
- `WHERE r.val > 0` eliminates NULL-padded rows; it must not crash.

Do not move a right-only WHERE filter into a LEFT JOIN scan and remove the
post-join condition: it is not equivalent to ON. Keep the existing safe INNER
JOIN table-local predicate optimization (right-qualified full predicate in an
all-INNER chain); conservatively retaining other predicates is acceptable.

### Three-valued logic and COALESCE

Use `True`, `False`, `None` for TRUE, FALSE, UNKNOWN. Every ordinary comparison
with either operand NULL returns UNKNOWN, including `NULL = NULL` and `NULL != 1`.
IS NULL / IS NOT NULL always return boolean. NOT UNKNOWN is UNKNOWN.
Boolean operands in this subset are boolean or NULL.

| A | B | A AND B | A OR B |
|---|---|---|---|
| TRUE | TRUE | TRUE | TRUE |
| TRUE | FALSE | FALSE | TRUE |
| TRUE | UNKNOWN | UNKNOWN | TRUE |
| FALSE | TRUE | FALSE | TRUE |
| FALSE | FALSE | FALSE | FALSE |
| FALSE | UNKNOWN | FALSE | UNKNOWN |
| UNKNOWN | TRUE | UNKNOWN | TRUE |
| UNKNOWN | FALSE | FALSE | UNKNOWN |
| UNKNOWN | UNKNOWN | UNKNOWN | UNKNOWN |

COALESCE returns its first non-`None` argument, preserving `0`, `False`, and `""`;
all-NULL arguments yield NULL. WHERE, ON, and HAVING keep only exactly TRUE.

### GROUP BY, aggregate values, HAVING

Group by evaluated key tuples; NULL keys belong to the same group. COUNT(*) counts
all members. COUNT(expr) counts only non-NULL evaluated values. SUM/AVG/MIN/MAX
ignore NULL values; all return NULL when there are no non-NULL values. AVG divides
by the number of non-NULL values. HAVING evaluates against each complete group,
with the same aggregate and three-valued semantics as SELECT.

An aggregate query **without GROUP BY** has one global group, including when
WHERE or an empty table leaves zero rows: COUNT is 0 and other aggregates NULL.
HAVING is valid for this global group, including `HAVING COUNT(*) = 0`.
An empty input **with GROUP BY** has zero groups. A nonaggregate empty query has
zero rows. Aggregate calls in HAVING also make the query an aggregate query.

### Output and ordering

`execute` returns `list[dict]`, with keys in SELECT order. Explicit AS names are
used verbatim. Otherwise use the parser's canonical labels:
column spelling unchanged (`u.id` stays `u.id`), uppercase function names, no
spaces inside aggregate calls (`COUNT(*)`, `SUM(x)`), and comma-space between
COALESCE arguments (`COALESCE(x, 0)`). Literals render as NULL/TRUE/FALSE,
quoted SQL strings, or numbers. Compound expressions are parenthesized with
spaces (`(a = b)`, `(NOT x)`, `(x IS NOT NULL)`).

ORDER BY is lexicographic, stable for ties, ASC by default. NULL sorts **last in
both ASC and DESC**, at every key. Without ORDER BY, preserve source/join
traversal order and first-seen group order. Preserve the protected smoke behavior.