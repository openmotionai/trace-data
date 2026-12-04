---
name: trace-data
description: Use when someone asks what happens to the data when a button is clicked, an endpoint is called or a function runs, where a value on a screen comes from, or why a flow makes redundant queries, slow scans or needless awaits, and wants it traced end to end across frontend, network, backend and database instead of read file by file.
---

# Tracing data end to end

A trace follows one entry point upstream to where its data originates and downstream until the data leaves code we own. Write it as `trace.json` (format.md); `python3 scripts/render.py trace.json` validates it and writes one self-contained HTML page of function boxes.

## Procedure

1. **Resolve the entry** (a UI action, an endpoint, or a function) to file:line. If the words match more than one place, ask which.
2. **Find the repos.** An app usually spans several repos, and a local clone is not the list. List the entry repo's GitHub org (`gh repo list <org> --limit 500`). At each hop that leaves a repo (a request, a package import, a gateway or deploy config, a trigger), search the org for the other side (`gh search code --owner <org> '<path or name>'`) and confirm it with a manifest, route table or deploy config, not a name match. Record in `notes` how each repo was found and confirmed; a hop whose other side is not found is a gap.
3. **Pin the code.** For each repo the path crosses, record ref and SHA and read from a snapshot at that SHA (`git archive <sha> | tar -x -C <dir>`), not a working tree with local changes. Give every search the snapshot's absolute path: a relative path runs wherever the shell happens to be, often the home directory. Read library behavior at the version the lockfile pins, not an install found elsewhere.
4. **List the inputs**: every value the entry reads (props, store selectors, query results, URL and route params, the clock, env and config, device state), and every condition that decides whether it can run at all (a route guard, a disabled state, an overlay over the control). Each becomes an upstream lane that ends at an origin or a gap.
5. **Walk the main path once**, coarse, to the first ending on every branch, noting each process crossing (network hop, queue, trigger, job). Past about 30 boxes, split at those crossings and give each segment to a subagent with format.md, this file, and the ids and locations of the boxes on both sides of its boundaries. Splice with `segments`.
6. **Render** until it prints 0 errors. Read every warning.
7. **Verify.** Give each section to a fresh subagent with only that section's box ids and the code, asked to refute each box at its cited line. Give one more the whole trace to hunt missing inputs, early endings, unreachable branches and negatives with no search. Apply only corrections the code confirms, re-render, and repeat until no misleading claim survives. First drafts are wrong in more than a third of their boxes.
8. **Hand over.** Write `summary` last. Give the HTML path, the summary, the top flags and every gap.

Runtime samples are optional and touch running systems: read capture.md, and ask before running anything.

## Where a path ends

- A screen that waits for the user ends its path: a `rendered` sink whose `why` names its controls. What the user does there next is a separate trace, listed in `notes`, even when it would run code this trace already covers.
- Upstream ends at an origin: user input, a DB read, a device payload, an external response, a file, env or config. A store, cache, cookie or localStorage is not an origin; trace what wrote it, back to the earlier user action (such as sign-in) if that is where it started.
- An external system ends a path only if none of our code runs inside it. Auth providers, queues, webhooks, storage events and DB triggers often call our code (a token hook, a consumer); follow it.
- Upstream holds only what feeds the entry. Side effects of upstream work (its logs, metrics, writes nothing on the path reads) belong to that work's own trace; name it in `notes`.
- A write that nothing later on the path reads (a store, a cache, browser storage) ends at a `state` sink; its `continuations_checked` names the readers you searched for.
- A wait is not an ending. An effect that bails until something loads and re-runs when it does goes right after that load in the sequence. Its edge has `await: false`, because no caller suspends on an effect, and its label names the gate.

## Concurrency

- Two calls are parallel only if both start before either is awaited, in the same tick or render pass. A component behind a loading gate (`if (isLoading) return <Skeleton/>`) mounts when the gate opens, so its requests start a round trip late: draw them after the gate.
- Work nobody waits for (a log, a metric, a cache write, a fetch whose result only re-renders) is a `parallel` with `join: "none"`. If the entry reads that result once it lands, put a branch where it reads it: the result settled (default when it usually has) or not yet.

## Evidence

- Cite the line that does the work. A comment that describes behavior is a lead to check, not evidence: comments go stale.
- Follow only branches this entry can reach. Read what the caller actually passes before following a callee's branch.
- An unresolved hop (dependency injection, dynamic dispatch, reflection, code outside the snapshots) is a `gap` listing what you tried.
- Every negative you write ("no request", "only caller", "nothing reads it") carries its search in parentheses: (grep "requestDevice" web/src: 1 caller). A negative you did not search is a gap.
- A capture is the unedited output of a real run (HAR, SQL log, EXPLAIN). It is never written by hand.

## Flags

Put each flag on the box that does the waste, with evidence lines and a severity: `n_plus_one`, `repeated_query`, `dropped_fields` (fetched, then never read before a terminal), `duplicate_transform`, `unindexed_scan` (say whether from EXPLAIN or the schema), `serial_awaits` (independent awaits run one after another).

## Red flags

| Thought | Reality |
|---|---|
| "This button's path converges with the main one" | It starts with a new click. End at the screen. |
| "Written at login, a separate entry point" | The entry reads it, so it is upstream. Trace it to the sign-in. |
| "The auth provider is outside our control" | Check its hooks first; our code may run there. |
| "They all start on mount; none waits" | Look for a loading gate above each one. |
| "No other I/O is reachable" | Name the search, or mark a gap. |
| "The click normally comes after both land" | Then the entry reads it only if it landed: a branch, not a join. |
