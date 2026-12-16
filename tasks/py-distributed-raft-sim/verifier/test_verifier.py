"""Fifteen deterministic behavioral checks; no wall-clock, network, or threads."""

import random

import pytest
from raft_sim import Cluster, LogEntry, PersistentState, ReplicatedLog, SimNetwork
from raft_sim.replication import advance_commit, handle_append_reply, send_append
from raft_sim.rpc import (
    AppendEntriesArgs,
    AppendEntriesReply,
    InstallSnapshotArgs,
    InstallSnapshotReply,
    RequestVoteArgs,
    RequestVoteReply,
)
from raft_sim.state_machine import KVStateMachine


def command(key="x", value=1):
    return {"op": "set", "key": key, "value": value}


def process(terms=(), *, term=5, size=3):
    cluster = Cluster(size)
    node = cluster.nodes[0]
    node.storage.current_term = term
    for index, entry_term in enumerate(terms, 1):
        node.log.append(entry_term, command(str(index), index))
    return cluster, node


def as_leader(node):
    node.role = "leader"
    node.leader_id = node.id
    node.next_index = {peer: node.log.last_index + 1 for peer in node.peers}
    node.match_index = {peer: 0 for peer in node.peers}


def last_message(network):
    return max(network.queue, key=lambda message: message.sequence).payload


def state_at(entries):
    state = KVStateMachine()
    for entry in entries:
        state.apply(entry)
    return state.snapshot()


def test_01_healthy_cluster_singleton_and_client_contract():
    for size in (1, 3, 5):
        cluster = Cluster(size)
        leader = cluster.elect()
        index = leader.submit(command("answer", 42))
        assert cluster.run_until(lambda: all(n.last_applied >= index for n in cluster.nodes.values()))
        assert all(n.state_machine.values["answer"] == 42 for n in cluster.nodes.values())
        followers = [n for n in cluster.nodes.values() if n is not leader]
        for follower in followers:
            with pytest.raises(ValueError):
                follower.submit(command())
        cluster.assert_safety()


def test_02_higher_term_every_rpc_demotes_leader_and_candidate():
    messages = [
        RequestVoteArgs(9, 1, 0, 0),  # behind receiver; must NOT grant a vote
        RequestVoteReply(9, False),
        AppendEntriesArgs(9, 1, 0, 0),
        AppendEntriesReply(9, False),
        InstallSnapshotArgs(9, 1, 0, 0, b""),
        InstallSnapshotReply(9, 0),
    ]
    for role in ("leader", "candidate", "follower"):
        for message in messages:
            _, node = process([3], term=3)
            as_leader(node)
            node.role = role
            node.storage.voted_for = 0
            node.votes = {0}
            node.receive(1, message)
            assert node.current_term == 9, (role, type(message).__name__)
            assert node.role == "follower"
            assert node.storage.voted_for is None
            assert not node.votes
            # A delayed lower-term request/reply cannot undo the new term.
            node.receive(1, RequestVoteReply(2, True))
            assert node.current_term == 9 and node.role == "follower"


def test_03_vote_freshness_uses_term_then_index_and_one_vote():
    for candidate_index, candidate_term, expected in [
        (100, 2, False), (1, 4, True), (2, 3, False), (3, 3, True), (4, 3, True),
    ]:
        cluster, node = process([1, 3, 3], term=4)
        node.receive(1, RequestVoteArgs(4, 1, candidate_index, candidate_term))
        assert last_message(cluster.network).vote_granted is expected
        if expected:
            node.receive(2, RequestVoteArgs(4, 2, 100, 4))
            assert not last_message(cluster.network).vote_granted
            node.receive(1, RequestVoteArgs(4, 1, candidate_index, candidate_term))
            assert last_message(cluster.network).vote_granted
    # Snapshot boundary, not an empty entries list, determines freshness.
    cluster, node = process([2, 3, 3], term=4)
    node.log.compact(3)
    node.receive(1, RequestVoteArgs(4, 1, 99, 2))
    assert not last_message(cluster.network).vote_granted


def test_04_term_vote_and_suffix_survive_serialized_restart():
    cluster, node = process([1, 2, 2], term=4)
    node.receive(1, RequestVoteArgs(4, 1, 3, 2))
    before = node.storage.to_bytes()
    assert PersistentState.from_bytes(before).to_bytes() == before
    cluster.crash_node(0)
    restored = cluster.restart_node(0)
    assert restored is not node and restored.storage is not node.storage
    assert restored.storage.to_bytes() == before
    restored.receive(2, RequestVoteArgs(4, 2, 20, 5))
    assert not last_message(cluster.network).vote_granted
    assert restored.log.last_index == 3 and restored.storage.voted_for == 1
    restored.receive(2, RequestVoteReply(7, False))
    assert restored.current_term == 7 and restored.storage.voted_for is None
    cluster.crash_node(0)
    assert cluster.restart_node(0).current_term == 7


def test_05_figure_eight_majority_cannot_commit_prior_term_entry():
    _, node = process([1, 2], term=4, size=5)
    as_leader(node)
    # Figure-8's dangerous state: an old-term entry now exists on 3/5 nodes.
    node.match_index.update({1: 2, 2: 2})
    advance_commit(node)
    assert node.commit_index == node.last_applied == 0
    current = node.log.append(4, command("current", True))
    node.match_index.update({1: current.index, 2: current.index})
    advance_commit(node)
    assert node.commit_index == node.last_applied == 3
    assert node.state_machine.values == {"1": 1, "2": 2, "current": True}
    # More replicas of a prior-term suffix cannot move an already committed prefix.
    node.log.append(4, command("tail"))
    advance_commit(node)
    assert node.commit_index == 3


def test_06_delayed_duplicate_append_retains_matching_suffix():
    _, node = process([1, 2, 2, 3, 3], term=3)
    original = tuple(node.storage.entries)
    node.receive(1, AppendEntriesArgs(3, 1, 1, 1, original[1:3]))
    assert tuple(node.storage.entries) == original
    node.receive(1, AppendEntriesArgs(3, 1, 1, 1, ()))
    assert tuple(node.storage.entries) == original
    # Retain a matching prefix; truncate ONLY the first actual term conflict.
    replacement = (original[2], LogEntry(4, 4, command("new")), LogEntry(5, 4))
    node.receive(1, AppendEntriesArgs(4, 1, 2, 2, replacement))
    assert tuple(node.storage.entries) == original[:3] + replacement[1:]
    node.receive(1, AppendEntriesArgs(4, 1, 2, 2, replacement))
    assert tuple(node.storage.entries) == original[:3] + replacement[1:]
    node.log.assert_valid()


def test_07_append_ack_and_commit_only_cover_proven_prefix():
    cluster, node = process([1, 2, 2, 3, 3], term=3)
    first = tuple(node.storage.entries)
    node.receive(1, AppendEntriesArgs(3, 1, 1, 1, first[1:3], leader_commit=5))
    response = last_message(cluster.network)
    assert response.success and response.match_index == 3
    assert node.commit_index == node.last_applied == 3
    assert node.log.last_index == 5
    node.receive(1, AppendEntriesArgs(3, 1, 0, 0, (), leader_commit=5))
    assert node.commit_index == 3 and node.log.last_index == 5
    # Never allow a malformed leader to rewrite an applied prefix.
    before = node.storage.to_bytes()
    node.receive(1, AppendEntriesArgs(3, 1, 1, 1, (LogEntry(2, 3),)))
    assert not last_message(cluster.network).success
    assert node.storage.to_bytes() == before
    node.receive(1, AppendEntriesArgs(2, 1, 0, 0, ()))
    assert not last_message(cluster.network).success


def test_08_conflict_hints_jump_terms_and_stale_reply_cannot_regress():
    cluster, node = process([1, 2, 2, 2, 4, 4], term=5)
    node.receive(1, AppendEntriesArgs(5, 1, 9, 5))
    response = last_message(cluster.network)
    assert not response.success and response.conflict_index == 7 and response.conflict_term is None
    node.receive(1, AppendEntriesArgs(5, 1, 4, 3))
    response = last_message(cluster.network)
    assert response.conflict_term == 2 and response.conflict_index == 2
    as_leader(node)
    handle_append_reply(node, 1, AppendEntriesReply(5, False, conflict_term=2, conflict_index=2))
    assert node.next_index[1] == 5  # jump after OUR last entry of the reported term
    node.next_index[1] = 7
    handle_append_reply(node, 1, AppendEntriesReply(5, False, conflict_term=3, conflict_index=2))
    assert node.next_index[1] == 2  # absent term uses follower's first-conflict index
    handle_append_reply(node, 1, AppendEntriesReply(5, True, 5))
    assert node.next_index[1] == 6 and node.match_index[1] == 5
    handle_append_reply(node, 1, AppendEntriesReply(
        5, False, conflict_index=1, request_prev_index=2,
    ))
    handle_append_reply(node, 1, AppendEntriesReply(5, True, 3))
    assert node.next_index[1] >= 6 and node.match_index[1] == 5


def test_09_large_divergent_follower_catches_up_without_linear_probe():
    cluster, leader = process([1] * 3 + [4] * 77, term=4, size=2)
    follower = cluster.nodes[1]
    follower.storage.current_term = 4
    for index in range(100):
        follower.log.append(1 if index < 3 else 2, command(str(index + 1), index + 1))
    as_leader(leader)
    send_append(leader, 1)
    for _ in range(16):
        cluster.network.advance()  # no election ticks in this transport micro-schedule
    assert follower.storage.entries == leader.storage.entries
    assert leader.match_index[1] == 80
    assert leader.commit_index == 80
    assert cluster.network.delivered < 40


def test_10_partition_new_leader_overwrites_only_uncommitted_tail():
    cluster = Cluster(3, network=SimNetwork(jitter=1, duplicate_every=4))
    old = cluster.elect()
    committed = old.submit(command("stable", "durable"))
    assert cluster.run_until(lambda: all(n.last_applied >= committed for n in cluster.nodes.values()))
    others = [i for i in cluster.ids if i != old.id]
    cluster.partition([old.id], others)
    orphan = old.submit(command("orphan", "must-not-apply"))
    assert cluster.run_until(lambda: any(n.role == "leader" and n.id != old.id for n in cluster.nodes.values()))
    new = cluster.leader()
    assert new.id != old.id and new.current_term > old.current_term
    index = new.submit(command("winner", "majority"))
    assert cluster.run_until(lambda: all(cluster.nodes[i].last_applied >= index for i in others))
    assert old.commit_index < orphan
    cluster.heal()
    assert cluster.run_until(lambda: all(
        n.state_machine.values == {"stable": "durable", "winner": "majority"}
        for n in cluster.nodes.values()
    ), 250)
    cluster.assert_safety()


def test_11_full_crash_replays_suffix_without_double_applying_increment():
    cluster = Cluster(3)
    leader = cluster.elect()
    index = leader.submit({"op": "incr", "key": "counter"})
    assert cluster.run_until(lambda: all(n.last_applied >= index for n in cluster.nodes.values()))
    # Mix one compacted disk and two uncompacted disks.
    leader.take_snapshot()
    disks = {i: node.storage.to_bytes() for i, node in cluster.nodes.items()}
    for node_id in cluster.ids:
        cluster.crash_node(node_id)
    for node_id in cluster.ids:
        restarted = cluster.restart_node(node_id)
        assert restarted.storage.to_bytes() == disks[node_id]
    cluster.elect()
    assert cluster.run_until(lambda: all(
        n.state_machine.values.get("counter") == 1 for n in cluster.nodes.values()
    ))
    index = cluster.leader().submit({"op": "incr", "key": "counter"})
    assert cluster.run_until(lambda: all(n.last_applied >= index for n in cluster.nodes.values()))
    assert all(n.state_machine.values["counter"] == 2 for n in cluster.nodes.values())
    cluster.assert_safety()


def test_12_log_offset_sentinel_compaction_and_suffix_retention():
    storage = PersistentState()
    log = ReplicatedLog(storage)
    for term in (1, 1, 2, 2, 3, 3):
        log.append(term)
    log.compact(4)
    assert log.snapshot_index == 4 and log.term(4) == 2
    assert log.last_index == 6 and log.last_term == 3
    assert log.entry(5).index == 5
    assert [e.index for e in log.entries_from(5)] == [5, 6]
    assert log.entries_from(7) == ()
    for invalid in (-1, 0, 3, 7):
        with pytest.raises(IndexError):
            log.term(invalid)
    with pytest.raises(IndexError):
        log.entries_from(4)
    log.merge(4, (LogEntry(5, 3),))
    assert log.last_index == 6
    log.install(5, 3)
    assert log.last_index == 6 and log.term(5) == 3
    log.install(6, 9)
    assert log.last_index == log.snapshot_index == 6 and not storage.entries
    assert log.append(10).index == 7
    log.assert_valid()


def test_13_snapshot_install_restores_offsets_and_ignores_stale_prefix():
    cluster, node = process([1, 1, 1, 2, 3], term=5)
    node.commit_index = 3
    node.apply_committed()
    original = node.storage.to_bytes()
    stale = state_at(node.storage.entries[:2])
    node.receive(1, InstallSnapshotArgs(5, 1, 2, 1, stale))
    assert node.storage.to_bytes() == original
    assert node.last_applied == 3 and node.state_machine.last_index == 3
    data = state_at(node.storage.entries[:4])
    node.receive(1, InstallSnapshotArgs(5, 1, 4, 2, data))
    assert node.commit_index == node.last_applied == 4
    assert node.state_machine.snapshot() == data
    assert node.log.snapshot_index == 4 and node.log.last_index == 5
    assert node.log.entry(5).term == 3
    assert node.storage.snapshot_data == data
    # A conflicting snapshot boundary discards the entire old suffix.
    replacement = [LogEntry(i, 6, command(str(i), i)) for i in range(1, 7)]
    node.receive(1, InstallSnapshotArgs(6, 1, 6, 6, state_at(replacement)))
    assert node.last_applied == node.commit_index == node.log.last_index == 6
    assert not node.storage.entries
    node.receive(1, InstallSnapshotArgs(5, 1, 8, 8, b"invalid stale-term data"))
    assert node.last_applied == 6
    cluster.crash_node(0)
    node = cluster.restart_node(0)
    assert node.last_applied == 6 and node.state_machine.values["6"] == 6


def test_14_compacted_leader_sends_snapshot_then_suffix_to_lagging_follower():
    cluster = Cluster(3, network=SimNetwork(duplicate_every=5))
    leader = cluster.elect()
    first = leader.submit(command("first", 1))
    assert cluster.run_until(lambda: all(n.last_applied >= first for n in cluster.nodes.values()))
    lagging = next(n for n in cluster.nodes.values() if n.id != leader.id)
    lagging.election_timeout = 10000
    cluster.partition([lagging.id], [i for i in cluster.ids if i != lagging.id])
    for value in range(30):
        index = leader.submit(command("latest", value))
        assert cluster.run_until(lambda: leader.last_applied >= index)
    snapshot_bytes = leader.take_snapshot()
    boundary = leader.log.snapshot_index
    assert boundary > lagging.log.last_index
    assert leader.take_snapshot() == snapshot_bytes
    for value in range(30, 35):
        index = leader.submit(command("latest", value))
        assert cluster.run_until(lambda: leader.last_applied >= index)
    cluster.heal()
    cluster.network.queue.clear()
    send_append(leader, lagging.id)
    assert isinstance(last_message(cluster.network), InstallSnapshotArgs)
    assert cluster.run_until(lambda: lagging.last_applied >= index, 60)
    assert lagging.log.snapshot_index >= boundary
    assert lagging.state_machine.values == leader.state_machine.values
    assert lagging.state_machine.values["latest"] == 34
    assert leader.match_index[lagging.id] >= boundary
    cluster.assert_safety()


def test_15_seeded_chaos_partitions_duplicates_reordering_crash_and_snapshots():
    for seed in (7, 19, 73):
        rng = random.Random(seed)
        cluster = Cluster(5, network=SimNetwork(jitter=2, duplicate_every=3))
        cluster.elect()
        crashed = None
        for tick in range(210):
            if tick % 50 == 0:
                group = rng.sample(list(cluster.ids), 2)
                cluster.partition(group, [i for i in cluster.ids if i not in group])
            if tick % 50 == 25:
                cluster.heal()
            if tick == 80:
                crashed = rng.choice(list(cluster.nodes))
                cluster.crash_node(crashed)
            if tick == 95:
                cluster.restart_node(crashed)
            if tick % 31 == 10:
                a, b = rng.sample(list(cluster.ids), 2)
                cluster.network.drop(a, b)
                cluster.network.set_latency(b, a, 1 + rng.randrange(3))
            if tick % 13 == 0 and cluster.leaders():
                cluster.leader().submit(command(f"k{tick % 4}", [seed, tick]))
            if tick % 17 == 0:
                node = rng.choice(list(cluster.nodes.values()))
                if node.last_applied > node.log.snapshot_index:
                    node.take_snapshot()
            cluster.step()
            cluster.assert_safety()
        cluster.heal()
        cluster.step(120)
        index = cluster.leader().submit(command("barrier", seed))
        assert cluster.run_until(lambda: all(n.last_applied >= index for n in cluster.nodes.values()), 400)
        values = [n.state_machine.values for n in cluster.nodes.values()]
        assert all(value == values[0] for value in values)
        assert values[0]["barrier"] == seed
        cluster.assert_safety()
