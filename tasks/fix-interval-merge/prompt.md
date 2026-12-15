# Fix interval merging in `intervals.py`

The `intervals.py` module has bugs in `merge_intervals` and `find_gaps`:

1. `merge_intervals(spans)` accepts half-open integer intervals `(start, end)` with `start < end`, in any order.
   - Raise `ValueError` if any interval has `start >= end`.
   - Overlapping **or touching** intervals (`a_end >= b_start`) must be merged into minimal sorted disjoint spans.
   - An empty input returns `[]`.
2. `find_gaps(spans, window_start, window_end)` returns uncovered half-open gaps within `[window_start, window_end)` after merging `spans`.
   - Raise `ValueError` if `window_start >= window_end`.
   - Intervals outside the window must be clipped or ignored cleanly.

Do not modify `test_basic.py`.
