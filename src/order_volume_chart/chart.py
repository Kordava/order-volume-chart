"""Aggregate archived and fresh orders on the same UTC grid."""

from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from .snapshot import CUTOFF, open_snapshot
from .timegrid import Grid

ARCHIVE_QUERY = """
SELECT (ts - ?) / ? AS bucket, SUM(orders)
FROM archive WHERE ts >= ? AND ts < ? GROUP BY bucket
"""
FRESH_QUERY = """
SELECT (ts - ?) / ? AS bucket, COUNT(*)
FROM fresh WHERE ts >= ? AND ts < ? GROUP BY bucket
"""


@dataclass(frozen=True)
class Interval:
    """Carry a visible half-open interval and its order count."""

    start: int
    end: int
    orders: int


def build_chart(snapshot: Path, grid: Grid) -> list[Interval]:
    """Combine the two bounded SQL aggregates in a zero-filled grid."""
    counts = [0] * grid.size
    with closing(open_snapshot(snapshot)) as connection:
        ranges = (
            (ARCHIVE_QUERY, grid.start, min(grid.end, CUTOFF)),
            (FRESH_QUERY, max(grid.start, CUTOFF), grid.end),
        )
        for query, range_start, range_end in ranges:
            if range_start >= range_end:
                continue
            # All matching timestamps are at or after the grid anchor.
            parameters = (grid.anchor, grid.step, range_start, range_end)
            for bucket, orders in connection.execute(query, parameters):
                counts[bucket] += orders

    intervals = []
    for index, orders in enumerate(counts):
        bucket_start = grid.anchor + index * grid.step
        start = max(bucket_start, grid.start)
        end = min(bucket_start + grid.step, grid.end)
        intervals.append(Interval(start, end, orders))
    return intervals
