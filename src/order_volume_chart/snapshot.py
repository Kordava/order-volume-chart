"""Build a fixed SQLite snapshot and open it for read-only access."""

import csv
import os
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path
from tempfile import NamedTemporaryFile

from .timegrid import MINUTE, parse_time

CUTOFF_TEXT = "2026-01-02T00:17"
CUTOFF = parse_time(CUTOFF_TEXT, "minutes")
CSV_FIELDS = ("order_id", "ordered_at_utc")
SCHEMA = """
CREATE TABLE metadata (id INTEGER PRIMARY KEY CHECK (id = 1), cutoff INTEGER NOT NULL);
CREATE TABLE archive (ts INTEGER PRIMARY KEY, orders INTEGER NOT NULL CHECK (orders > 0));
CREATE TABLE fresh (order_id TEXT PRIMARY KEY NOT NULL, ts INTEGER NOT NULL);
CREATE INDEX fresh_ts ON fresh(ts);
"""


def _read_orders(source: Path) -> dict[str, int]:
    """Validate the entire source before splitting orders between tables."""
    orders = {}
    with source.open(encoding="utf-8", newline="") as stream:
        reader = csv.reader(stream, strict=True)
        if next(reader, None) != list(CSV_FIELDS):
            raise ValueError("CSV header must be order_id,ordered_at_utc.")
        for row in reader:
            if len(row) != 2 or not row[0].strip() or not row[1].endswith("Z"):
                raise ValueError(f"CSV line {reader.line_num} needs an order ID and UTC time.")
            order_id, timestamp = row
            if order_id in orders:
                raise ValueError(f"Duplicate order ID at CSV line {reader.line_num}: {order_id!r}.")
            try:
                orders[order_id] = parse_time(timestamp[:-1], "seconds")
            except ValueError as exc:
                raise ValueError(f"Invalid UTC time at CSV line {reader.line_num}.") from exc
    return orders


def prepare(source: Path, destination: Path) -> None:
    """Publish a complete snapshot while preserving any existing destination."""
    orders = _read_orders(source)
    archive = Counter(ts // MINUTE * MINUTE for ts in orders.values() if ts < CUTOFF)
    fresh = ((order_id, ts) for order_id, ts in orders.items() if ts >= CUTOFF)

    with NamedTemporaryFile(dir=destination.parent, prefix=".snapshot-", delete_on_close=False) as file:
        temporary = Path(file.name)
        file.close()
        with closing(sqlite3.connect(temporary, autocommit=False)) as connection, connection:
            connection.executescript(SCHEMA)
            connection.execute("INSERT INTO metadata VALUES (1, ?)", (CUTOFF,))
            connection.executemany("INSERT INTO archive VALUES (?, ?)", archive.items())
            connection.executemany("INSERT INTO fresh VALUES (?, ?)", fresh)
        os.link(temporary, destination)


def open_snapshot(path: Path) -> sqlite3.Connection:
    """Open a local SQLite file without allowing creation or writes."""
    return sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, autocommit=True)


def validate_snapshot(path: Path) -> None:
    """Check required columns and cutoff metadata before serving HTTP requests."""
    with closing(open_snapshot(path)) as connection:
        if connection.execute("SELECT id, cutoff FROM metadata").fetchall() != [(1, CUTOFF)]:
            raise ValueError(f"Snapshot must use the archive cutoff {CUTOFF_TEXT}Z.")
        connection.execute("SELECT ts, orders FROM archive LIMIT 0")
        connection.execute("SELECT order_id, ts FROM fresh LIMIT 0")
