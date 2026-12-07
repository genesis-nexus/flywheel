"""Interval helpers."""


def merge_intervals(intervals):
    """Merge overlapping or touching intervals."""
    pairs = [(a, b) for a, b in intervals]
    if any(a > b for a, b in pairs):
        raise ValueError("an interval starts after it ends")
    merged = []
    for start, end in sorted(pairs):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged
