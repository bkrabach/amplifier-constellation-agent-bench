"""Compaction and installation of an already-applied state-machine prefix."""

from .rpc import InstallSnapshotArgs, InstallSnapshotReply


def take_snapshot(node) -> bytes:
    if node.last_applied <= node.log.snapshot_index:
        return node.storage.snapshot_data
    data = node.state_machine.snapshot()
    node.log.compact(node.last_applied)
    node.storage.snapshot_data = data
    return data


def send_snapshot(node, peer: int) -> None:
    node.send(peer, InstallSnapshotArgs(
        node.current_term, node.id, node.storage.snapshot_index,
        node.storage.snapshot_term, node.storage.snapshot_data,
    ))


def handle_snapshot_request(node, source: int, args: InstallSnapshotArgs) -> None:
    if args.term < node.current_term:
        node.send(source, InstallSnapshotReply(node.current_term, node.log.snapshot_index))
        return
    node.follow_leader(args.leader_id)
    if args.last_included_index > node.log.snapshot_index:
        node.log.install(args.last_included_index, args.last_included_term)
        node.storage.snapshot_data = args.data
        node.state_machine.load_snapshot(args.data)
    node.send(source, InstallSnapshotReply(node.current_term, node.log.snapshot_index))


def handle_snapshot_reply(node, source: int, reply: InstallSnapshotReply) -> None:
    if node.role != "leader" or reply.term != node.current_term:
        return
    previous_match = node.match_index[source]
    node.match_index[source] = max(node.match_index[source], reply.last_included_index)
    node.next_index[source] = max(node.next_index[source], node.match_index[source] + 1)
    if node.match_index[source] > previous_match:
        node.broadcast()
