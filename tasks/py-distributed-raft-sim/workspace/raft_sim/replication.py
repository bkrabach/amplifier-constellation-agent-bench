"""AppendEntries consistency, acknowledged progress, and majority commitment."""

from .rpc import AppendEntriesArgs, AppendEntriesReply
from .snapshot import send_snapshot

BATCH_SIZE = 16


def send_append(node, peer: int) -> None:
    index = node.next_index[peer]
    if index <= node.log.snapshot_index:
        index = node.log.snapshot_index + 1
    previous = index - 1
    node.send(peer, AppendEntriesArgs(
        node.current_term, node.id, previous, node.log.term(previous),
        node.log.entries_from(index, BATCH_SIZE), node.commit_index,
    ))


def handle_append_request(node, source: int, args: AppendEntriesArgs) -> None:
    def reject(term=None, index=1):
        node.send(source, AppendEntriesReply(
            node.current_term, False, conflict_term=term,
            conflict_index=index, request_prev_index=args.prev_log_index,
        ))

    if args.term < node.current_term:
        reject()
        return
    node.follow_leader(args.leader_id)
    previous = args.prev_log_index
    if previous < node.log.snapshot_index:
        reject(index=node.log.snapshot_index + 1)
        return
    if previous > node.log.last_index:
        reject(index=node.log.last_index + 1)
        return
    if node.log.term(previous) != args.prev_log_term:
        term = node.log.term(previous)
        reject(term, node.log.first_index_of_term(term))
        return
    # A correctly elected leader cannot overwrite a follower's committed entry.
    for entry in args.entries:
        if entry.index <= node.commit_index and node.log.term(entry.index) != entry.term:
            reject(index=node.commit_index + 1)
            return
    node.log.merge(previous, args.entries)
    acknowledged = previous + len(args.entries)
    node.commit_index = max(node.commit_index, min(args.leader_commit, acknowledged))
    node.apply_committed()
    node.send(source, AppendEntriesReply(
        node.current_term, True, acknowledged, request_prev_index=previous,
    ))


def handle_append_reply(node, source: int, reply: AppendEntriesReply) -> None:
    if node.role != "leader" or reply.term != node.current_term:
        return
    if reply.success:
        previous_match = node.match_index[source]
        node.match_index[source] = max(node.match_index[source], reply.match_index)
        node.next_index[source] = max(node.next_index[source], node.match_index[source] + 1)
        advance_commit(node)
        if reply.match_index > previous_match and node.next_index[source] <= node.log.last_index:
            send_append(node, source)
    else:
        if reply.request_prev_index >= 0 and reply.request_prev_index < node.match_index[source]:
            return
        node.next_index[source] = max(
            node.match_index[source] + 1, node.next_index[source] - 1,
        )
        send_append(node, source)


def advance_commit(node) -> None:
    for index in range(node.log.last_index, node.commit_index, -1):
        replicated = 1 + sum(value >= index for value in node.match_index.values())
        if replicated >= node.majority:
            node.commit_index = index
            node.apply_committed()
            return


def broadcast(node) -> None:
    if node.role != "leader":
        return
    advance_commit(node)
    for peer in node.peers:
        send_append(node, peer)


# Kept as a public import for tracing snapshot traffic alongside AppendEntries.
__all__ = ["advance_commit", "broadcast", "send_append", "send_snapshot"]
