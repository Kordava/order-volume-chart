"""Serve the chart form and render query results as HTML."""

from functools import partial
from html import escape
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, HTTPServer
from importlib.resources import files
from pathlib import Path
from sqlite3 import Error as SQLiteError
from string import Template
from urllib.parse import parse_qs

from .chart import Interval, build_chart
from .snapshot import CUTOFF_TEXT, validate_snapshot
from .timegrid import STEPS, minute_text, parse_time, select_grid

DEFAULTS = {"start": "2026-01-01T23:58", "end": "2026-01-02T00:20", "step": "auto"}
SCALES = {"auto": "Auto", **{scale: f"1 {scale}" for scale in STEPS}}


def _form_values(query: str) -> dict[str, str]:
    """Require one value for each field whenever the request has a query."""
    if not query:
        return DEFAULTS.copy()
    try:
        values = parse_qs(
            query, keep_blank_values=True, strict_parsing=True,
            errors="strict", max_num_fields=len(DEFAULTS),
        )
    except ValueError as exc:
        raise ValueError("Provide start, end and step exactly once.") from exc
    if values.keys() != DEFAULTS.keys() or any(len(items) != 1 for items in values.values()):
        raise ValueError("Provide start, end and step exactly once.")
    return {key: items[0] for key, items in values.items()}


def _utc_time(value: str) -> str:
    """Show a readable timestamp with a machine-readable UTC equivalent."""
    return f'<time datetime="{value}Z">{value.replace("T", " ")}</time>'


def _form_time(values: dict[str, str], field: str) -> int:
    """Explain which field needs a UTC date and minute when parsing fails."""
    try:
        return parse_time(values[field], "minutes")
    except ValueError as exc:
        raise ValueError(f"{field.title()} must be a UTC date and time (YYYY-MM-DDTHH:MM).") from exc


def _render_chart(intervals: list[Interval], scale: str) -> str:
    """Present the same interval counts as bars and an accessible table."""
    peak = max(interval.orders for interval in intervals)
    bars = []
    rows = []
    for interval in intervals:
        start, end = minute_text(interval.start), minute_text(interval.end)
        count = interval.orders
        height = count / peak * 100 if peak else 0
        bars.append(f'<span title="{start.replace("T", " ")} UTC · {count} orders"'
                    f' style="--height:{height:.4f}%"></span>')
        rows.append(f'<tr><td>{_utc_time(start)}</td><td>{_utc_time(end)}</td>'
                    f'<td><data value="{count}">{count}</data></td></tr>')

    start = _utc_time(minute_text(intervals[0].start))
    end = _utc_time(minute_text(intervals[-1].end))
    total = sum(interval.orders for interval in intervals)
    return f"""
<section class="results" aria-labelledby="results-title">
  <div class="results-header">
    <h2 id="results-title">Orders over time</h2>
    <dl><div><dt>Total orders</dt><dd id="total">{total}</dd></div>
        <div><dt>Actual step</dt><dd id="actual-step">{SCALES[scale]}</dd></div></dl>
  </div>
  <div class="plot" aria-hidden="true">
    <div class="axis"><span>{max(peak, 1)}</span><span>0</span></div>
    <div class="bars">{''.join(bars)}</div>
  </div>
  <div class="period" aria-label="Selected period"><span>{start} UTC</span><span>{end} UTC</span></div>
  <details>
    <summary>Interval counts <span>{len(intervals)} intervals</span></summary>
    <div class="table-scroll">
      <table id="intervals">
        <thead><tr><th scope="col">Start (UTC)</th><th scope="col">End (UTC)</th>
          <th scope="col">Orders</th></tr></thead>
        <tbody>{''.join(rows)}</tbody>
      </table>
    </div>
  </details>
</section>"""


class ChartHandler(BaseHTTPRequestHandler):
    """Handle chart requests against the snapshot selected at startup."""

    def __init__(self, snapshot: Path, page: Template, *args):
        """Supply the configured snapshot and page to the HTTP handler."""
        self.snapshot = snapshot
        self.page = page
        super().__init__(*args)

    def do_GET(self) -> None:
        """Render the chart or an actionable validation or read error."""
        path, _, query = self.path.partition("?")
        if path != "/":
            self.send_error(HTTPStatus.NOT_FOUND)
            return

        values = DEFAULTS
        try:
            values = _form_values(query)
            mode = values["step"]
            if mode not in SCALES:
                raise ValueError("Choose Auto, 1 minute or 1 hour.")
            start = _form_time(values, "start")
            end = _form_time(values, "end")
            grid = select_grid(start, end, mode)
        except ValueError as exc:
            self._respond(HTTPStatus.BAD_REQUEST, values, str(exc))
            return

        try:
            intervals = build_chart(self.snapshot, grid)
        except SQLiteError as exc:
            self.log_error("Cannot read the snapshot: %s", exc)
            self._respond(HTTPStatus.INTERNAL_SERVER_ERROR, values,
                          "Could not read the order snapshot.")
            return
        self._respond(HTTPStatus.OK, values, chart=_render_chart(intervals, grid.scale))

    def _respond(self, status: HTTPStatus, values: dict[str, str],
                 error: str = "", chart: str = "") -> None:
        """Send the page with escaped form values and an optional result."""
        options = []
        for value, label in SCALES.items():
            selected = " selected" if value == values["step"] else ""
            options.append(f'<option value="{value}"{selected}>{label}</option>')
        body = self.page.substitute(
            start=escape(values["start"], quote=True), end=escape(values["end"], quote=True),
            cutoff=_utc_time(CUTOFF_TEXT), options="".join(options), chart=chart,
            error=f'<p class="error" role="alert">{escape(error)}</p>' if error else "",
        ).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def serve(snapshot: Path) -> None:
    """Validate the snapshot and serve the browser demo on loopback."""
    validate_snapshot(snapshot)
    page = Template(files(__package__).joinpath("page.html").read_text(encoding="utf-8"))
    handler = partial(ChartHandler, snapshot, page)
    with HTTPServer(("127.0.0.1", 0), handler) as server:
        host, port = server.server_address
        print(f"Listening on http://{host}:{port}", flush=True)
        server.serve_forever()
