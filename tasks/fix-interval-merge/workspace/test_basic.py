from intervals import merge_intervals


def test_simple_overlap():
    assert merge_intervals([(1, 4), (3, 6)]) == [(1, 6)]
