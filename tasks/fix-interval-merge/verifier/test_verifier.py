import pytest
from intervals import find_gaps, merge_intervals


def test_unsorted_and_touching():
    assert merge_intervals([(5, 8), (1, 3), (3, 5), (10, 12)]) == [(1, 8), (10, 12)]


def test_contained_and_empty():
    assert merge_intervals([]) == []
    assert merge_intervals([(1, 10), (2, 4), (5, 9)]) == [(1, 10)]


def test_invalid_span_raises():
    with pytest.raises(ValueError):
        merge_intervals([(4, 4)])
    with pytest.raises(ValueError):
        merge_intervals([(5, 2)])


def test_find_gaps_clips_outside_window():
    assert find_gaps([(-5, 2), (4, 6), (6, 8), (15, 20)], 0, 10) == [(2, 4), (8, 10)]
    assert find_gaps([(0, 10)], 0, 10) == []
    assert find_gaps([], 0, 5) == [(0, 5)]


def test_find_gaps_invalid_window():
    with pytest.raises(ValueError):
        find_gaps([], 5, 5)
    with pytest.raises(ValueError):
        find_gaps([], 8, 2)
