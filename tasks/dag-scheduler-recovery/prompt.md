# Repair the persistent DAG scheduler

This Python 3.12 stdlib-only package has interacting bugs in dependency dispatch,
checkpoint durability/recovery, and retry accounting. Repair the implementation,
preserving the public API below. Do not change `test_smoke.py`. No packages, network,
threads, real-time deadlines, or background workers are necessary.

## Public API and graph contract

All the following names are exported by `dag_scheduler`:

- `NodeStatus`, a string Enum with `PENDING`, `RUNNING`, `COMPLETED`, `FAILED`, and
  `SKIPPED` members whose values are those uppercase strings.
- Mutable dataclass `NodeRecord(status=NodeStatus.PENDING, attempts=0, failures=0,
  recoveries=0, last_error=None)`. `attempts` counts action invocations STARTED,
  including interrupted ones; `failures` counts ordinary `Exception`s caught
  from actions; `recoveries` counts orphaned invocations reset by recovery.
  `to_dict()` returns those five fields (status as its string value);
  `NodeRecord.from_dict(data)` restores them. Nonnegative integer counters are
  required. `last_error` is a string or `None`.
- Frozen dataclass `TaskNode(name, dependencies=())`, where dependencies are a tuple
  of parent names. `DAG(nodes)` takes an iterable of `TaskNode`s, stores them in
  insertion-ordered `.nodes` keyed by name, and validates immediately.
  Empty/duplicate names, duplicate dependency names, unknown parents, self
  dependencies, and cycles raise `GraphError` (a `ValueError` subclass).
  `topological_order()` returns a tuple containing every name once, with parents
  first. At each frontier, append all currently eligible names in node insertion
  order before considering the next frontier. `parents(name)` returns its
  dependency tuple; `children(name)` returns direct children in insertion order.
  An empty DAG is valid.
- `DAG.ready(records)` returns, in node insertion order, exactly PENDING nodes
  whose parents are ALL COMPLETED; roots are ready. `DAG.blocked(records)` returns
  PENDING nodes with ANY FAILED or SKIPPED parent. Descendant skipping propagates
  transitively. Neither method changes records.
- Frozen `RunSummary(completed, failed, skipped, attempts)`: the first three fields
  are tuples of node names in graph insertion order, and `attempts` is a new
  `{name: int}` mapping for every node.

## Persistence and recovery

`StateStore(path)` accepts a string or `pathlib.Path`.
`save(records)` saves the complete `{name: NodeRecord}` mapping as UTF-8 JSON:
`{"version": 1, "nodes": {"name": {the five NodeRecord fields}, ...}}`.
`load()` round-trips it; a missing file returns `{}`. Malformed JSON, unsupported
version/schema, or invalid records raise `CheckpointError` (a `ValueError`
subclass), never silently erase or reset the file.

Saving must be atomic and durable on a POSIX local filesystem: create parent
directories if necessary, write a uniquely named temporary file in the SAME
directory as the destination, flush and `os.fsync` its contents before
`os.replace(temp, destination)`, then `os.fsync` the containing directory.
If replacement raises `OSError`, propagate it, preserve the exact previous
checkpoint bytes, and remove the temporary file. A successful save also leaves no
temporary file behind. Use actual `os.replace` and `os.fsync` calls; these fault
boundaries are part of the contract. No third-party persistence libraries.

`Scheduler(dag, actions, store, retry_policy=None, sleep=time.sleep)` uses a
mapping of node names to zero-argument callables. All graph nodes need a callable.
It exposes `.records` and `recover() -> int`. On each `recover()`:

1. Load records for this graph (missing nodes default to fresh NodeRecords;
   unknown saved nodes are an error).
2. Reset each saved RUNNING node to PENDING, increment its `recoveries` ONCE,
   and persist that reset before returning.
3. Keep its `attempts`, `failures`, and `last_error` unchanged. Keep every other
   saved status and field unchanged, including COMPLETED/FAILED/SKIPPED nodes.
4. Return the number of orphaned RUNNING nodes reset. A repeated call returns
   zero and cannot reset or charge the same orphan twice.

## Execution and retry semantics

`Scheduler.run() -> RunSummary` calls recovery first, then synchronously runs
eligible actions until all nodes are COMPLETED, FAILED, or SKIPPED:

- Never start a child before ALL its parents are COMPLETED. A node is executed
  only once after success (a diamond join must not dispatch twice). Recheck
  eligibility before dispatching queued work.
- A node with a FAILED/SKIPPED parent becomes SKIPPED without calling its action
  or increasing counters. Propagate to all descendants; unrelated branches still
  finish. Persist skipped status.
- Immediately BEFORE an action, set RUNNING, increment `attempts`, and save.
  On success set COMPLETED, clear `last_error`, and save. A second `run()` or a
  new Scheduler on the same checkpoint must not rerun terminal nodes.
- On an ordinary `Exception`, increment `failures` and set `last_error` to
  `"<ExceptionClass>: <message>"`. With retry budget remaining, set PENDING,
  save, call the injected `sleep(delay)` exactly once, and retry eventually.
  Otherwise set FAILED and save, with no terminal-failure sleep.
- Do NOT catch `BaseException` subclasses such as `KeyboardInterrupt` or
  `SystemExit`: propagate them, leaving the pre-action RUNNING checkpoint.
  Recovery of such an interrupted action does NOT consume the ordinary failure
  retry budget; its next invocation increases `attempts` again.
- Default policy is `RetryPolicy()` (no retries).

Frozen `RetryPolicy(max_retries=0, base_delay=1.0, max_delay=60.0)` rejects negative
parameters with `ValueError`. `max_retries` means EXTRA attempts after ordinary
failures: a node always gets one initial invocation plus at most `max_retries`
retries (interrupted/recovered invocations are tracked separately).
`can_retry(failures)` is called AFTER incrementing the failure counter and is true
exactly when `1 <= failures <= max_retries`.
`delay(failures)` requires a positive failure count and returns the deterministic
capped exponential `min(max_delay, base_delay * 2**(failures - 1))`. There is NO
jitter; zero delays are legal. Use the injected sleep function, not real sleeping
in tests.

The verifier checks graph validation/query ordering, diamond and uneven-depth
joins, terminal-failure skipping with independent progress, durable atomic save
ordering and replacement-failure preservation, malformed checkpoint rejection,
idempotent orphan recovery, an interrupted action followed by restart,
retry-success/exhaustion budgets, and capped backoff. Public smoke tests provide
basic record and linear-DAG API examples; passing only those is insufficient.
