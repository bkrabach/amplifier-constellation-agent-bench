"""Half-open integer interval utilities (contains intentional maintenance bugs)."""
from __future__ import annotations


def merge_intervals(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    if not spans:
        return []
    # Bug 1: does not validate start < end
    # Bug 2: does not sort input and uses strict `<` so touching intervals fail to merge
    merged = [spans[0]]
    for start, end in spans[1:]:
        prev_start, prev_end = merged[-1]
        if start < prev_end:
            merged[-1] = (prev_start, max(prev_end, end))
        else:
            merged.append((start, end))
    return merged


def find_gaps(spans: list[tuple[int, int]], window_start: int, window_end: int) -> list[tuple[int, int]]:
    merged = merge_intervals(spans)
    gaps: list[tuple[int, int]] = []
    cursor = window_start
    for start, end in merged:
        if start > cursor:
            gaps.append((cursor, start))
        cursor = end
    if cursor < window_end:
        gaps.append((cursor, window_end))
    return gaps
