"""PROTECTED public sanity checks; adversarial schedules live outside workspace."""

from raft_sim import Cluster


def test_healthy_cluster_elects():
    cluster = Cluster(3)
    leader = cluster.elect()
    assert leader.role == "leader"
    assert leader.current_term >= 1


def test_healthy_cluster_commits():
    cluster = Cluster(3)
    leader = cluster.elect()
    index = leader.submit({"op": "set", "key": "hello", "value": "world"})
    assert cluster.run_until(lambda: all(n.last_applied >= index for n in cluster.nodes.values()))
    assert all(n.state_machine.values == {"hello": "world"} for n in cluster.nodes.values())
    cluster.assert_safety()
