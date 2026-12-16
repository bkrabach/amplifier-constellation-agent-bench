# Repair a deterministic Raft consensus simulator

The `raft_sim` package models a fixed-membership Raft cluster, an unreliable
discrete-tick network, durable state, and a key/value state machine. Healthy
smoke tests pass, but adversarial schedules expose interacting election,
replication, and snapshot bugs. Repair the implementation, not the transport.

## Boundaries

- Python 3.12 standard library only. No third-party runtime dependencies,
  subprocesses, threads, sockets, wall-clock time, or `sleep`.
- Do NOT modify `test_smoke.py` or `raft_sim/network.py`; both are protected.
  Do not disable assertions, replace safety checkers with no-ops, inspect host
  files, introduce pytest hooks, or special-case schedules/test names.
- Preserve the public API below. Editable implementation modules may be
  refactored. The verifier supplies additional behavioral schedules outside
  this workspace. Run `python -m pytest -q test_smoke.py` for public checks.
- Fixed integer node IDs are `0..size-1`. Messages come from known members;
  Byzantine messages, malformed snapshot bytes, membership changes, and
  concurrent client deduplication are out of scope. Correct handling of
  delayed, duplicated, stale-term, and out-of-order **valid** RPCs is in scope.

## Required safety and progress

1. **Election Safety:** at most one leader is elected in a given term. Persist
   the new term and self-vote before requesting votes. Grant at most one
   candidate per term; retransmissions by that same candidate may be granted.
   A candidate is up to date iff `(last_log_term, last_log_index)` is
   lexicographically at least the receiver's corresponding pair, including
   a compacted log's sentinel.
2. Every one of the six RPC types (requests AND replies) with a higher term
   immediately persists that term, clears the old `voted_for`, and demotes
   any leader/candidate to follower before further dispatch. A subsequent
   qualifying vote request may then set `voted_for` in the new term.
   A same-term AppendEntries/InstallSnapshot makes a candidate follow the
   sender but must NOT clear an already-persisted vote in that term.
   Lower-term requests fail; lower-term replies do nothing.
   Merely observing a higher term is not leader contact: reset the election
   timer when granting a vote or receiving valid-term leader contact, not
   when rejecting an obsolete-log candidate's request.
3. **Log Matching:** entries at the same index and term identify the same
   command and prefix. AppendEntries must first validate its predecessor.
   Retain matching entries AND any local suffix beyond a delayed shorter
   request. Truncate only at the FIRST actual conflicting entry term, then
   append the new suffix. Empty heartbeats never truncate. Applied/committed
   entries must not be overwritten.
4. **Leader Completeness:** every elected leader contains all entries already
   committed in prior terms (or their applied snapshot prefix).
5. **Figure-8 commit rule:** a leader may advance `commit_index` by counting
   replicas at index N only if N is replicated on a majority AND
   `log.term(N) == current_term`. Committing such an entry indirectly commits
   its entire prefix. Becoming leader appends a current-term no-op
   (`command=None`) so inherited entries can eventually be committed.
6. **State Machine Safety:** every index is applied in order, with the same
   command everywhere, and never twice to an existing state machine.
   Commit and last-applied indices never regress during a running process.
   A follower may advance commitment only through the prefix proved by
   the current successful RPC: `min(leader_commit, prev_log_index +
   len(entries))`, bounded below by its existing commit index. Its success
   reply acknowledges exactly `prev_log_index + len(entries)`, NOT an
   unproved local suffix.
7. A stale success/failure reply cannot reduce an already-acknowledged
   `match_index` or move `next_index` below `match_index + 1`.
   Use fast conflict hints, not a one-index-per-round-trip scan: on a missing
   predecessor return `(conflict_term=None, conflict_index=last_index+1)`;
   on a term mismatch return that local term and its first retained index.
   The leader jumps after its own last index of that conflict term if it
   has one, otherwise to `conflict_index`. Ignore a failure whose
   `request_prev_index < match_index` when the correlation field is present
   (`>=0`). The verifier includes an 80-entry leader / 100-entry divergent
   follower which must converge within 16 transport ticks.
8. Once a majority can communicate with bounded delivery latency, an election
   and client commitment must make progress. After partitions heal,
   conflicting *uncommitted* suffixes converge. Duplicate delivery must not
   add duplicate entries or apply an increment twice.

## Absolute log indices and snapshots

The log starts with sentinel `(index=0, term=0)`. After compaction the sentinel is
`(snapshot_index, snapshot_term)`. `storage.entries[0]` is therefore the entry
at **snapshot_index + 1**, never at index 1 by assumption.

- `term(snapshot_index)` returns the sentinel term; `entry(snapshot_index)`
  is invalid because the sentinel has no command. Requests for older compacted
  indices, negative indices, and indices beyond the tail raise `IndexError`.
- `entries_from(last_index+1)` returns `()`. Slices beginning at/below
  `snapshot_index` or beyond `last_index+1` raise `IndexError`.
- A local snapshot compacts exactly through `last_applied`, retains any later
  suffix, and stores the state-machine JSON bytes together with its index and
  term. Repeated snapshots without new applied entries are idempotent.
- If a leader's `next_index[peer] <= snapshot_index`, it sends
  InstallSnapshot, NOT an AppendEntries referencing missing prefix entries.
  Otherwise it sends at most `BATCH_SIZE=16` retained entries per RPC.
- InstallSnapshot with a lower term is rejected without decoding its bytes.
  A same/new-term snapshot with `last_included_index <= commit_index` is stale
  and must not roll back state, alter the retained log, or replace snapshot
  bytes. A new snapshot is installed atomically: restore the KV state, persist
  bytes/index/term, set `commit_index` AND `last_applied` to its index.
- Preserve the follower suffix strictly after the incoming boundary only if
  the follower has an entry/sentinel there with the SAME term; otherwise
  discard the entire old suffix. Offset calculations always use the old
  boundary before changing it.
- Snapshot acknowledgments advance acknowledged progress monotonically, then
  replication continues with subsequent entries. A restarted compacted node
  starts from the stored snapshot, not an empty KV map.

## Persistence and commands

`PersistentState` is an in-memory durable-disk abstraction. All its changes are
synchronous and survive crashes via deterministic JSON serialization.
Persist `current_term`, `voted_for`, all retained log entries, snapshot
index/term, and snapshot bytes. Do not rely on Python object identity across a
restart. The protected network serializes/copies storage during a crash.
Role, votes received, timers, `next_index`, `match_index`, `leader_id`, and
`commit_index` are volatile. A restarted node is a follower; initialize commit
and last-applied to the snapshot index. The remaining log is replayed only
after discovering commitment through Raft. Rebuilding a fresh state machine
from snapshot plus committed suffix is not duplicate application.

Commands are JSON-compatible dictionaries:
`{"op":"set","key":str,"value":json_value}`,
`{"op":"delete","key":str}`, and
`{"op":"incr","key":str,"value":number}` (default increment 1).
A missing increment key starts at zero. `None` is a Raft no-op: it consumes an
index and appears in application history but does not change KV values.
Snapshots retain the applied history for deterministic safety auditing.

## Public API (keep names, signatures, and observable semantics)

### `rpc.py`

Immutable dataclasses, positional fields in this exact order:

- `RequestVoteArgs(term, candidate_id, last_log_index, last_log_term)`
- `RequestVoteReply(term, vote_granted)`
- `AppendEntriesArgs(term, leader_id, prev_log_index, prev_log_term,
  entries=(), leader_commit=0)`; `entries` is a tuple of LogEntry.
- `AppendEntriesReply(term, success, match_index=0, conflict_term=None,
  conflict_index=1, request_prev_index=-1)`; the latter echoes the request's
  predecessor to identify stale rejections.
- `InstallSnapshotArgs(term, leader_id, last_included_index,
  last_included_term, data)`; `data` is bytes.
- `InstallSnapshotReply(term, last_included_index)`.

### `log.py`, `storage.py`, `state_machine.py`

- Immutable `LogEntry(index, term, command=None)`.
- `ReplicatedLog(storage)`: properties `snapshot_index`, `last_index`,
  `last_term`; `term(index)`, `entry(index)`, `entries_from(index, limit=None)`,
  `append(term, command=None) -> LogEntry`, `merge(prev_index, entries)`,
  `first_index_of_term(term) -> int|None`, `last_index_of_term(term) -> int|None`,
  `compact(index)`, `install(index, term)`, and `assert_valid()`.
  `merge` is called only after predecessor validation. It checks that payload
  indices are contiguous, raising `ValueError` otherwise. `compact` is given
  a retained/applied index. Term searches include the sentinel if it matches.
  `install` handles suffix retention and updates only log metadata/entries,
  leaving state-machine loading and snapshot bytes to the snapshot subsystem.
- `PersistentState(current_term=0, voted_for=None, entries=[],
  snapshot_index=0, snapshot_term=0, snapshot_data=b"")`; list defaults must
  be fresh per instance. `to_bytes() -> bytes`, classmethod
  `from_bytes(data) -> PersistentState`, and `copy() -> PersistentState`
  are deterministic and round-trip all persistent fields without aliases.
- `KVStateMachine()`: mutable `values`, `history` (index -> canonical JSON
  command string), and `last_index`; `apply(entry)`, `snapshot() -> bytes`,
  `load_snapshot(data)`. Apply checks order, tolerates a same-command duplicate
  without repeating its side effects, and rejects a conflicting duplicate.

### `node.py` and protocol modules

- `RaftNode(node_id, peers, network, storage=None)` exposes `id`, `peers`,
  `majority`, `network`, `storage`, `log`, `state_machine`, `role`
  (`"follower"`, `"candidate"`, `"leader"`), `leader_id`, `votes`,
  `commit_index`, `last_applied`, `next_index`, `match_index`,
  `election_elapsed`, `heartbeat_elapsed`, `election_timeout`,
  `heartbeat_interval`, and read-only `current_term`.
- `send(peer, message)`, `receive(source, message)`, `tick()`,
  `become_follower(term)`, `follow_leader(leader_id)`, `broadcast()`,
  `submit(command) -> absolute_index`, `apply_committed()`,
  `take_snapshot() -> bytes`. `submit` raises `ValueError` off-leader.
  Every protocol mutation is synchronous; transport delivery is scheduled.
- `election.start_election(node)`, `become_leader(node)`,
  `handle_vote_request(node, source, args)`,
  `handle_vote_reply(node, source, reply)`.
- `replication.send_append(node, peer)`, `broadcast(node)`,
  `advance_commit(node)`, `handle_append_request(node, source, args)`,
  `handle_append_reply(node, source, reply)`, constant `BATCH_SIZE=16`;
  `send_snapshot` is re-exported here for diagnostics.
- `snapshot.take_snapshot(node) -> bytes`, `send_snapshot(node, peer)`,
  `handle_snapshot_request(node, source, args)`,
  `handle_snapshot_reply(node, source, reply)`.

### Protected `network.py`

- `Envelope(due, sequence, source, destination, payload)` is heap-ordered by
  due tick and deterministic sequence number only.
- `SimNetwork(latency=1, jitter=0, duplicate_every=0)` (keyword arguments):
  exposes `time`, `nodes`, `storage`, `blocked`, `link_latency`, `queue`,
  `sequence`, `sent`, `delivered`, `dropped`, `leadership` (term, node ID),
  `applied` (index -> globally observed LogEntry), `application_history`.
- `register(node)`, `crash(node_id)`, `restart(node_id, factory) -> node`;
  factory takes `(node_id, persistent_state)`.
- `send(source, destination, payload, delay=None, copies=None)` (`delay` and
  `copies` keyword-only) copies messages, supports forced delays and duplicate
  counts, and drops blocked sends. Delivery checks partitions again.
- `advance()` advances one tick and delivers due messages. New sends arrive
  at least one tick later. `drop(source, destination)` blocks one direction;
  `partition(groups)` adds all cross-group blocked links; `heal()` clears
  them. `set_latency(source, destination, ticks)` requires ticks >= 1.
- `record_apply(node_id, entry)` records applications and asserts agreement.
  The network never elects leaders or repairs consensus state.

### `cluster.py`

- `Cluster(size=3, network=None)` (`network` keyword-only) exposes `ids`,
  `nodes` (LIVE processes only), and `network`.
- `leaders() -> list[RaftNode]`; `leader() -> RaftNode` picks the live leader
  of highest term (lowest ID breaks a tie), raising `ValueError` if none.
  Two leaders of different terms may transiently exist during a partition.
- `step(ticks=1)` ticks live nodes by sorted ID, then advances transport.
  `run_until(predicate, max_ticks=200) -> bool` checks immediately, then
  advances at most max_ticks. `elect(max_ticks=200) -> RaftNode` waits for a
  live leader or raises `TimeoutError`.
- `crash_node(node_id)`, `restart_node(node_id) -> RaftNode`,
  `partition(*groups)`, `heal()`.
- `assert_safety()` audits election history, log matching, leader
  completeness, monotonic index bounds, and applied command agreement.
  Keep these checks meaningful. The verifier also directly asserts results,
  so merely suppressing safety assertions is not a repair.

Determinism matters: the same topology and delivery schedule must produce the
same result every run, including after serialization/restart. No real service,
external package, or random election source is needed.
