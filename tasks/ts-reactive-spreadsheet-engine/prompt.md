# Repair a reactive spreadsheet engine

This is an offline TypeScript maintenance task, not an application/UI task.
The package has a tokenizer, expression AST/parser, dependency graph, evaluator,
formula rewriter, and synchronous `Sheet`. Repair the interacting incremental,
cycle-recovery, structural-edit, and expression-semantic defects. Preserve the
public API. Do not special-case test addresses or replace the package with a
constant answer table.

## Runtime and editable files

Run `node --test test_smoke.ts` (or `npm test`). Node 22.18+ and Node 25 execute
these `.ts` modules natively. There is no build step, no npm dependency, and no
network. Use only erasable TypeScript: no enums, namespaces, parameter properties,
or extensionless relative imports. Keep `.ts` extensions and ES modules.
`package.json` and `test_smoke.ts` are protected: do not modify either.
All implementation files under `src/` are editable; you may add local tests.
The two smoke tests are intentionally insufficient to establish correctness.

## Public API (`src/index.ts`)

Export `class Sheet` with a zero-argument constructor and these synchronous methods:

* `setCell(address: string, input: number | string | null): void`: store a finite
  number, raw text, blank (`null`), or formula (a string starting with `=`).
  Recalculate affected cells completely before returning. Replacing a formula
  must remove its former dependencies. Setting the same input is still an edit.
* `getCell(address: string): number | boolean | string | null`: return the cached
  value (or `null` for an unset/blank cell), without evaluating anything.
* `getFormula(address: string): string | null`: return stored formula text,
  including `=`, or `null` for literal/blank/unset cells. Immediately after
  `setCell`, retain the input formula text; after structural edits equivalent
  parseable text is acceptable (whitespace, letter case, extra parentheses, and
  rewritten error literals may change, but anchors and target addresses may not).
* `getEvalCount(address: string): number`: cumulative number of actual formula
  evaluations at this address since construction or `resetEvalCounts()`. Formula
  installation counts as one; literal writes, cache reads, parsing, graph walks,
  and recursive cycle-detection backedges do not count. Every formula in the
  transitive affected subgraph must evaluate exactly once per `setCell` edit,
  even if its value is unchanged. Unaffected formulas evaluate zero times.
* `resetEvalCounts(): void`: reset counters only, not values/dependencies.
* `insertRow(index: number): void`, `deleteRow(index: number): void`,
  `insertCol(index: number): void`, `deleteCol(index: number): void`.
  Structural edits rebuild counts (each remaining formula counts once at its
  new address). They must finish moving cells, rewriting formulas, rebuilding
  dependencies, and recalculating cached values before returning.

Also export `Errors` with exactly the following named entries (additional
internal helpers are fine), `isError(value): boolean` recognizing these five exact
strings, and the types `ErrorCode`, `CellInput`, and `CellValue`:

| Key | String |
| --- | --- |
| `DIV0` | `#DIV/0!` |
| `REF` | `#REF!` |
| `CYCLE` | `#CYCLE!` |
| `VALUE` | `#VALUE!` |
| `NAME` | `#NAME?` |

Only the exports of `src/index.ts` are public; other module exports are internal.
Errors are ordinary string **values**, not thrown JS errors. A raw string exactly
equal to an error code is also treated as that error by formulas.

## Addresses and formula syntax

External method addresses are case-insensitive `A1`, `Z9`, `AA10`, etc. Columns
use bijective base-26 (`Z`, `AA`, `AB`, ..., `ZZ`, `AAA`, ...), rows are positive
integers; both must fit safe JS integers. No whitespace, anchors, zero rows, or
leading row zeroes in external addresses. Invalid method addresses or structural
indices throw `RangeError` **before any mutation**. Structural indices are
positive safe integers. Test data uses small sheets, no numeric overflow, no
non-finite input numbers, and at most a few hundred cells per range.

Formula references allow independently anchored coordinates: `A1`, `$A1`,
`A$1`, `$A$1`. Names/functions/references are case-insensitive. Formula literals
are decimal/exponent numbers, `TRUE`, `FALSE`, the five error tokens above, and
double-quoted strings (`""` escapes a quote). Parentheses and commas work normally.
Malformed formulas evaluate to `#VALUE!`; unknown bare names/functions evaluate
to `#NAME?`; unknown functions do not read their arguments.

Precedence (lowest first):

1. comparisons `=`, `<>`, `<`, `<=`, `>`, `>=` (left-associative);
2. `+`, `-` (left-associative);
3. `*`, `/` (left-associative);
4. unary `+`, `-`;
5. exponent `^` (**right-associative**).

Thus `-2^2 = -4`, `2^3^2 = 512`, `2^-2 = 0.25`.
Arithmetic coerces blank to `0` and booleans to `1`/`0`; other text gives
`#VALUE!`. Division by zero gives `#DIV/0!`; non-finite arithmetic gives
`#VALUE!`. Equality/inequality use strict typed equality; ordering comparisons
require two numbers, otherwise `#VALUE!`. Binary operations propagate the left
error first, then the right. Error values propagate through arithmetic,
comparisons, unary operations, and aggregates unless explicitly caught.

Ranges are inclusive rectangles (`A1:C5`), including reversed endpoints
(`C5:A1`). Outside aggregates a range is `#VALUE!` (including a 1-cell range).
The supported functions:

* `SUM`, `AVG`, `MIN`, `MAX`, `COUNT`: zero or more scalar/range arguments;
  flatten rectangles in row-major order. Include numeric values only; ignore
  blank, boolean, and ordinary text values. Propagate the first error in argument/
  row-major order, even for `COUNT`. For no numeric values: `SUM`/`COUNT`/
  `MIN`/`MAX` return `0`, `AVG` gives `#DIV/0!`.
* `IF(condition, thenExpr, elseExpr)`: exactly 3 arguments; short-circuit.
  Numeric zero, `FALSE`, and blank are false; other numbers/`TRUE` are true;
  text gives `#VALUE!`; an error condition propagates. Read dependencies ONLY
  from the condition and selected branch. Inactive branches cannot introduce
  errors/cycles or cause recalculations when their inputs change.
* `IFERROR(expr, fallback)`: exactly 2 arguments; evaluate fallback ONLY if the
  first expression is an error; catch any of the five codes. A formula that
  actually participates in a dependency cycle is always `#CYCLE!` (even if its
  own IFERROR would catch the backedge). A downstream non-cycle formula may
  catch a cycle error with IFERROR. Wrong IF/IFERROR arity gives `#VALUE!`.

Every actually read cell, even an unset blank, is a dependency. Flipping an
IF condition or replacing a formula must rewire the graph: former branch edits
no longer invalidate it, newly active branch edits do. A diamond DAG must compute
its sink strictly once, after both dirty parents have their new values; do not
recompute disconnected formulas. Direct and indirect cycles and uncaught
downstream cycle errors return `#CYCLE!` without recursion overflow. Breaking any
edge must restore all formerly cyclic and downstream cells in that same edit.

## Structural edits

Indices are 1-based. Inserting at `i` shifts stored cells with coordinate `>= i`
up by one; deleting `i` removes stored cells at `i` and shifts those `> i` down.
This applies to **cell locations regardless of anchors in their formulas**.

For references **inside formulas**, this task deliberately defines anchors as
fixed structural coordinates (not Excel's usual structural-anchor convention):

* An anchor on the edited dimension pins that numeric coordinate: `$A1` is pinned
  for column edits but moves for row edits; `A$1` does the converse; `$A$1` never
  rewrites. It still reads whatever value occupies that fixed coordinate after
  the edit, including a new blank or the cell shifted into a deleted row/column.
* An unanchored coordinate `>= i` shifts on insertion; `> i` shifts on deletion.
  A scalar reference exactly at a deleted unanchored coordinate becomes `#REF!`.
* For a range, apply the edit to its rectangle, preserving endpoint orientation
  and anchor flags. On deletion at an unanchored boundary, shrink inward to the
  next surviving coordinate: e.g. deleting row 2 rewrites `A2:A4` to `A2:A3`,
  `A4:A2` to `A3:A2`. An interior deletion contracts its upper endpoint.
  A one-row range at the removed row (or one-column range at removed column)
  collapses to `#REF!` if both endpoints are unanchored on that axis.
  Anchored endpoints stay fixed. For mixed anchors, rewrite the unanchored
  endpoint normally; if it lies on the deletion boundary, use the surviving
  inward coordinate toward the other endpoint (or that same fixed coordinate
  if the other endpoint is anchored there). The resulting endpoints define a
  fresh inclusive rectangle.
* Do not rewrite characters inside quoted strings, error literals, or names.
  Preserve malformed formula text as malformed. An existing `#REF!` remains an
  error on later edits; no accidental resurrection. Formula text, graph edges,
  and cache must agree after every edit, not only after a later `setCell`.

No I/O, UI, file persistence, formula copying, named ranges, locale-specific
syntax, dependency packages, or async APIs are required.