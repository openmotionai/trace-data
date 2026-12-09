"""Validate a trace.json and render it as one self-contained HTML file.

Usage: python3 render.py path/to/trace.json [-o out.html]
Exits 1 and prints every error when the trace breaks a rule.
"""
import argparse
import json
import os
import re
import sys

LAYERS = {"ui", "ui_state", "device", "client_cache", "api_client", "network", "gateway", "auth", "route", "service",
          "db", "cache", "serializer", "fe_transform", "render", "external", "queue", "job", "config"}
EDGE_KINDS = {"call", "network", "navigation", "event", "async_handoff", "cache_read", "render"}
ORIGIN_TYPES = {"user_input", "device", "db_read", "external_response", "file", "env", "auth_token"}
SINK_TYPES = {"rendered", "notification", "external_call", "db_write", "file_write", "device_command", "state"}
SINKS_NEEDING_CONTINUATIONS = {"db_write", "file_write", "notification", "external_call", "state"}
CONTINUATION_RESULTS = {"none", "found", "unknown"}
FLAG_TYPES = {"n_plus_one", "repeated_query", "dropped_fields", "duplicate_transform", "unindexed_scan", "serial_awaits"}
DB_ACCESS = {"cache_hit", "index", "full_scan", "unknown"}
CACHE_STATES = {"hit", "miss", "stale_revalidate", "unknown"}
SEVERITIES = {"high", "medium", "low"}
ENTRY_KINDS = {"ui_action", "endpoint", "function"}
JOINS = {"all", "race", "none"}
COST_BASIS = {"code", "library", "unknown"}
BIG_O = re.compile(r"O\(([A-Za-z0-9 +*^()/,]+)\)")
COUNT = re.compile(r"[A-Za-z0-9 +*]+")
SYMBOL_WINDOW, SYMBOL_MIN = 2, 3
SECRET_HEADERS = {"authorization", "cookie", "set-cookie", "cookies"}
SECRET_LINE = re.compile(r"(?im)^\s*(authorization|cookie|set-cookie)\s*:|\bbearer\s+[A-Za-z0-9._~+/-]{8,}")
LABEL_MAX, CASE_MAX, LABEL_WORDS = 30, 20, 5
SUMMARY_LINES, SUMMARY_MAX = 5, 120
SEQ_MAX, LEAD_WORDS = 8, 20
PLAIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9 '&+,-]*")
CAMEL = re.compile(r"[a-z][A-Z]")
CODEY = re.compile(r"[a-z][A-Z]|_|/|:\d|[(){}\[\]=<>`]|[A-Za-z]\.[A-Za-z]")

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "template.html")



def json_text(node):
    """A HAR keeps each body as JSON text; read it as JSON so pointers continue into it."""
    if isinstance(node, str) and node.lstrip()[:1] in ("{", "["):
        try:
            return json.loads(node)
        except ValueError:
            return node
    return node


def is_secret_header(node):
    return isinstance(node, dict) and "value" in node and str(node.get("name", "")).lower() in SECRET_HEADERS


def has_credentials(node):
    """True when a sample holds an auth header or cookie, which must not reach a shared page."""
    if is_secret_header(node):
        return True
    if isinstance(node, dict):
        return any((k.lower() in SECRET_HEADERS and v) or has_credentials(v) for k, v in node.items())
    if isinstance(node, list):
        return any(has_credentials(v) for v in node)
    return isinstance(node, str) and bool(SECRET_LINE.search(node))


class Checker:
    def __init__(self, trace, base_dir):
        self.trace = trace
        self.base_dir = base_dir
        self.errors = []
        self.warnings = []
        self._files = {}
        self._captures = {}

    def err(self, where, msg):
        line = f"{where}: {msg}"
        if line not in self.errors:
            self.errors.append(line)

    def check_label(self, where, text, limit=LABEL_MAX, question=False):
        """Everything the diagram shows without a click: short plain words. Code names and detail go elsewhere."""
        if not text:
            self.err(where, "missing")
            return
        body = text[:-1] if question and text.endswith("?") else text
        if len(text) > limit or len(text.split()) > LABEL_WORDS:
            self.err(where, f"too long ({len(text)} chars, {len(text.split())} words; max {limit}, {LABEL_WORDS}): {text!r}")
        if not PLAIN.fullmatch(body) or CAMEL.search(body):
            self.err(where, f"use plain words, no code names, paths or punctuation: {text!r}")

    def read_lines(self, path):
        if path not in self._files:
            with open(path, encoding="utf-8", errors="replace") as f:
                self._files[path] = f.read().split("\n")
        return self._files[path]

    def check_loc(self, where, loc):
        if not isinstance(loc, dict):
            self.err(where, "loc missing (need {repo, file, line, symbol})")
            return
        repo = self.trace.get("repos", {}).get(loc.get("repo"))
        if repo is None:
            self.err(where, f"loc repo '{loc.get('repo')}' not in repos")
            return
        root = repo.get("path", "")
        if not os.path.isdir(root):
            self.err(where, f"repo path not found, cannot verify citation: {root}")
            return
        path = os.path.join(root, loc.get("file", ""))
        if not loc.get("file") or not os.path.isfile(path):
            self.err(where, f"file not found: {loc.get('repo')}:{loc.get('file')}")
            return
        lines = self.read_lines(path)
        line = loc.get("line")
        if not isinstance(line, int) or line < 1:
            self.err(where, f"bad line {line!r}")
            return
        if line > len(lines):
            self.err(where, f"line {line} past end of {loc['file']} ({len(lines)} lines)")
            return
        symbol = loc.get("symbol")
        if not symbol:
            self.err(where, "loc.symbol missing")
            return
        if not isinstance(symbol, str) or len(symbol) < SYMBOL_MIN:
            self.err(where, f"loc.symbol {symbol!r} too short to prove the line (min {SYMBOL_MIN} chars)")
            return
        lo, hi = max(0, line - 1 - SYMBOL_WINDOW), min(len(lines), line + SYMBOL_WINDOW)
        if not any(symbol in l for l in lines[lo:hi]):
            self.err(where, f"symbol {symbol!r} not found near {loc['repo']}:{loc['file']}:{line} "
                            f"(line reads {lines[line - 1].strip()[:120]!r})")

    def box_loc(self, box):
        loc = box.get("loc")
        if isinstance(loc, dict) and "repo" not in loc:
            loc = dict(loc, repo=box.get("repo"))
        return loc

    def capture_value(self, where, ref):
        cap = self.trace.get("captures", {}).get(ref.get("capture"))
        if cap is None:
            self.err(where, f"unknown capture '{ref.get('capture')}'")
            return None
        path = os.path.join(self.base_dir, cap.get("path", ""))
        if not os.path.isfile(path):
            self.err(where, f"capture file not found: {path}")
            return None
        if "pointer" in ref:
            if not isinstance(ref["pointer"], str) or not ref["pointer"].startswith("/"):
                self.err(where, f"pointer {ref['pointer']!r} must start with /")
                return None
            if path not in self._captures:
                with open(path, encoding="utf-8") as f:
                    self._captures[path] = json.load(f)
            node = self._captures[path]
            for part in ref["pointer"].split("/")[1:]:
                part = part.replace("~1", "/").replace("~0", "~")
                node = json_text(node)
                if isinstance(node, dict) and (part.lower() in SECRET_HEADERS or is_secret_header(node)):
                    self.err(where, "sample holds credentials (Authorization or Cookie); point at a part without them")
                    return None
                if isinstance(node, list) and part.isdigit() and int(part) < len(node):
                    node = node[int(part)]
                elif isinstance(node, dict) and part in node:
                    node = node[part]
                else:
                    self.err(where, f"pointer {ref['pointer']} does not resolve in capture '{ref['capture']}'")
                    return None
            return json_text(node)
        if "lines" in ref:
            lines = self.read_lines(path)
            a, b = ref["lines"]
            if not (1 <= a <= b <= len(lines)):
                self.err(where, f"lines {ref['lines']} outside capture '{ref['capture']}' ({len(lines)} lines)")
                return None
            return "\n".join(lines[a - 1:b])
        self.err(where, "sample needs pointer or lines")
        return None

    def check_box(self, bid, box):
        w = f"box {bid}"
        for key in ("title", "layer", "edge_in"):
            if key not in box:
                self.err(w, f"{key} missing")
        self.check_label(f"{w} label", box.get("label"))
        if box.get("layer") not in LAYERS:
            self.err(w, f"layer '{box.get('layer')}' not one of {sorted(LAYERS)}")
        edge = box.get("edge_in") or {}
        if edge.get("kind") not in EDGE_KINDS:
            self.err(w, f"edge_in.kind '{edge.get('kind')}' not one of {sorted(EDGE_KINDS)}")
        if not isinstance(edge.get("await"), bool):
            self.err(w, "edge_in.await must be true or false")
        if "gap" in box:
            if not box["gap"].get("why"):
                self.err(w, "gap.why missing")
            if box.get("loc"):
                self.check_loc(w, self.box_loc(box))
        else:
            for key in ("input", "ops", "output"):
                if key not in box:
                    self.err(w, f"{key} missing")
            self.check_loc(w, self.box_loc(box))
        self.check_terminal(w, box)
        if "gap" not in box:
            self.check_cost(w, box)
        db = box.get("db")
        if db is not None:
            if db.get("access") not in DB_ACCESS:
                self.err(w, f"db.access '{db.get('access')}' not one of {sorted(DB_ACCESS)}")
            if db.get("basis") not in ("static", "explain"):
                self.err(w, "db.basis must be static or explain")
            if db.get("basis") == "explain" and not db.get("explain"):
                self.err(w, "db.basis explain needs db.explain sample ref")
            for key in ("query", "count"):
                if not db.get(key):
                    self.err(w, f"db.{key} missing")
        cache = box.get("cache")
        if cache is not None and cache.get("state") not in CACHE_STATES:
            self.err(w, f"cache.state '{cache.get('state')}' not one of {sorted(CACHE_STATES)}")
        for flag in box.get("flags", []):
            if flag.get("type") not in FLAG_TYPES:
                self.err(w, f"flag type '{flag.get('type')}' not one of {sorted(FLAG_TYPES)}")
            if flag.get("severity", "medium") not in SEVERITIES:
                self.err(w, f"flag severity '{flag.get('severity')}' not one of {sorted(SEVERITIES)}")
            lead = flag.get("lead")
            if not lead:
                self.err(w, f"flag {flag.get('type')} lead missing: one plain sentence, what it costs and how often")
            elif len(lead.split()) > LEAD_WORDS or CODEY.search(lead):
                self.err(w, f"flag {flag.get('type')} lead must be at most {LEAD_WORDS} plain words, "
                            f"no code names, paths or line numbers (those go in detail): {lead!r}")
            if not flag.get("evidence"):
                self.err(w, f"flag {flag.get('type')} needs evidence locs")
            for i, loc in enumerate(flag.get("evidence", [])):
                self.check_loc(f"{w} flag {flag.get('type')} evidence[{i}]", loc)
        resolved = {}
        for side, ref in (box.get("samples") or {}).items():
            value = self.capture_value(f"{w} samples.{side}", ref)
            if value is not None and has_credentials(value):
                self.err(f"{w} samples.{side}", "sample holds credentials (Authorization or Cookie); point at a part without them")
            elif value is not None:
                cap = self.trace["captures"][ref["capture"]]
                resolved[side] = {"value": value, "capture": ref["capture"], "environment": cap.get("environment"),
                                  "captured_at": cap.get("captured_at")}
        if db and db.get("explain"):
            value = self.capture_value(f"{w} db.explain", db["explain"])
            if value is not None:
                resolved["explain"] = {"value": value, "capture": db["explain"]["capture"]}
        if resolved:
            box["_samples"] = resolved
        if box.get("ref") and box["ref"] not in self.trace.get("boxes", {}):
            self.err(w, f"ref to unknown box '{box['ref']}'")

    def check_cost(self, w, box):
        cost = box.get("cost")
        if not isinstance(cost, dict):
            self.err(w, "cost missing: {trips, rows, cpu, memory, vars, basis}")
            return
        if cost.get("basis") not in COST_BASIS:
            self.err(w, f"cost.basis '{cost.get('basis')}' not one of {sorted(COST_BASIS)}")
        used = {}
        for field in ("trips", "rows", "cpu", "memory"):
            expr = str(cost.get(field, "")).strip()
            if field == "trips":
                ok = all(COUNT.fullmatch(p) for p in expr.split(" to ", 1))
            else:
                ok = expr == "0" or bool(BIG_O.fullmatch(expr))
            if not ok:
                shape = "a count such as 1 or 1 + k, or a range such as 0 to 2" if field == "trips" else "0 or O(...)"
                self.err(w, f"cost.{field} {expr!r} must be {shape}")
                continue
            body = BIG_O.fullmatch(expr).group(1) if expr.startswith("O(") else expr.replace(" to ", " + ", 1)
            for name in re.findall(r"[A-Za-z]+", re.sub(r"log|min", " ", body)):
                if len(name) > 1:
                    self.err(w, f"cost.{field}: use single letter variables, not {name!r}")
                else:
                    used.setdefault(name, set()).add(field)
        defined = cost.get("vars") or {}
        for name in used:
            if name not in defined:
                self.err(w, f"cost variable '{name}' not defined in cost.vars")
        for name, var in defined.items():
            if name not in used:
                self.err(w, f"cost variable '{name}' defined but not used")
            if not isinstance(var, dict) or not var.get("counts") or not var.get("cap"):
                self.err(w, f"cost variable '{name}' needs counts and cap (a file:line that limits it, or none)")
        box["_grows"] = [n for n in used if used[n] & {"trips", "rows"}]

    def check_terminal(self, w, box):
        term = box.get("terminal")
        if term is None:
            return
        end, typ = term.get("end"), term.get("type")
        allowed = ORIGIN_TYPES if end == "origin" else SINK_TYPES if end == "sink" else None
        if allowed is None:
            self.err(w, "terminal.end must be origin or sink")
            return
        if typ not in allowed:
            self.err(w, f"terminal.type '{typ}' not one of {sorted(allowed)}")
        if not term.get("why"):
            self.err(w, "terminal.why missing")
        checked = term.get("continuations_checked") or []
        if typ in SINKS_NEEDING_CONTINUATIONS and not checked:
            self.err(w, f"{typ} sink needs continuations_checked (triggers, consumers, jobs searched)")
            return
        for c in checked:
            if c.get("result") not in CONTINUATION_RESULTS or not c.get("what") or not c.get("how"):
                self.err(w, "each continuations_checked entry needs what, how, result (none|found|unknown)")
        if any(c.get("result") == "unknown" for c in checked):
            box["_unconfirmed"] = True
            self.warnings.append(f"{w}: continuation unconfirmed, rendered as a gap")

    def ends_in_sink(self, seq):
        """True when the last step of seq is a sink with no found continuation, looking into groups."""
        last = seq[-1] if seq else {}
        if "group" in last:
            return self.ends_in_sink(last["group"].get("items") or [])
        term = (self.trace.get("boxes", {}).get(last.get("box")) or {}).get("terminal") or {}
        return term.get("end") == "sink" and not any(c.get("result") == "found" for c in term.get("continuations_checked") or [])

    def walk(self, seq, where, placed):
        if not isinstance(seq, list):
            self.err(where, "sequence must be a list")
            return
        if len(seq) > SEQ_MAX:
            self.err(where, f"{len(seq)} items in one sequence (max {SEQ_MAX}): wrap runs of steps in named groups")
        for i, item in enumerate(seq):
            w = f"{where}[{i}]"
            if not isinstance(item, dict):
                self.err(w, f"item must be an object, not {item!r}")
                continue
            kinds = [k for k in ("box", "parallel", "branch", "group") if k in item]
            if len(kinds) != 1:
                self.err(w, "item must have exactly one of box, parallel, branch, group")
                continue
            if i < len(seq) - 1 and self.ends_in_sink([item]):
                what = f"'{item['box']}'" if "box" in item else f"group '{item['group'].get('label')}', which ends in a sink,"
                self.err(w, f"sink must be the last item of its sequence ({what} is followed by more items)")
            if "box" in item:
                bid = item["box"]
                if bid not in self.trace.get("boxes", {}):
                    self.err(w, f"unknown box '{bid}'")
                elif bid in placed:
                    self.err(w, f"box '{bid}' placed twice")
                placed.add(bid)
            elif "group" in item:
                grp = item["group"]
                self.check_label(f"{w} group.label", grp.get("label"))
                if len(grp.get("items") or []) < 2:
                    self.err(w, "group needs at least 2 items")
                self.walk(grp.get("items") or [], f"{w}.group", placed)
            elif "parallel" in item:
                par = item["parallel"]
                if par.get("join") not in JOINS:
                    self.err(w, f"parallel.join must be one of {sorted(JOINS)}")
                self.check_label(f"{w} parallel.label", par.get("label"))
                if par.get("at"):
                    self.check_loc(f"{w} parallel.at", par["at"])
                lanes = par.get("lanes") or []
                if len(lanes) < (1 if par.get("join") == "none" else 2):
                    self.err(w, "parallel needs at least 2 lanes (1 only for a background fork, join none)")
                for j, lane in enumerate(lanes):
                    self.walk(lane, f"{w}.lanes[{j}]", placed)
            else:
                br = item["branch"]
                self.check_loc(f"{w} branch.at", br.get("at"))
                self.check_label(f"{w} branch.label", br.get("label"), question=True)
                cases = br.get("cases") or []
                if len(cases) < 2:
                    self.err(w, "branch needs at least 2 cases")
                if sum(1 for c in cases if c.get("default")) > 1:
                    self.err(w, "branch has more than one default case")
                if cases and not any(c.get("items") for c in cases):
                    self.err(w, "branch has no steps in any case; put what it decides in notes")
                for j, case in enumerate(cases):
                    self.check_label(f"{w}.cases[{j}] when", case.get("when"), CASE_MAX)
                    self.walk(case.get("items", []), f"{w}.cases[{j}]", placed)

    def ends(self, bid):
        box = self.trace["boxes"].get(bid) or {}
        target = self.trace["boxes"].get(box.get("ref")) or {}
        return any(b.get("gap") or (b.get("terminal") or {}).get("end") == "sink" for b in (box, target))

    def end_box(self, bid, where):
        if not self.ends(bid):
            self.err(where, f"path ends at '{bid}', which is neither a sink nor a gap")

    def check_end(self, seq, where, before=None):
        """The last item of a downstream path says why the path ends: a sink or a gap.
        before checks the path leading into seq, for when seq holds only background forks."""
        if not isinstance(seq, list):
            return
        if not seq:
            if before:
                before()
            return
        last, w = seq[-1], f"{where}[{len(seq) - 1}]"

        def prev():
            self.check_end(seq[:-1], where, before)

        if "box" in last:
            self.end_box(last["box"], w)
        elif "group" in last:
            self.check_end(last["group"].get("items"), f"{w}.group", prev)
        elif "branch" in last:
            for j, case in enumerate(last["branch"].get("cases") or []):
                if not case.get("items"):
                    self.err(f"{w}.cases[{j}]", f"case '{case.get('when')}' ends the path with no sink or gap")
                else:
                    self.check_end(case["items"], f"{w}.cases[{j}]", prev)
        elif last.get("parallel", {}).get("join") == "none":
            prev()
        else:
            for j, lane in enumerate(last["parallel"].get("lanes") or []):
                self.check_end(lane, f"{w}.lanes[{j}]", prev)

    def check_forks(self, seq, where):
        """Each background lane (join none) is its own path and must end too."""
        for i, item in enumerate(seq if isinstance(seq, list) else []):
            w = f"{where}[{i}]"
            par = item.get("parallel") or {}
            for j, lane in enumerate(par.get("lanes") or []):
                if par.get("join") == "none":
                    wl = f"{w}.lanes[{j}]"
                    self.check_end(lane, wl, lambda wl=wl: self.err(wl, "background lane holds only background forks; end it at a sink or gap"))
                self.check_forks(lane, f"{w}.lanes[{j}]")
            for j, case in enumerate((item.get("branch") or {}).get("cases") or []):
                self.check_forks(case.get("items"), f"{w}.cases[{j}]")
            self.check_forks((item.get("group") or {}).get("items"), f"{w}.group")

    def run(self):
        t = self.trace
        for key in ("title", "entry", "repos", "boxes", "upstream", "downstream"):
            if key not in t:
                self.err("trace", f"{key} missing")
        if self.errors:
            return
        entry = t["entry"]
        if entry.get("kind") not in ENTRY_KINDS:
            self.err("entry", f"kind must be one of {sorted(ENTRY_KINDS)}")
        if entry.get("box") not in t["boxes"]:
            self.err("entry", f"box '{entry.get('box')}' not in boxes")
        summary = t.get("summary") or []
        if len(summary) > SUMMARY_LINES:
            self.err("summary", f"{len(summary)} lines; max {SUMMARY_LINES}")
        for i, line in enumerate(summary):
            if len(line) > SUMMARY_MAX:
                self.err(f"summary[{i}]", f"{len(line)} chars; max {SUMMARY_MAX}")
        seen = {}
        for bid, box in t["boxes"].items():
            self.check_box(bid, box)
            loc = self.box_loc(box)
            if isinstance(loc, dict) and loc.get("file"):
                key = (loc.get("repo"), loc["file"], loc.get("line"))
                if key in seen:
                    self.warnings.append(f"box {bid}: same location as box {seen[key]} ({key[0]}:{key[1]}:{key[2]}); duplicate?")
                seen.setdefault(key, bid)
        placed = {entry.get("box")}
        self.walk(t["upstream"], "upstream", placed)
        self.walk(t["downstream"], "downstream", placed)
        if not self.errors:
            self.check_end(t["downstream"], "downstream", lambda: self.end_box(entry["box"], "downstream"))
            self.check_forks(t["downstream"], "downstream")
        for bid, box in t["boxes"].items():
            box["_ends"], box["_stops"] = self.ends(bid), self.ends_in_sink([{"box": bid}])
            if bid not in placed:
                self.err(f"box {bid}", "never placed in upstream or downstream")


def expand_segments(trace, base_dir):
    """Splice each {"segment": name} item with that segment file's items and merge its boxes and repos."""
    errors = []
    loaded = {}
    for name, rel in (trace.get("segments") or {}).items():
        path = os.path.join(base_dir, rel)
        if not os.path.isfile(path):
            errors.append(f"segment {name}: file not found: {path}")
            continue
        with open(path, encoding="utf-8") as f:
            seg = json.load(f)
        for key, repo in (seg.get("repos") or {}).items():
            have = trace.setdefault("repos", {}).get(key)
            if have is None:
                trace["repos"][key] = repo
            elif (have.get("path"), have.get("sha")) != (repo.get("path"), repo.get("sha")):
                errors.append(f"segment {name}: repo '{key}' differs from the trace's (path or sha)")
        for bid, box in (seg.get("boxes") or {}).items():
            if bid in trace.setdefault("boxes", {}):
                errors.append(f"segment {name}: box '{bid}' defined twice")
                continue
            trace["boxes"][bid] = box
        loaded[name] = seg.get("items") or []

    def splice(seq):
        out = []
        for item in seq:
            if "segment" in item:
                if item["segment"] not in loaded:
                    errors.append(f"segment '{item['segment']}' unknown or already spliced")
                    continue
                out.extend(splice(loaded.pop(item["segment"])))
            elif "parallel" in item:
                item["parallel"]["lanes"] = [splice(lane) for lane in item["parallel"].get("lanes") or []]
                out.append(item)
            elif "branch" in item:
                for case in item["branch"].get("cases") or []:
                    case["items"] = splice(case.get("items") or [])
                out.append(item)
            elif "group" in item:
                item["group"]["items"] = splice(item["group"].get("items") or [])
                out.append(item)
            else:
                out.append(item)
        return out

    trace["upstream"] = splice(trace.get("upstream") or [])
    trace["downstream"] = splice(trace.get("downstream") or [])
    for name in loaded:
        errors.append(f"segment {name}: never spliced into upstream or downstream")
    return errors


def validate(trace, base_dir):
    c = Checker(trace, base_dir)
    c.run()
    return c.errors, c.warnings


def render_html(trace, base_dir):
    with open(TEMPLATE, encoding="utf-8") as f:
        template = f.read()
    data = json.dumps(trace, ensure_ascii=False).replace("</", "<\\/")
    return template.replace("/*TRACE_JSON*/null", data)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("trace")
    ap.add_argument("-o", "--out")
    args = ap.parse_args()
    base_dir = os.path.dirname(os.path.abspath(args.trace))
    with open(args.trace, encoding="utf-8") as f:
        trace = json.load(f)
    errors = expand_segments(trace, base_dir)
    warnings = []
    if not errors:
        errors, warnings = validate(trace, base_dir)
    for w in warnings:
        print("warning:", w, file=sys.stderr)
    if errors:
        for e in errors:
            print("error:", e, file=sys.stderr)
        print(f"{len(errors)} errors; nothing rendered", file=sys.stderr)
        sys.exit(1)
    out = args.out or os.path.join(base_dir, "trace.html")
    with open(out, "w", encoding="utf-8") as f:
        f.write(render_html(trace, base_dir))
    print(out)


if __name__ == "__main__":
    main()
