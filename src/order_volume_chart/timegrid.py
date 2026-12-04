"""Parse UTC timestamps and select a grid within the point budget."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
MINUTE = 60
HOUR = 60 * MINUTE
POINT_BUDGET = 120
STEPS = {"minute": MINUTE, "hour": HOUR}


def parse_time(value: str, precision: str) -> int:
    """Convert an exact UTC wall-clock timestamp to integer epoch seconds."""
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is not None or parsed.isoformat(timespec=precision) != value:
        raise ValueError(f"Invalid UTC timestamp: {value!r}.")
    return (parsed.replace(tzinfo=UTC) - EPOCH) // timedelta(seconds=1)


def minute_text(timestamp: int) -> str:
    """Format an epoch timestamp for a UTC date-time form field."""
    utc = EPOCH + timedelta(seconds=timestamp)
    return utc.replace(tzinfo=None).isoformat(timespec="minutes")


@dataclass(frozen=True)
class Grid:
    """Describe the UTC buckets that intersect a selected period."""

    start: int
    end: int
    anchor: int
    step: int
    size: int
    scale: str


def select_grid(start: int, end: int, mode: str) -> Grid:
    """Choose the finest permitted UTC grid for the requested mode."""
    if start >= end:
        raise ValueError("Start must be earlier than end.")
    candidates = STEPS if mode == "auto" else (mode,)
    for scale in candidates:
        step = STEPS[scale]
        anchor = start // step * step
        size = (end - 1 - anchor) // step + 1
        if size <= POINT_BUDGET:
            return Grid(start, end, anchor, step, size, scale)
    raise ValueError(f"This period exceeds the {POINT_BUDGET}-point limit for {mode}.")
