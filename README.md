# trace-data

Ask Claude what happens to the data when someone clicks a button, calls an endpoint or runs a function. trace-data follows it end to end, from the click through the network, the backend and the database and back to the screen. You get one page of function boxes, with the waste flagged on the box that does it.

![A trace of upvoting a post in Lemmy](assets/lemmy-upvote.png)

You stop guessing where a value comes from or why a screen is slow, and you don't have to read the flow file by file. Every box cites the file and line that does the work. Every flag says what it costs and how often.

## What you get

One self-contained HTML file. Open it in any browser, with no server and no build step.

- **Function boxes.** Each box is one step, with file:line, input shape, operations and output shape. Click a box for its detail and, when a runtime capture exists, real sample values.
- **Serial vs parallel.** Work that runs concurrently sits in side-by-side lanes. Every await is marked on its edge, and async handoffs are dashed.
- **Upstream and downstream.** Upstream, every value the entry reads is traced back to where it originates (user input, a DB read, an external response, config). Downstream, the trace runs until the data leaves code you own, and it follows triggers, hooks and consumers that run your code on the way.
- **Flags on the offending box:** N+1 queries, repeated queries, unindexed scans, dropped fields (fetched, never read), duplicate transforms, and independent awaits run one after another.
- **Cost per box.** Each box shows round trips and rows read, plus CPU and memory as big-O, with a "grows with k" chip when the cost grows with the data.
- **Gaps, not guesses.** A hop that can't be resolved statically (dependency injection, dynamic dispatch, code outside the snapshots) is drawn as a marked gap that lists what was tried.

## Examples

Two traces of open-source apps, made with this skill:

| Trace | Stack | Repos crossed | Open |
|---|---|---|---|
| Upvote a post in Lemmy | Rust, Postgres, TypeScript | lemmy-ui, lemmy-js-client, lemmy, activitypub-federation-rust | [lemmy-upvote.html](https://openmotionai.github.io/trace-data/examples/lemmy-upvote.html) |
| Mark an item played in Jellyfin | C#, EF Core, SQLite, React | jellyfin-web, jellyfin-sdk-typescript, jellyfin-apiclient-javascript, jellyfin | [jellyfin-played.html](https://openmotionai.github.io/trace-data/examples/jellyfin-played.html) |

The HTML files are also in [docs/examples](docs/examples) if you'd rather download them.

![Mark played in Jellyfin](assets/jellyfin-played.png)

## Install

In Claude Code:

```
/plugin marketplace add openmotionai/trace-data
```

```
/plugin install trace-data@trace-data
```

To install it as a personal skill instead, without the plugin system:

```bash
git clone https://github.com/openmotionai/trace-data
cp -R trace-data/skills/trace-data ~/.claude/skills/
```

Requirements: Python 3.9 or newer for the renderer (standard library only), and the `gh` CLI signed in, so the trace can search the entry repo's GitHub org.

## Usage

Ask in plain words. The skill triggers on questions like these:

```
What happens to the data when a user clicks Save on the profile page?
```

```
Trace GET /api/orders/{id} end to end and flag inefficiencies.
```

```
Where does the total on the checkout screen come from, and why does it take two seconds?
```

```
Trace the function sync_invoices: every caller, the queries inside it, and what runs in serial.
```

Name the entry as precisely as you can: a button on a screen, an HTTP route, or a function. If the words match more than one place, Claude asks which one you mean.

The output is a `trace.json` plus the rendered `trace.html`. Claude gives you the HTML path, a short summary, the top flags and every gap.

## How it works

The skill is method only. It holds no knowledge of any codebase. Each run derives everything from your request and the code.

1. **Resolve the entry** to a file and line.
2. **Find the repos.** An app usually spans several repos. At each hop that leaves a repo (a request, a package import, a gateway or deploy config, a trigger), the trace searches the entry repo's GitHub org for the other side and confirms it with a manifest or deploy config.
3. **Pin the code.** Every repo the path crosses is read from a snapshot at a recorded SHA, so the page cites the exact code it describes.
4. **List the inputs**: every value the entry reads and every condition that decides whether it can run at all. Each one becomes an upstream lane.
5. **Walk the path.** Past about 30 boxes, the path is split at process crossings and each segment goes to its own subagent.
6. **Render** until the validator prints 0 errors. The renderer rejects labels that are too long, sequences that are too deep, missing citations, symbols not found on their line, costs with undefined variables, and more.
7. **Verify.** Fresh subagents try to refute each box against its cited line, and a completeness critic hunts for missing inputs, early endings and negatives that have no search behind them. Only corrections the code confirms are applied, and this repeats until a round finds no wrong or misleading claim. Don't skip it: the Jellyfin draft had 11 wrong or misleading boxes in its first round.
8. **Hand over** the page, a summary, the top flags and the gaps.

[SKILL.md](skills/trace-data/SKILL.md) is the procedure and [format.md](skills/trace-data/format.md) is the trace format.

### Runtime capture (optional)

A static trace reads code only. With your permission, a trace can also attach real runtime evidence: a HAR of the browser run, the SQL each request ran, and `EXPLAIN` plans. Boxes then show captured sample values, and index claims come from the plan instead of the schema. Claude asks before running anything, and only against a development environment. See [capture.md](skills/trace-data/capture.md).

## What it costs

A trace is heavy. Verification sends every box to an independent skeptic, several rounds over. On the Jellyfin example (115 boxes), one verification round ran 12 subagents for about 10 minutes and used about 1.7M subagent tokens. Ask for a trace when you need the answer to be right, not for a quick look at one function.

## What it is not

- A profiler or APM. Costs are read from the code, with big-O per box, not measured latencies.
- An auto-fixer. It shows the waste and leaves the fix to you.
- A tracer inside third-party systems. It counts your round trips to them and stops at their boundary, unless they call back into your code.

## Development

```bash
cd skills/trace-data/scripts
python3 -m unittest -v test_render
```

Render a trace by hand:

```bash
python3 skills/trace-data/scripts/render.py path/to/trace.json
```

Changes to SKILL.md or format.md are behavior changes. Show the failure first (a run that gets it wrong without the change), then the fix.

## License

[MIT](LICENSE)
