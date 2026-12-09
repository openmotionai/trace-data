# trace.json format (v1)

One JSON file describes one trace. `render.py` validates it and turns it into a self-contained HTML diagram.

The diagram shows only labels: plain words, at most 5 words and 30 characters (20 for a branch case), no code names or paths, and no punctuation but a comma. A label says what happens to the data ("Find user by Cognito id", "Cache prescription", "POST login"), not what the code is called. Every other field opens on hover or click.

## Top level

| key | value |
|---|---|
| `title` | short name of the trace |
| `entry` | `{kind: "ui_action" \| "endpoint" \| "function", text: "<the user's words>", box: "<box id>"}` |
| `repos` | `{<key>: {name, path, ref, sha, url, client}}`. `path` is the local checkout or snapshot the citations were read from. `url` is the web base (e.g. `https://github.com/org/repo`) used for links. `client: true` when the repo's code runs in the user's browser or app, so its auth and route steps are drawn as frontend. |
| `captures` | `{<id>: {path, kind, environment, captured_at, how}}`. `kind` is `har`, `json`, `sql_log`, `explain` or `text`. `path` is relative to trace.json. Empty for a static trace. |
| `boxes` | `{<box id>: Box}` |
| `upstream` | Sequence in execution order, ending at the item that feeds the entry box. Mark where data enters with origin terminals (a DB read in the middle of a request round trip is an origin). |
| `downstream` | Sequence: the first item runs right after the entry box |
| `segments` | optional `{<name>: "relative/path.json"}`. Each segment file holds `{segment, repos, boxes, items}`; an item `{"segment": "<name>"}` anywhere in upstream or downstream is replaced by that file's items. Each segment is spliced once; box ids must be unique across all files. |
| `summary` | optional, at most 5 lines of at most 120 characters: what the entry does, what it consumes, the main costs, the worst flags, what is unresolved |
| `notes` | list of strings: scope decisions, follow-up traces to run, open questions |

## Sequence

An array of at most 8 items, top to bottom, in execution and data order. Put longer runs in named groups: the page opens on a few named blocks, and each one opens on click.

- `{"box": "<id>"}`
- `{"group": {"label": "Fetch prescription", "items": Sequence}}`: a phase, at least 2 items that serve one purpose, named for that purpose in plain words. Groups nest. A group adds no ordering or concurrency: its items run in sequence like any others.
- `{"parallel": {"label": "Page-load inputs", "detail": "...", "at": Loc, "join": "all" | "race" | "none", "lanes": [Sequence, ...]}}`: lanes run concurrently. `detail` (optional) holds anything longer than the label. `join: "none"` means fire-and-forget: lanes do not rejoin, and one lane is allowed (a background task forked off while the path below continues).
- `{"branch": {"label": "Player connected?", "detail": "...", "at": Loc, "cases": [{"when": "connected", "detail": "playerState === 'connected'", "default": true, "items": Sequence}, ...]}}`: exactly one case runs. The label is the question and each `when` its short answer; the exact condition goes in the case's `detail`. A case whose last item is a sink box ends there; any other case continues to the item after the branch. Mark the case a typical run takes `"default": true` (at most one); the page opens on it. At least one case has steps; a decision that changes nothing on the path goes in `notes`.

A sink ends its path: it must be the last item of its sequence, unless one of its `continuations_checked` has result `found`, in which case the continuation's boxes follow it. A write that happens while the path goes on (a cache or storage write mid-flow) goes in a one-lane `parallel` with `join: "none"`. Every downstream path ends at a sink or a gap box: the last item of `downstream`, of each `join: "none"` lane, and of each case of a branch that ends a path (an empty case there is an error).

## Box

| key | required | value |
|---|---|---|
| `label` | yes | what the step does to the data, in plain words (see the top of this file). The box shows nothing else until hovered or clicked. |
| `title` | yes | the code's name for it, usually the function or symbol |
| `layer` | yes | `ui`, `ui_state`, `device`, `client_cache`, `api_client`, `network`, `gateway`, `auth`, `route`, `service`, `db`, `cache`, `serializer`, `fe_transform`, `render`, `external`, `queue`, `job`, `config` |
| `repo` | yes, unless `gap` or code-less `external` | key into `repos` |
| `loc` | yes, unless `gap` | `{file, line, symbol}`. `file` is relative to the repo root. `symbol` is an exact substring of at least 3 characters that appears on `line` (checked within +/-2 lines). |
| `edge_in` | yes | `{kind, await, label}`: how control and data reach this box from the previous item. `kind`: `call`, `network`, `navigation`, `event`, `async_handoff`, `cache_read`, `render`. `await: true` means the caller waits on asynchronous work or a round trip until this box finishes: an awaited promise or coroutine, a network or database call, a blocking call into another process. A plain synchronous in-memory call is `await: false` with kind `call`; an async call whose promise the caller does not await is `async_handoff` with `await: false`. The diagram marks only real waits. |
| `input` | yes | `{type, fields: [..]}`: the shape coming in |
| `ops` | yes | list of one-line operations performed on the data |
| `output` | yes | `{type, fields: [..]}`: the shape going out |
| `cost` | yes, unless `gap` | how this box's own cost grows with the data: `{trips, rows, cpu, memory, vars, basis}`. Charge each piece of work to the one box that does it: count library calls this box makes that are not drawn as their own boxes (an ORM query, a JSON parse, a re-render), and leave out work the trace draws in another box (a body this box receives but a later box reads and parses belongs to that later box). Count every repeat inside the box: loops, retries, and what each attempt reads. `trips`: every round trip this box makes to a network service or database, as a count (`0`, `1`, `1 + k`), or a range when the box's cases differ (`0 to 1`), including any the driver adds, such as a connection check before the statement. Opening a new connection is one trip, whatever handshakes it takes (DNS, TCP, TLS, auth). `rows`: rows the database reads for it, judged from the declared indexes: `0` with no query, `O(1)` when an index finds a fixed number of rows, the matching rows for an index range (`O(a)`), the whole table for a scan (`O(U)`). Index depth is not rows. `rows`, `cpu` and `memory` are upper bounds: give the worst case as one big-O, never a range. `cpu`: big-O of its CPU work. `memory`: big-O of the memory it holds beyond its input. Write `O(1)` when nothing grows. Do not model the inside of systems we do not own; count only our round trips to them. A size gets a variable only when real input can make it grow; a size fixed by the code, the schema or a token format is part of `O(1)`. For every string or list that feeds the box, look up its cap (column length, validation, LIMIT, page size) before deciding. `vars`: `{<letter>: {counts, cap}}`, one letter per variable, each used at least once: `counts` says what it counts in plain words, `cap` is the file:line that limits it (a LIMIT, page size or validation) or `none`. `basis`: `code` (read in the snapshots), `library` (rests on library behavior not read) or `unknown`. A box whose trips or rows grow shows "grows with k" on its face. |
| `db` | db boxes | `{query, tables: [..], access: "cache_hit" \| "index" \| "full_scan" \| "unknown", index, basis: "static" \| "explain", explain: SampleRef, count}`. `count` says how many times it runs per trace, e.g. `"1"` or `"N: once per phase"`. |
| `cache` | cache reads | `{layer, key, state: "hit" \| "miss" \| "stale_revalidate" \| "unknown", basis}` |
| `terminal` | origin or sink boxes | `{end: "origin" \| "sink", type, why, continuations_checked: [{what, how, result: "none" \| "found" \| "unknown"}]}`. Origin types: `user_input`, `device`, `db_read`, `external_response`, `file`, `env`, `auth_token`. Sink types: `rendered`, `notification`, `external_call`, `db_write`, `file_write`, `device_command`, `state` (a store, cache or browser-storage write that nothing later on this path reads). `continuations_checked` is required for `db_write`, `file_write`, `notification`, `external_call`, `state`; for `state` it lists the readers searched. |
| `gap` | gap boxes | `{why, tried: [..]}`: an unresolved hop. Never guess the next box. |
| `flags` | no | `[{type, severity, lead, detail, evidence: [Loc, ..]}]`. `lead` is the one line a click shows: at most 20 plain words saying what it costs and how often ("Every orders load sorts all of the customer's rows before the limit"), with no code names, paths or line numbers; those go in `detail`. `type`: `n_plus_one`, `repeated_query`, `dropped_fields`, `duplicate_transform`, `unindexed_scan`, `serial_awaits`. `severity`: `high` (every run on a hot path, grows with data or adds work to every page load), `medium` (real per-request cost that stays bounded, the default), `low` (minor, rare path, or deliberate). |
| `samples` | no | `{input: SampleRef, output: SampleRef}`. `SampleRef` is `{capture, pointer}` (JSON pointer into a json/har capture, starting with `/`; it continues into a body stored as JSON text, such as a HAR's `content.text`) or `{capture, lines: [start, end]}` (text capture). The renderer pulls the value from the capture; never type a value by hand. A sample must not hold or pass through an Authorization header, a cookie or a bearer token: the page is shared, so the renderer rejects it. |
| `ref` | no | id of an earlier box this one reuses (e.g. a cache the earlier box filled) |
| `notes` | no | string |

`Loc` = `{repo, file, line, symbol}`.
