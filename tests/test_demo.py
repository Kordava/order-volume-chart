"""Verify the installed order chart against an independent CSV count."""

import csv
import re
import select
import signal
import sqlite3
import subprocess
import unittest
import zipapp
from contextlib import closing, contextmanager
from datetime import datetime, timedelta
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlencode, urlsplit
from zipfile import ZipFile

PROJECT = Path(__file__).resolve().parents[1]
CANONICAL = PROJECT / "examples" / "orders.csv"
START = "2026-01-01T23:58"
END = "2026-01-02T00:20"


def reference(source, start, end, scale):
    """Count orders directly in each clipped UTC interval from the source CSV."""
    with source.open(encoding="utf-8", newline="") as stream:
        timestamps = [datetime.fromisoformat(row["ordered_at_utc"]).replace(tzinfo=None)
                      for row in csv.DictReader(stream)]

    start, end = datetime.fromisoformat(start), datetime.fromisoformat(end)
    left = start
    result = []
    while left < end:
        if scale == "hour":
            right = left.replace(minute=0) + timedelta(hours=1)
        else:
            right = left + timedelta(minutes=1)
        right = min(right, end)
        count = sum(left <= timestamp < right for timestamp in timestamps)
        result.append((left.isoformat(timespec="minutes"), right.isoformat(timespec="minutes"), count))
        left = right
    return result


def request(port, path="/"):
    """Read an HTTP response directly from the loopback server."""
    with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as connection:
        connection.request("GET", path)
        response = connection.getresponse()
        return response.status, response.read().decode("utf-8")


def chart_path(start=START, end=END, step="auto"):
    """Encode a browser-style chart form submission."""
    return "/?" + urlencode({"start": start, "end": end, "step": step})


class OrderChartTests(unittest.TestCase):
    """Exercise the zipped command from a separate working directory."""

    @classmethod
    def setUpClass(cls):
        """Install the executable archive and prepare the canonical snapshot."""
        workspace = cls.enterClassContext(TemporaryDirectory())
        cls.install_dir = Path(workspace) / "installed"
        cls.run_dir = Path(workspace) / "run"
        cls.install_dir.mkdir()
        cls.run_dir.mkdir()
        cls.command = cls.install_dir / "order-volume-chart.pyz"
        zipapp.create_archive(PROJECT / "src", cls.command, interpreter="/usr/bin/env python3.12",
                              main="order_volume_chart.cli:main")
        cls.snapshot = cls.run_dir / "orders #1.sqlite"
        cls.run_command("prepare", CANONICAL, cls.snapshot).check_returncode()

    @classmethod
    def run_command(cls, *args):
        """Invoke the installed command outside its source and installation directories."""
        return subprocess.run([cls.command, *args], cwd=cls.run_dir, text=True,
                              capture_output=True, timeout=5)

    @contextmanager
    def server(self, snapshot):
        """Start the installed service and stop it after each scenario."""
        with subprocess.Popen([self.command, "serve", Path(snapshot).name], cwd=self.run_dir,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as process:
            try:
                self.assertTrue(select.select([process.stdout], [], [], 5)[0], "No readiness message")
                ready = process.stdout.readline().strip()
                self.assertTrue(ready.startswith("Listening on http://127.0.0.1:"), ready)
                yield urlsplit(ready.split()[-1]).port
            finally:
                if process.poll() is None:
                    process.send_signal(signal.SIGINT)
                try:
                    process.communicate(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.communicate(timeout=3)
                    raise

    def assert_chart(self, result, source=CANONICAL, start=START, end=END, scale="minute"):
        """Compare every returned interval and the displayed total against the CSV."""
        status, page = result
        self.assertEqual(status, 200, page)
        self.assertIn(f'id="actual-step">1 {scale}</dd>', page)
        table = page.split('<table id="intervals">', 1)[1].split("</table>", 1)[0]
        rows = [
            (left, right, int(count))
            for left, right, count in re.findall(
                r'<tr><td><time datetime="([^"]+)Z">.*?</time></td>'
                r'<td><time datetime="([^"]+)Z">.*?</time></td>'
                r'<td><data value="\d+">(\d+)</data></td></tr>', table
            )
        ]
        expected = reference(source, start, end, scale)
        self.assertEqual(rows, expected)
        self.assertIn(f'id="total">{sum(row[2] for row in expected)}</dd>', page)
        return [row[2] for row in rows]

    def test_merge_across_cutoff_at_both_scales(self):
        """Keep the same four orders across the archive cutoff and both manual scales."""
        with self.server(self.snapshot) as port:
            default = request(port)
            self.assertIn('datetime="2026-01-02T00:17Z"', default[1])
            self.assertIn('<option value="auto" selected>', default[1])
            self.assert_chart(default)
            minute = self.assert_chart(request(port, chart_path(step="minute")))
            hour = self.assert_chart(request(port, chart_path(step="hour")), scale="hour")
        self.assertEqual(len(minute), 22)
        self.assertEqual([count for count in minute if count], [1, 1, 1, 1])
        self.assertEqual(hour, [1, 3])

    def test_single_source_and_empty_periods(self):
        """Read archive-only, fresh-only and empty windows with their full grid."""
        cases = (("2026-01-01T23:57", "2026-01-02T00:17", 3),
                 ("2026-01-02T00:17", "2026-01-02T00:21", 3),
                 ("2026-01-02T02:00", "2026-01-02T02:04", 0))
        with self.server(self.snapshot) as port:
            for start, end, total in cases:
                with self.subTest(start=start, end=end):
                    orders = self.assert_chart(request(port, chart_path(start, end)), start=start, end=end)
                    self.assertEqual(sum(orders), total)

    def test_minute_budget(self):
        """Use minutes for 120 points, fall back to hours for 121 and reject manual minutes."""
        with self.server(self.snapshot) as port:
            end = "2026-01-02T01:58"
            at_limit = self.assert_chart(request(port, chart_path(end=end)), end=end)
            self.assertEqual(len(at_limit), 120)
            end = "2026-01-02T01:59"
            fallback = self.assert_chart(request(port, chart_path(end=end)), end=end, scale="hour")
            self.assertEqual(fallback, [1, 4, 0])
            status, body = request(port, chart_path(end=end, step="minute"))
            self.assertEqual(status, 400)
            self.assertIn("120-point limit for minute", body)

    def test_hour_budget_counts_partial_hours(self):
        """Count 120 aligned hours and reject the equal-length window spanning 121 buckets."""
        start, end = "2026-01-01T00:00", "2026-01-06T00:00"
        shifted_start, shifted_end = "2026-01-01T00:01", "2026-01-06T00:01"
        with self.server(self.snapshot) as port:
            for step in ("hour", "auto"):
                with self.subTest(step=step):
                    counts = self.assert_chart(request(port, chart_path(start, end, step)),
                                               start=start, end=end, scale="hour")
                    self.assertEqual(len(counts), 120)
                    status, body = request(port, chart_path(shifted_start, shifted_end, step))
                    self.assertEqual(status, 400)
                    self.assertIn(f"120-point limit for {step}", body)

    def test_second_snapshot_preserves_orders_sharing_timestamps(self):
        """Count distinct order IDs at the same second on both sides of the cutoff."""
        source = self.run_dir / "different.csv"
        source.write_text("order_id,ordered_at_utc\n"
                          "epoch-1,1969-12-31T23:57:59Z\n"
                          "epoch-2,1970-01-01T00:00:00Z\n"
                          "older,2026-01-01T23:59:00Z\n"
                          "older-a,2026-01-02T00:16:59Z\nolder-b,2026-01-02T00:16:59Z\n"
                          "fresh-a,2026-01-02T00:17:00Z\nfresh-b,2026-01-02T00:17:00Z\n"
                          "fresh-c,2026-01-02T00:17:00Z\n", encoding="utf-8")
        snapshot = self.run_dir / "different.sqlite"
        self.run_command("prepare", source, snapshot).check_returncode()
        with self.server(snapshot) as port:
            minute = self.assert_chart(request(port, chart_path(step="minute")), source=source)
            hour = self.assert_chart(request(port, chart_path(step="hour")), source=source, scale="hour")
            start, end = "1969-12-31T23:57", "1970-01-01T00:01"
            epoch = self.assert_chart(request(port, chart_path(start, end, "hour")),
                                      source=source, start=start, end=end, scale="hour")
        self.assertEqual([count for count in minute if count], [1, 2, 3])
        self.assertEqual(hour, [1, 5])
        self.assertEqual(epoch, [1, 1])

    def test_snapshot_contains_separate_sources(self):
        """Keep only historical minute counters and fresh order IDs in the snapshot."""
        with ZipFile(self.command) as archive:
            self.assertFalse(any(name.endswith(".csv") for name in archive.namelist()))
        with closing(sqlite3.connect(self.snapshot)) as connection:
            self.assertEqual(connection.execute("SELECT name FROM sqlite_schema WHERE type = 'table'"
                                                " ORDER BY name").fetchall(),
                             [("archive",), ("fresh",), ("metadata",)])
            self.assertEqual(connection.execute("SELECT datetime(ts, 'unixepoch'), orders"
                                                " FROM archive ORDER BY ts").fetchall(),
                             [("2026-01-01 23:57:00", 1), ("2026-01-01 23:58:00", 1),
                              ("2026-01-02 00:16:00", 1)])
            self.assertEqual(connection.execute("SELECT order_id, datetime(ts, 'unixepoch')"
                                                " FROM fresh ORDER BY ts").fetchall(),
                             [("at-cutoff", "2026-01-02 00:17:00"),
                              ("after-cutoff", "2026-01-02 00:18:00"),
                              ("period-end", "2026-01-02 00:20:00")])

    def test_prepare_rejects_duplicate_ids_and_preserves_existing_snapshot(self):
        """Reject IDs reused across the cutoff and leave existing destinations intact."""
        duplicate = self.run_dir / "duplicate.csv"
        duplicate.write_text("order_id,ordered_at_utc\n"
                             "same,2026-01-02T00:16:59Z\nsame,2026-01-02T00:17:00Z\n", encoding="utf-8")
        failed = self.run_dir / "failed.sqlite"
        result = self.run_command("prepare", duplicate, failed)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Duplicate order ID", result.stderr)
        self.assertFalse(failed.exists())

        original = self.snapshot.read_bytes()
        result = self.run_command("prepare", CANONICAL, self.snapshot)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.snapshot.read_bytes(), original)
        self.assertEqual(list(self.run_dir.glob(".snapshot-*")), [])

    def test_invalid_queries(self):
        """Reject invalid, incomplete and ambiguous form input with HTTP 400."""
        cases = ("/?start=", "/?start=one&start=two&step=auto",
                 chart_path() + "&step=hour", chart_path(step="day"),
                 chart_path(start="2026-02-30T12:00"), chart_path(start=""),
                 chart_path(end="2026-01-02T00:20:00"), chart_path(end=START),
                 chart_path(start=END, end=START), chart_path(start="<bad>"))
        with self.server(self.snapshot) as port:
            for path in cases:
                with self.subTest(path=path):
                    status, page = request(port, path)
                    self.assertEqual(status, 400)
                    self.assertIn('role="alert"', page)
                    self.assertNotIn('<table id="intervals">', page)
                    self.assertNotIn("<bad>", page)

    def test_invalid_snapshot_and_read_failure(self):
        """Fail startup for invalid snapshots and report request-time read failures as HTTP 500."""
        missing = self.run_dir / "missing.sqlite"
        invalid = self.run_dir / "invalid.sqlite"
        invalid.write_text("This is not SQLite.", encoding="utf-8")
        wrong_cutoff = self.run_dir / "wrong-cutoff.sqlite"
        wrong_cutoff.write_bytes(self.snapshot.read_bytes())
        with closing(sqlite3.connect(wrong_cutoff)) as connection, connection:
            connection.execute("UPDATE metadata SET cutoff = 0")
        missing_table = self.run_dir / "missing-table.sqlite"
        missing_table.write_bytes(self.snapshot.read_bytes())
        with closing(sqlite3.connect(missing_table)) as connection, connection:
            connection.execute("DROP TABLE fresh")
        for path, error in ((missing, "unable to open"), (invalid, "not a database"),
                            (wrong_cutoff, "archive cutoff"), (missing_table, "no such table")):
            with self.subTest(path=path):
                result = self.run_command("serve", path)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("Listening on", result.stdout)
                self.assertIn(error, result.stderr)
        self.assertFalse(missing.exists())

        snapshot = self.run_dir / "removed.sqlite"
        snapshot.write_bytes(self.snapshot.read_bytes())
        with self.server(snapshot) as port:
            self.assert_chart(request(port))
            snapshot.unlink()
            self.assertEqual(request(port, chart_path(step="day"))[0], 400)
            self.assertEqual(request(port, chart_path(end="2026-01-02T01:59", step="minute"))[0], 400)
            status, page = request(port)
            self.assertEqual(status, 500)
            self.assertIn("Could not read the order snapshot.", page)
            self.assertFalse(snapshot.exists())
