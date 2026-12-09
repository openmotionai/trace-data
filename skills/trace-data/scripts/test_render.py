import copy
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import render  # noqa: E402

SRC = """export function load(id: string) {
  const res = await fetch(`/api/items/${id}`);
  return res.json();
}
"""


def base_trace(root):
    return {
        "title": "t",
        "entry": {"kind": "function", "text": "load", "box": "e"},
        "repos": {"web": {"name": "web", "path": os.path.join(root, "repo"), "ref": "main", "sha": "abc", "url": "https://example.com/web"}},
        "captures": {"c1": {"path": "cap.json", "kind": "json", "environment": "dev", "captured_at": "2026-12-02", "how": "test"}},
        "boxes": {
            "e": box("load", 1, "export function load"),
            "f": sink(box("fetch", 2, "await fetch")),
        },
        "upstream": [],
        "downstream": [{"box": "f"}],
        "notes": [],
    }


def box(title, line, symbol):
    return {
        "title": title, "label": title, "layer": "api_client", "repo": "web",
        "loc": {"file": "src/a.ts", "line": line, "symbol": symbol},
        "edge_in": {"kind": "call", "await": False},
        "input": {"type": "string", "fields": []}, "ops": ["x"], "output": {"type": "Item", "fields": ["id"]},
        "cost": {"trips": "0", "rows": "0", "cpu": "O(1)", "memory": "O(1)", "vars": {}, "basis": "code"},
    }


def sink(b, typ="rendered"):
    b["terminal"] = {"end": "sink", "type": typ, "why": "shown"}
    return b


class RenderTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.dir, "repo", "src"))
        with open(os.path.join(self.dir, "repo", "src", "a.ts"), "w") as f:
            f.write(SRC)
        with open(os.path.join(self.dir, "cap.json"), "w") as f:
            json.dump({"items": [{"id": 7, "name": "seven"}]}, f)
        self.trace = base_trace(self.dir)

    def errors(self, trace):
        return render.validate(trace, self.dir)[0]

    def assert_error(self, trace, needle):
        errs = self.errors(trace)
        self.assertTrue(any(needle in e for e in errs), f"expected '{needle}' in {errs}")

    def test_valid_trace_renders_self_contained_html(self):
        self.trace["boxes"]["f"]["samples"] = {"output": {"capture": "c1", "pointer": "/items/0"}}
        self.assertEqual(self.errors(self.trace), [])
        html = render.render_html(self.trace, self.dir)
        self.assertIn('"seven"', html)
        self.assertNotIn("/*TRACE_JSON*/", html)
        self.assertNotIn("<script src", html)

    def test_symbol_must_appear_near_cited_line(self):
        self.trace["boxes"]["f"]["loc"]["symbol"] = "axios.get"
        self.assert_error(self.trace, "not found near")

    def test_line_must_exist(self):
        self.trace["boxes"]["f"]["loc"]["line"] = 99
        self.assert_error(self.trace, "past end")

    def test_missing_file_is_an_error(self):
        self.trace["boxes"]["f"]["loc"]["file"] = "src/nope.ts"
        self.assert_error(self.trace, "file not found")

    def test_non_gap_box_needs_loc(self):
        del self.trace["boxes"]["f"]["loc"]
        self.assert_error(self.trace, "loc")

    def test_gap_needs_why_but_no_loc(self):
        self.trace["boxes"]["f"] = {"title": "?", "label": "Unknown next step", "layer": "service", "edge_in": {"kind": "call", "await": False}, "gap": {"tried": []}}
        self.assert_error(self.trace, "gap.why")
        self.trace["boxes"]["f"]["gap"]["why"] = "dynamic dispatch"
        self.assertEqual(self.errors(self.trace), [])

    def test_write_sink_needs_continuations_checked(self):
        self.trace["boxes"]["f"]["terminal"] = {"end": "sink", "type": "db_write", "why": "row written"}
        self.assert_error(self.trace, "continuations_checked")

    def test_unknown_continuation_marks_box_unconfirmed(self):
        self.trace["boxes"]["f"]["terminal"] = {"end": "sink", "type": "db_write", "why": "row written",
                                                "continuations_checked": [{"what": "triggers", "how": "grep", "result": "unknown"}]}
        errs, warns = render.validate(self.trace, self.dir)
        self.assertEqual(errs, [])
        self.assertTrue(self.trace["boxes"]["f"]["_unconfirmed"])
        self.assertTrue(warns)

    def test_unknown_continuation_on_any_sink_marks_box_unconfirmed(self):
        self.trace["boxes"]["f"]["terminal"] = {"end": "sink", "type": "device_command", "why": "sent to the device",
                                                "continuations_checked": [{"what": "device reply", "how": "grep", "result": "unknown"}]}
        errs, _ = render.validate(self.trace, self.dir)
        self.assertEqual(errs, [])
        self.assertTrue(self.trace["boxes"]["f"].get("_unconfirmed"))

    def test_sample_must_resolve_in_capture(self):
        self.trace["boxes"]["f"]["samples"] = {"output": {"capture": "c1", "pointer": "/items/5"}}
        self.assert_error(self.trace, "does not resolve")
        self.trace["boxes"]["f"]["samples"] = {"output": {"capture": "zz", "pointer": "/items/0"}}
        self.assert_error(self.trace, "unknown capture")

    def test_pointer_reads_json_text_as_json(self):
        body = json.dumps({"rows": [{"id": 1}, {"id": 2}]})
        with open(os.path.join(self.dir, "run.har"), "w") as f:
            json.dump({"log": {"entries": [{"response": {"content": {"text": body}}}]}}, f)
        self.trace["captures"]["h"] = {"path": "run.har", "kind": "har", "environment": "dev", "captured_at": "x", "how": "y"}
        self.trace["boxes"]["f"]["samples"] = {
            "input": {"capture": "h", "pointer": "/log/entries/0/response/content/text"},
            "output": {"capture": "h", "pointer": "/log/entries/0/response/content/text/rows/1"},
        }
        self.assertEqual(self.errors(self.trace), [])
        samples = self.trace["boxes"]["f"]["_samples"]
        self.assertEqual(samples["input"]["value"], {"rows": [{"id": 1}, {"id": 2}]})
        self.assertEqual(samples["output"]["value"], {"id": 2})

    def test_text_capture_lines(self):
        with open(os.path.join(self.dir, "sql.log"), "w") as f:
            f.write("SELECT 1\nSELECT 2\n")
        self.trace["captures"]["s"] = {"path": "sql.log", "kind": "sql_log", "environment": "dev", "captured_at": "x", "how": "y"}
        self.trace["boxes"]["f"]["samples"] = {"output": {"capture": "s", "lines": [2, 2]}}
        self.assertEqual(self.errors(self.trace), [])
        self.assertEqual(self.trace["boxes"]["f"]["_samples"]["output"]["value"], "SELECT 2")
        self.trace["boxes"]["f"]["samples"] = {"output": {"capture": "s", "lines": [2, 9]}}
        self.assert_error(self.trace, "lines")

    def test_enums_are_checked(self):
        t = copy.deepcopy(self.trace)
        t["boxes"]["f"]["layer"] = "middleware"
        self.assert_error(t, "layer")
        t = copy.deepcopy(self.trace)
        t["boxes"]["f"]["edge_in"]["kind"] = "teleport"
        self.assert_error(t, "edge_in.kind")
        t = copy.deepcopy(self.trace)
        t["boxes"]["f"]["flags"] = [{"type": "slow", "detail": "d", "evidence": [{"repo": "web", "file": "src/a.ts", "line": 2, "symbol": "fetch"}]}]
        self.assert_error(t, "flag type")

    def test_flag_severity_and_default_case_are_checked(self):
        ev = [{"repo": "web", "file": "src/a.ts", "line": 2, "symbol": "fetch"}]
        self.trace["boxes"]["f"]["flags"] = [{"type": "serial_awaits", "severity": "urgent", "detail": "d", "evidence": ev}]
        self.assert_error(self.trace, "severity")
        self.trace["boxes"]["f"]["flags"][0]["severity"] = "high"
        self.trace["boxes"]["g"] = box("json", 3, "return res.json()")
        at = {"repo": "web", "file": "src/a.ts", "line": 2, "symbol": "fetch"}
        self.trace["downstream"] = [{"branch": {"label": "b", "at": at, "cases": [
            {"when": "x", "default": True, "items": [{"box": "f"}]}, {"when": "y", "default": True, "items": [{"box": "g"}]}]}}]
        self.assert_error(self.trace, "default")

    def test_sink_ends_its_sequence(self):
        self.trace["boxes"]["f"]["terminal"] = {"end": "sink", "type": "rendered", "why": "dialog waits for the user"}
        self.trace["boxes"]["g"] = sink(box("json", 3, "return res.json()"))
        self.trace["downstream"] = [{"box": "f"}, {"box": "g"}]
        self.assert_error(self.trace, "sink must be the last item")
        at = {"repo": "web", "file": "src/a.ts", "line": 2, "symbol": "fetch"}
        self.trace["downstream"] = [{"branch": {"label": "b", "at": at, "cases": [
            {"when": "x", "items": [{"box": "f"}]}, {"when": "y", "items": []}]}}, {"box": "g"}]
        self.assertEqual(self.errors(self.trace), [])
        self.trace["boxes"]["f"]["terminal"] = {"end": "sink", "type": "db_write", "why": "row written",
                                                "continuations_checked": [{"what": "triggers", "how": "grep", "result": "found"}]}
        self.trace["downstream"] = [{"box": "f"}, {"box": "g"}]
        self.assertEqual(self.errors(self.trace), [])

    def test_flag_needs_valid_evidence(self):
        self.trace["boxes"]["f"]["flags"] = [{"type": "serial_awaits", "detail": "d", "evidence": []}]
        self.assert_error(self.trace, "evidence")

    def test_every_box_placed_exactly_once(self):
        self.trace["boxes"]["g"] = box("orphan", 3, "return res.json()")
        self.assert_error(self.trace, "never placed")
        del self.trace["boxes"]["g"]
        self.trace["downstream"].append({"box": "f"})
        self.assert_error(self.trace, "placed twice")
        self.trace["downstream"] = [{"box": "missing"}]
        self.assert_error(self.trace, "unknown box")

    def test_downstream_paths_end_at_a_sink_or_gap(self):
        del self.trace["boxes"]["f"]["terminal"]
        self.assert_error(self.trace, "path ends at 'f'")
        sink(self.trace["boxes"]["f"])
        self.trace["boxes"]["g"] = box("json", 3, "return res.json()")
        self.trace["downstream"] = [{"parallel": {"label": "bg", "join": "none", "lanes": [[{"box": "g"}]]}}, {"box": "f"}]
        self.assert_error(self.trace, "path ends at 'g'")
        self.trace["boxes"]["g"]["terminal"] = {"end": "sink", "type": "state", "why": "kept for the summary screen"}
        self.assert_error(self.trace, "continuations_checked")
        self.trace["boxes"]["g"]["terminal"]["continuations_checked"] = [
            {"what": "readers of the store", "how": "grep useSummary src: 1 reader, summary.tsx", "result": "none"}]
        self.assertEqual(self.errors(self.trace), [])
        fork = self.trace["downstream"].pop(0)
        del self.trace["boxes"]["g"]["terminal"]
        at = {"repo": "web", "file": "src/a.ts", "line": 2, "symbol": "fetch"}
        self.trace["downstream"] = [{"branch": {"label": "b", "at": at, "cases": [
            {"when": "x", "items": [fork]}, {"when": "y", "items": []}]}}, {"box": "f"}]
        self.assert_error(self.trace, "path ends at 'g'")
        sink(self.trace["boxes"]["g"], "rendered")
        self.trace["boxes"]["h"] = box("json", 3, "return res.json()")
        at = {"repo": "web", "file": "src/a.ts", "line": 2, "symbol": "fetch"}
        self.trace["downstream"] = [{"box": "h"}, {"branch": {"label": "b", "at": at, "cases": [
            {"when": "x", "items": [{"box": "f"}]}, {"when": "y", "items": [{"box": "g"}]}]}}]
        self.assertEqual(self.errors(self.trace), [])
        self.trace["downstream"][1]["branch"]["cases"][1]["items"] = []
        del self.trace["boxes"]["g"]
        self.assert_error(self.trace, "case 'y'")
        self.trace["boxes"]["h"]["gap"] = {"why": "dynamic dispatch", "tried": ["grep"]}
        self.trace["downstream"] = [{"parallel": {"label": "p", "join": "all", "lanes": [[{"box": "f"}], [{"box": "h"}]]}}]
        self.assertEqual(self.errors(self.trace), [])

    def write_segment(self, name, boxes, items):
        with open(os.path.join(self.dir, f"{name}.json"), "w") as f:
            json.dump({"segment": name, "boxes": boxes, "items": items}, f)
        self.trace.setdefault("segments", {})[name] = f"{name}.json"

    def test_cost_names_and_bounds_every_variable(self):
        cost = {"trips": "1 + k", "rows": "O(k log U)", "cpu": "O(a)", "memory": "O(a)", "basis": "code",
                "vars": {"k": {"counts": "providers", "cap": "none"}, "U": {"counts": "users", "cap": "none"},
                         "a": {"counts": "activities", "cap": "src/a.ts:2"}}}
        self.trace["boxes"]["f"]["cost"] = cost
        self.assertEqual(self.errors(self.trace), [])
        self.assertEqual(self.trace["boxes"]["f"]["_grows"], ["k", "U"])
        for field, value, needle in (("cpu", "O(a*m)", "'m' not defined"), ("cpu", "O(items)", "single letter"),
                                     ("memory", "a", "O(...)"), ("trips", "O(1)", "count")):
            t = copy.deepcopy(self.trace)
            t["boxes"]["f"]["cost"][field] = value
            self.assert_error(t, needle)
        t = copy.deepcopy(self.trace)
        t["boxes"]["f"]["cost"]["vars"]["z"] = {"counts": "nothing", "cap": "none"}
        self.assert_error(t, "'z' defined but not used")
        t = copy.deepcopy(self.trace)
        del t["boxes"]["f"]["cost"]["vars"]["a"]["cap"]
        self.assert_error(t, "cap")

    def test_cost_may_take_the_smaller_of_two_sizes(self):
        t = copy.deepcopy(self.trace)
        t["boxes"]["f"]["cost"].update(rows="O(min(l, v))", vars={"l": {"counts": "likes", "cap": "none"}, "v": {"counts": "votes", "cap": "none"}})
        self.assertEqual(self.errors(t), [])
        self.assertEqual(sorted(t["boxes"]["f"]["_grows"]), ["l", "v"])

    def test_cost_trips_may_be_a_range(self):
        t = copy.deepcopy(self.trace)
        t["boxes"]["f"]["cost"]["trips"] = "0 to 1"
        self.assertEqual(self.errors(t), [])
        t["boxes"]["f"]["cost"].update(trips="1 to 1 + k", vars={"k": {"counts": "providers", "cap": "none"}})
        self.assertEqual(self.errors(t), [])
        self.assertEqual(t["boxes"]["f"]["_grows"], ["k"])
        t["boxes"]["f"]["cost"]["trips"] = "1 to O(k)"
        self.assert_error(t, "count")

    def test_cost_is_required_except_on_gaps(self):
        t = copy.deepcopy(self.trace)
        del t["boxes"]["f"]["cost"]
        self.assert_error(t, "cost missing")
        t["boxes"]["f"]["cost"] = {"trips": "0", "rows": "0", "cpu": "O(1)", "memory": "O(1)", "vars": {}, "basis": "guess"}
        self.assert_error(t, "cost.basis")

    def test_segments_are_spliced_in_place(self):
        self.write_segment("s", {"g": sink(box("json", 3, "return res.json()"))}, [{"box": "g"}])
        self.trace["downstream"] = [{"parallel": {"label": "p", "join": "all", "lanes": [[{"box": "f"}], [{"segment": "s"}]]}}]
        errors = render.expand_segments(self.trace, self.dir)
        self.assertEqual(errors, [])
        self.assertEqual(self.trace["downstream"][0]["parallel"]["lanes"][1], [{"box": "g"}])
        self.assertEqual(self.errors(self.trace), [])

    def test_segment_box_id_collision_is_error(self):
        self.write_segment("s", {"f": box("fetch", 2, "await fetch")}, [{"box": "f"}])
        self.trace["downstream"] = [{"segment": "s"}]
        self.assertTrue(any("defined twice" in e for e in render.expand_segments(self.trace, self.dir)))

    def test_same_location_in_two_boxes_warns(self):
        del self.trace["boxes"]["f"]["terminal"]
        self.trace["boxes"]["g"] = sink(box("fetch again", 2, "await fetch"))
        self.trace["downstream"].append({"box": "g"})
        errs, warns = render.validate(self.trace, self.dir)
        self.assertEqual(errs, [])
        self.assertTrue(any("same location" in w for w in warns))

    def test_parallel_and_branch_structure(self):
        self.trace["boxes"]["g"] = sink(box("json", 3, "return res.json()"))
        self.trace["downstream"] = [{"parallel": {"label": "both", "join": "all", "lanes": [[{"box": "f"}], [{"box": "g"}]]}}]
        self.assertEqual(self.errors(self.trace), [])
        self.trace["downstream"] = [{"parallel": {"label": "bg", "join": "none", "lanes": [[{"box": "f"}]]}}, {"box": "g"}]
        self.assertEqual(self.errors(self.trace), [])
        self.trace["downstream"][0]["parallel"]["join"] = "all"
        self.assert_error(self.trace, "at least 2 lanes")
        self.trace["downstream"] = [{"branch": {"label": "b", "at": {"repo": "web", "file": "src/a.ts", "line": 2, "symbol": "fetch"},
                                                "cases": [{"when": "x", "items": [{"box": "f"}]}, {"when": "else", "items": [{"box": "g"}]}]}}]
        self.assertEqual(self.errors(self.trace), [])
        self.trace["downstream"][0]["branch"]["cases"].pop()
        self.trace["boxes"].pop("g")
        self.assert_error(self.trace, "at least 2 cases")

    def test_box_label_is_short_plain_words(self):
        del self.trace["boxes"]["f"]["label"]
        self.assert_error(self.trace, "label: missing")
        for bad, needle in [("Fetch the whole item list from the api", "too long"), ("fetchItems", "plain words"),
                            ("GET /api/items", "plain words"), ("Load (items)", "plain words")]:
            self.trace["boxes"]["f"]["label"] = bad
            self.assert_error(self.trace, needle)
        self.trace["boxes"]["f"]["label"] = "GET items"
        self.assertEqual(self.errors(self.trace), [])

    def test_group_and_case_labels_are_short(self):
        self.trace["boxes"]["g"] = sink(box("json", 3, "return res.json()"))
        lanes = [[{"box": "f"}], [{"box": "g"}]]
        self.trace["downstream"] = [{"parallel": {"label": "Independent sources that settle on their own timelines", "join": "all", "lanes": lanes}}]
        self.assert_error(self.trace, "parallel.label")
        self.trace["downstream"][0]["parallel"].update(label="Page-load inputs", detail="Independent sources that settle on their own timelines")
        self.assertEqual(self.errors(self.trace), [])
        at = {"repo": "web", "file": "src/a.ts", "line": 2, "symbol": "fetch"}
        cases = [{"when": "connected", "items": [{"box": "f"}]}, {"when": "playerState !== 'connected' (idle or error)", "items": [{"box": "g"}]}]
        self.trace["downstream"] = [{"branch": {"label": "Is the player connected, read from the player store at click time?", "at": at, "cases": cases}}]
        self.assert_error(self.trace, "branch.label")
        self.assert_error(self.trace, "when")
        self.trace["downstream"][0]["branch"]["label"] = "Player connected?"
        cases[1].update(when="anything else", detail="playerState !== 'connected' (idle or error)")
        self.assertEqual(self.errors(self.trace), [])

    def test_summary_is_a_few_short_lines(self):
        self.trace["summary"] = ["one"] * 6
        self.assert_error(self.trace, "summary")
        self.trace["summary"] = ["x" * 121]
        self.assert_error(self.trace, "summary[0]")
        self.trace["summary"] = ["Clicking reads one store value and navigates; it sends no request."]
        self.assertEqual(self.errors(self.trace), [])


    def test_group_names_a_run_of_steps(self):
        del self.trace["boxes"]["f"]["terminal"]
        self.trace["boxes"]["g"] = sink(box("json", 3, "return res.json()"))
        self.trace["downstream"] = [{"group": {"label": "Load the item", "items": [{"box": "f"}, {"box": "g"}]}}]
        self.assertEqual(self.errors(self.trace), [])
        self.trace["downstream"][0]["group"]["label"] = "loadItem"
        self.assert_error(self.trace, "group.label")
        self.trace["downstream"] = [{"group": {"label": "Load the item", "items": [{"box": "f"}]}}, {"box": "g"}]
        self.assert_error(self.trace, "at least 2 items")

    def test_long_sequence_must_be_grouped(self):
        ids = [f"s{i}" for i in range(render.SEQ_MAX)]
        for i in ids:
            self.trace["boxes"][i] = box("step", 3, "return res.json()")
        self.trace["downstream"] = [{"box": i} for i in ids] + [{"box": "f"}]
        self.assert_error(self.trace, "named groups")
        half = len(ids) // 2
        self.trace["downstream"] = [{"group": {"label": "First half", "items": [{"box": i} for i in ids[:half]]}},
                                    {"group": {"label": "Second half", "items": [{"box": i} for i in ids[half:]]}}, {"box": "f"}]
        self.assertEqual(self.errors(self.trace), [])

    def test_group_is_transparent_to_path_rules(self):
        self.trace["boxes"]["g"] = box("json", 3, "return res.json()")
        self.trace["boxes"]["h"] = sink(box("again", 3, "return res.json()"))
        self.trace["downstream"] = [{"group": {"label": "Load", "items": [{"box": "g"}, {"box": "f"}]}}, {"box": "h"}]
        self.assert_error(self.trace, "sink must be the last item")
        del self.trace["boxes"]["h"]
        del self.trace["boxes"]["f"]["terminal"]
        self.trace["downstream"] = [{"group": {"label": "Load", "items": [{"box": "f"}, {"box": "g"}]}}]
        self.assert_error(self.trace, "path ends at 'g'")
        sink(self.trace["boxes"]["g"])
        self.assertEqual(self.errors(self.trace), [])

    def test_segments_are_spliced_inside_groups(self):
        self.write_segment("s", {"g": sink(box("json", 3, "return res.json()"))}, [{"box": "g"}])
        del self.trace["boxes"]["f"]["terminal"]
        self.trace["downstream"] = [{"group": {"label": "Load", "items": [{"box": "f"}, {"segment": "s"}]}}]
        self.assertEqual(render.expand_segments(self.trace, self.dir), [])
        self.assertEqual(self.trace["downstream"][0]["group"]["items"][1], {"box": "g"})
        self.assertEqual(self.errors(self.trace), [])

    def test_flag_lead_is_one_short_plain_sentence(self):
        ev = [{"repo": "web", "file": "src/a.ts", "line": 2, "symbol": "fetch"}]
        flag = {"type": "serial_awaits", "severity": "low", "detail": "fetch at a.ts:2 waits before json().", "evidence": ev}
        self.trace["boxes"]["f"]["flags"] = [flag]
        self.assert_error(self.trace, "lead")
        for bad in ["Every load waits on fetchItems before parsing", "Waits at src/a.ts:2", "Calls load_items twice",
                    "Every single load of the item waits for the network and then waits again for parsing the body it got back"]:
            flag["lead"] = bad
            self.assert_error(self.trace, "lead")
        flag["lead"] = "Every item load waits for the response, then parses it, one after the other."
        self.assertEqual(self.errors(self.trace), [])

    def test_branch_needs_steps_in_some_case(self):
        at = {"repo": "web", "file": "src/a.ts", "line": 2, "symbol": "fetch"}
        self.trace["downstream"] = [{"branch": {"label": "Ready?", "at": at, "cases": [
            {"when": "yes", "items": []}, {"when": "no", "items": []}]}}, {"box": "f"}]
        self.assert_error(self.trace, "no steps in any case")

    def test_sample_with_credentials_is_error(self):
        with open(os.path.join(self.dir, "cap.json"), "w") as f:
            json.dump({"req": {"headers": [{"name": "Authorization", "value": "Bearer x"}], "cookies": [{"name": "sid", "value": "a"}]},
                       "raw": "GET /\nCookie: s=1", "tok": "Bearer abc.def.ghi", "item": {"name": "Cookies", "price": 3}, "err": {"detail": "Invalid bearer token"}}, f)
        for pointer in ("/req", "/raw", "/req/headers/0/value", "/req/cookies/0", "/tok"):
            self.trace["boxes"]["f"]["samples"] = {"input": {"capture": "c1", "pointer": pointer}}
            self.assert_error(self.trace, "credentials")
        for pointer in ("/item", "/err"):
            self.trace["boxes"]["f"]["samples"] = {"input": {"capture": "c1", "pointer": pointer}}
            self.assertEqual(self.errors(self.trace), [])

    def test_pointer_must_start_with_slash(self):
        self.trace["boxes"]["f"]["samples"] = {"output": {"capture": "c1", "pointer": "items"}}
        self.assert_error(self.trace, "must start with /")

    def test_path_before_a_trailing_background_fork_must_end(self):
        self.trace["boxes"]["g"] = box("g", 3, "return")
        self.trace["downstream"] = [{"box": "g"}, {"parallel": {"label": "Log it", "join": "none", "lanes": [[{"box": "f"}]]}}]
        self.assert_error(self.trace, "neither a sink nor a gap")
        self.trace["downstream"] = self.trace["downstream"][1:]
        self.trace["boxes"].pop("g")
        self.assert_error(self.trace, "path ends at 'e'")

    def test_branch_case_of_only_a_fork_ends_where_the_branch_starts(self):
        at = {"repo": "web", "file": "src/a.ts", "line": 2, "symbol": "fetch"}
        self.trace["boxes"]["g"] = box("g", 3, "return")

        def fork(bid):
            return {"parallel": {"label": "Log it", "join": "none", "lanes": [[{"box": bid}]]}}

        for bid in ("h", "k"):
            self.trace["boxes"][bid] = sink(box(bid, 3, "res.json"))
        self.trace["downstream"] = [{"box": "g"}, {"branch": {"label": "Ready?", "at": at, "cases": [
            {"when": "yes", "default": True, "items": [{"box": "f"}]}, {"when": "no", "items": [fork("h")]},
            {"when": "later", "items": [fork("k")]}]}}]
        self.assertEqual(len([e for e in self.errors(self.trace) if "path ends at 'g'" in e]), 1)

    def test_background_lane_of_only_forks_is_error(self):
        self.trace["boxes"]["h"] = sink(box("h", 3, "res.json"))
        inner = {"parallel": {"label": "Log it", "join": "none", "lanes": [[{"box": "h"}]]}}
        self.trace["downstream"] = [{"parallel": {"label": "Sync", "join": "none", "lanes": [[inner]]}}, {"box": "f"}]
        self.assert_error(self.trace, "only background forks")

    def test_non_object_item_is_error(self):
        self.trace["downstream"] = ["boxes", {"box": "f"}]
        self.assert_error(self.trace, "must be an object")

    def test_symbol_needs_three_characters(self):
        self.trace["boxes"]["f"]["loc"]["symbol"] = "a"
        self.assert_error(self.trace, "too short")

    def test_path_ends_are_marked_for_the_page(self):
        self.assertEqual(self.errors(self.trace), [])
        self.assertTrue(self.trace["boxes"]["f"]["_ends"] and self.trace["boxes"]["f"]["_stops"])
        self.assertFalse(self.trace["boxes"]["e"]["_ends"] or self.trace["boxes"]["e"]["_stops"])


if __name__ == "__main__":
    unittest.main()
