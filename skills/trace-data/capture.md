# Runtime capture

A capture is the unedited output of one real run, saved next to trace.json and listed in `captures` with where and how it was made. `samples` point into it and the renderer copies the values.

Each of these runs code, signs in, or reads data on a real system: ask the user first, and use a development environment only.

A process you start inside a running container shares the host's memory with the service. Read `MemAvailable` in `/proc/meminfo` first, run one process at a time, and stop if the service stops answering.

| what | how | kind |
|---|---|---|
| browser requests and responses | Playwright `browser.newContext({recordHar: {path}})`, or the browser network panel's "Save all as HAR" | `har` |
| SQL per request | the ORM's statement hook (SQLAlchemy `event.listen(engine, "before_cursor_execute", fn)`) writing one statement per line, or the database's general log | `sql_log` |
| query plans | `EXPLAIN` on each captured statement with its captured parameters | `explain` |
| a function's input and output | a test or REPL call that dumps both as JSON | `json` |

Then set `db.basis: "explain"` with `db.explain` pointing at the plan, and add `samples` to the boxes the capture covers. A box the capture does not cover keeps "no captured sample".
