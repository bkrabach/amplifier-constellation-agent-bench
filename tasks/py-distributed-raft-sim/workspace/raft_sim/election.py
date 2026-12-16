"""Election mechanics, separated from transport and durable log management."""

from .rpc import RequestVoteArgs, RequestVoteReply


def start_election(node) -> None:
    node.role = "candidate"
    node.storage.current_term += 1
    node.storage.voted_for = node.id
    node.leader_id = None
    node.votes = {node.id}
    node.election_elapsed = 0
    for peer in node.peers:
        node.send(peer, RequestVoteArgs(
            node.current_term, node.id, node.log.last_index, node.log.last_term,
        ))
    if len(node.votes) >= node.majority:
        become_leader(node)


def become_leader(node) -> None:
    node.role = "leader"
    node.leader_id = node.id
    node.next_index = {peer: node.log.last_index + 1 for peer in node.peers}
    node.match_index = {peer: 0 for peer in node.peers}
    node.network.leadership.append((node.current_term, node.id))
    # A current-term no-op commits inherited entries without weakening Figure 8.
    node.log.append(node.current_term)
    node.heartbeat_elapsed = 0
    node.broadcast()


def handle_vote_request(node, source: int, args: RequestVoteArgs) -> None:
    up_to_date = args.last_log_index >= node.log.last_index
    grant = (
        args.term == node.current_term
        and node.storage.voted_for in (None, args.candidate_id)
        and up_to_date
    )
    if grant:
        node.storage.voted_for = args.candidate_id
        node.election_elapsed = 0
    node.send(source, RequestVoteReply(node.current_term, grant))


def handle_vote_reply(node, source: int, reply: RequestVoteReply) -> None:
    if node.role != "candidate" or reply.term != node.current_term:
        return
    if reply.vote_granted:
        node.votes.add(source)
        if len(node.votes) >= node.majority:
            become_leader(node)
