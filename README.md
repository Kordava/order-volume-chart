# Order Volume Chart

This local browser demo lets analysts compare order counts by minute or hour
across a fixed archive cutoff. It uses synthetic orders, archived minute
counters, and fresh individual orders stored in SQLite.

For `2026-01-01 23:58` to `2026-01-02 00:20` UTC, the archive ends at `00:17`.
The chart shows **4 orders** at either scale:

| Step | Visible result |
| --- | --- |
| 1 minute | 22 intervals, with one order each at `23:58`, `00:16`, `00:17`, and `00:18` |
| 1 hour | 1 order in `23:58–00:00` and 3 in `00:00–00:20` |

[Run and verify the demo](#run-and-verify-the-demo).

## Run and verify the demo

Use CPython 3.12.x, a browser, a POSIX shell and a local filesystem that supports
hard links. The demo and tests were verified on Linux with CPython 3.12.3 and
SQLite 3.45.1. The browser check used Chrome 158.0.8127.107. The optional HTTP
check uses curl, verified with 8.5.0. Python runtime dependencies are provided by
the standard library.

From the project root, build the executable zipapp and prepare a snapshot:

```sh
python3.12 --version
demo_dir="$(mktemp -d)"
mkdir "$demo_dir/install" "$demo_dir/run"
python3.12 -m zipapp src -m order_volume_chart.cli:main -p '/usr/bin/env python3.12' \
  -o "$demo_dir/install/order-volume-chart.pyz"
"$demo_dir/install/order-volume-chart.pyz" prepare examples/orders.csv "$demo_dir/run/orders.sqlite"
```

`prepare` expects UTF-8 CSV with the header `order_id,ordered_at_utc`, unique
order IDs and timestamps such as `2026-01-02T00:17:00Z`. It needs an existing,
writable destination directory and a new filename. Reusing an existing filename
preserves the original snapshot.

From the same terminal, run the installed command outside the source checkout:

```sh
(cd "$demo_dir/run" && ../install/order-volume-chart.pyz serve orders.sqlite)
```

Wait for `Listening on http://127.0.0.1:PORT`, where `PORT` is the assigned
local port. Open that address. The first page uses **Auto** and shows **1 minute**,
**4** total orders and an archive cutoff of **2026-01-02 00:17 UTC**. Open
**Interval counts** and find the four nonzero rows shown above. Choose **1 hour**
and click **Update chart**. The two rows should have counts **1** and **3** and
the total should still be **4**. Press **Ctrl+C** in the server terminal to stop.

While the server runs, you can also check the installed HTTP entry point from a
second terminal. Paste the printed address at the prompt:

```sh
printf 'Demo address: '
IFS= read -r demo_url
curl --noproxy '*' -fsS --max-time 5 --get \
  --data-urlencode 'start=2026-01-01T23:58' \
  --data-urlencode 'end=2026-01-02T00:20' \
  --data-urlencode 'step=hour' "$demo_url/" |
  python3.12 -c 'import re, sys
page = sys.stdin.read()
assert re.findall(r"<data value=\"(\d+)\">", page) == ["1", "3"]
assert "id=\"total\">4</dd>" in page
print("Hourly counts: 1, 3. Total: 4.")'
```

All period boundaries are UTC minutes, and each end is exclusive. The chart
counts every UTC bucket that intersects the period, including empty buckets and
partial hours. The point budget is **120**. Auto tries minutes first, then hours.
If the selected scale exceeds the budget, the form explains the limit.

## How the archive cutoff preserves counts

The [snapshot builder](src/order_volume_chart/snapshot.py#L44) materializes orders
before `2026-01-02T00:17Z` as minute counters and keeps each order from the cutoff
onward by ID. The [chart builder](src/order_volume_chart/chart.py#L29) uses the
cutoff to split each request into two disjoint ranges. An hour can contain both
kinds of data. Assigning that whole hour to a single source would lose orders.
Grouping both ranges by the same UTC bucket lets the chart add their contributions
and count an order at the cutoff once. This holds for the fixed, prepared snapshot
and UTC minute boundaries, so no request can split an archived minute.

The [cutoff test](tests/test_demo.py#L121) compares each interval and the total
against a direct count from the original CSV. The running service receives the
snapshot alone. The tests also prepare a second snapshot with different counts
and multiple orders at the same second.

## Run the tests

From the project root, run the full suite. It builds and invokes the executable
archive in temporary directories and needs permission to bind a local loopback
port. The independent CSV comparison runs as part of this suite.

```sh
python3.12 -B -m unittest discover -s tests -v
```
