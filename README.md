# query-profiler

A DB-API query measurement primitive that separates execute time from result
fetch time. Observations retain only the statement kind and numeric metrics;
SQL text and parameter values are deliberately excluded.
Directly constructed observations are validated too: durations and row counts
must be non-negative integers, and returned rows require a fetch phase. This
prevents malformed inputs from producing misleading summaries.

The statement kind is the first SQL keyword after leading `--` and `/* ... */`
comments. A common table expression is therefore labeled `WITH`; this is a
lightweight label, not a full SQL parser. Comment-only or unterminated leading
comments are rejected before a cursor is opened.

```python
from query_profiler import profile_query

observation, rows = profile_query(connection, "SELECT * FROM events WHERE id = ?", (42,))
```

Multiple observations can be summarized by statement kind without storing SQL
text or parameter values:

```python
from query_profiler import summarize_observations

for summary in summarize_observations(observations):
    print(summary.statement_kind, summary.execute_median_ns)
```

The summary keeps separate counts for fetch and affected-row metrics because
those values are not available for every kind of statement. Totals describe
only the observations supplied by the caller; they are not database-wide
telemetry.

Execute, fetch, and combined client timings include both median and
nearest-rank p95 values. Fetch p95 is `None` for statement kinds without a
fetch phase. Tail summaries are descriptive, especially for small samples;
they do not establish a latency objective or explain whether variation came
from the database, network, driver, or client scheduling.

Each observation also exposes `client_elapsed_ns`, the sum of its measured
execute and fetch phases. Summaries report the total and median of that value.
This is client-observed time, not server execution time, and it excludes work
outside the two measured phases.

Fetch observations and statement summaries also report nanoseconds per returned
row. The value is `None` for empty results rather than dividing by zero. It
includes driver, transfer, conversion, and fixed fetch overhead, so it is a
client-side diagnostic ratio—not a database server's row-processing cost.
The median per-fetch row-normalized value gives each nonempty fetch equal
weight. Inspect it beside the aggregate ratio: different result sizes can
make the two disagree, and neither isolates database execution time.

`rows_returned_median_per_fetch` describes the typical result size among
observations that fetched rows, including empty results. It is `None` when no
fetch phase occurred. Result size can explain timing shifts without identifying
their cause.

Write observations and summaries report execute nanoseconds per affected row
when the driver supplies a positive affected-row count. Summary values divide
the execute time of observations with known counts by their total affected
rows. The value is `None` when no rows were affected, and it includes client,
driver, network, and fixed statement overhead rather than measuring server-only
row-update cost.

For queries that return a result set, driver `rowcount` can mean rows produced;
the profiler leaves `rows_affected` unset for those observations.
It also leaves the value unset when a driver reports an unknown or unavailable
row count, including `-1` or `None`.
Boolean driver values are also ignored rather than treating `True` as one
affected row.

Summaries report `fetch_share_of_client_elapsed` when fetch observations and a
positive combined client duration are available. This divides total measured
fetch time by total execute-plus-fetch time for that statement kind. It helps
locate client-side phase balance, but it does not separate server execution,
network transfer, driver conversion, or scheduling overhead.

Run the tests with `PYTHONPATH=src python3 -m unittest discover -s tests`.

Client-side timings include driver and local scheduling overhead. They do not
replace database-native execution plans or server-side telemetry, and the
helper never commits a transaction on the caller's behalf.
Database cursors are closed on both successful and failed executions so a
measurement cannot quietly exhaust driver resources.
