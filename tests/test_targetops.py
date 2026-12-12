"""Target edits as item ops: the editor and the agent change only the items
they touch, against the target as it is on disk."""

import copy
import difflib
import json
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path

from test_archplan import ROOT, call, serve_in_thread

from archplan import model, project
from archplan.core import targetops
from archplan.core.modelformat import dumps
from archplan.server import target_ops
from archplan.suggestions import Suggestions, propose

MODEL = {
    "format": "archmodel/1",
    "source": {"repo": "shop"},
    "components": {"orders": {"name": "orders", "path": "shop/orders"},
                   "billing": {"name": "billing", "path": "shop/billing"}},
    "dependencies": [{"from": "billing", "to": "orders", "weight": 1}],
    "policy": {"default": "allow", "rules": []},
    "types": {f"t{i}": {"name": f"T{i}", "component": "orders" if i % 2 else "billing", "kind": "class",
                        "fields": [{"name": "id", "type": "str"}], "methods": []} for i in range(8)},
    "sequences": {"pay": {"participants": ["t1", "t2"],
                          "messages": [{"id": "m1", "from": "t1", "to": "t2", "label": "pay()"}]}},
}


def put(item, value, expect):
    return {"op": "put", "item": item, "value": value, "expect": expect}


class TargetOpsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name) / "repo"
        root.mkdir()
        self.p = project.init(root)
        self.p.model_path.write_text(json.dumps(MODEL))

    def tearDown(self):
        self.tmp.cleanup()

    def target(self):
        return json.loads(self.p.target_path.read_text())

    def editor(self, ops, **kw):
        return target_ops(self.p, {"ops": ops, **kw})

    def test_first_edit_starts_from_the_model(self):
        t1 = MODEL["types"]["t1"]
        out = self.editor([put("type:t1", {**t1, "name": "Order"}, t1)], intent="split")
        self.assertEqual(out["target_rev"], 1)
        t = self.target()
        self.assertEqual(t["types"]["t1"]["name"], "Order")
        self.assertEqual(t["types"]["t2"], MODEL["types"]["t2"])
        self.assertEqual(self.p.state()["intent"], "split")
        self.assertEqual(self.p.state()["target_by"], "editor")

    def test_concurrent_edits_to_different_items_survive(self):
        t1, t2 = MODEL["types"]["t1"], MODEL["types"]["t2"]
        # The editor and the agent both start from the model as it is.
        self.editor([put("type:t1", {**t1, "doc": "editor"}, t1)])
        sg = propose(self.p, [{"op": "rename_type", "type": "t2", "name": "Invoice"},
                              {"op": "add_component", "id": "ports"}])
        # The editor's next edit still expects the components as they were; it touches only billing.
        b = MODEL["components"]["billing"]
        self.editor([put("comp:billing", {**b, "doc": "pays"}, b)])
        Suggestions(self.p.dir).decide(self.p, sg["suggestion"], None)
        self.editor([put("seq:pay", {**MODEL["sequences"]["pay"], "title": "Pay"}, MODEL["sequences"]["pay"])])
        t = self.target()
        self.assertEqual(t["types"]["t1"]["doc"], "editor")
        self.assertEqual(t["types"]["t2"]["name"], "Invoice")
        self.assertEqual(t["types"]["t2"]["component"], t2["component"])
        self.assertEqual(t["components"]["billing"]["doc"], "pays")
        self.assertIn("ports", t["components"])
        self.assertEqual(t["sequences"]["pay"]["title"], "Pay")

    def test_conflict_on_the_same_item(self):
        t2 = MODEL["types"]["t2"]
        model.edit_target(self.p, [{"op": "rename_type", "type": "t2", "name": "Invoice"}])
        before = self.p.target_path.read_bytes()
        rev = self.p.state()["target_rev"]
        t1 = MODEL["types"]["t1"]
        with self.assertRaises(targetops.ItemConflict) as e:
            # One batch: an edit that still applies and one on the item the agent changed.
            self.editor([put("type:t1", {**t1, "doc": "x"}, t1), put("type:t2", {**t2, "doc": "stale"}, t2)])
        self.assertEqual(e.exception.items, ["type:t2"])
        self.assertEqual(self.p.target_path.read_bytes(), before)  # all or nothing
        self.assertEqual(self.p.state()["target_rev"], rev)
        # Adding an item that someone else added meanwhile conflicts too.
        with self.assertRaises(targetops.ItemConflict):
            self.editor([put("comp:orders", {"name": "o"}, None)])
        # Removing an item that is gone already, expecting it gone, is fine.
        self.editor([{"op": "remove", "item": "comp:nope", "expect": None}])

    def test_agent_op_on_a_removed_item_conflicts(self):
        sg = propose(self.p, [{"op": "rename_type", "type": "t3", "name": "X"}])
        self.editor([{"op": "remove", "item": "type:t3", "expect": MODEL["types"]["t3"]}])
        from archplan.store import Conflict
        with self.assertRaises(Conflict):
            Suggestions(self.p.dir).decide(self.p, sg["suggestion"], None)
        self.assertNotIn("t3", self.target()["types"])

    def test_a_suggested_put_is_pinned_to_the_item_it_saw(self):
        t4 = MODEL["types"]["t4"]
        sg = propose(self.p, [{"op": "put", "item": "type:t4", "value": {**t4, "doc": "agent"}}])
        self.assertEqual(Suggestions(self.p.dir).get(sg["suggestion"])["ops"][0]["expect"], t4)
        self.editor([put("type:t4", {**t4, "doc": "human"}, t4)])
        from archplan.store import Conflict
        with self.assertRaises(Conflict):
            Suggestions(self.p.dir).decide(self.p, sg["suggestion"], None)
        self.assertEqual(self.target()["types"]["t4"]["doc"], "human")

    def test_untouched_parts_stay_byte_identical(self):
        model.edit_target(self.p, [{"op": "set_doc", "type": "t0", "doc": "first"}])
        before = self.p.target_path.read_text()
        self.assertEqual(before, dumps(json.loads(before)))  # canonical
        t5 = self.target()["types"]["t5"]
        self.editor([put("type:t5", {**t5, "name": "Renamed"}, t5),
                     put("cedge:orders->billing", {"from": "orders", "to": "billing", "weight": 2}, None)])
        after = self.p.target_path.read_text()
        changed = [ln for ln in difflib.unified_diff(before.splitlines(), after.splitlines(), lineterm="", n=0)
                   if ln[:1] in "+-" and not ln.startswith(("+++", "---"))]
        self.assertEqual(sorted(changed), sorted([
            '-      "name": "T5",', '+      "name": "Renamed",',
            '+    {', '+      "from": "orders",', '+      "to": "billing",', '+      "weight": 2', '+    },']))
        # An op that changes nothing does not write or bump the revision.
        rev = self.p.state()["target_rev"]
        t5 = self.target()["types"]["t5"]
        self.editor([put("type:t5", copy.deepcopy(t5), t5)])
        self.assertEqual(self.p.state()["target_rev"], rev)
        self.assertEqual(self.p.target_path.read_text(), after)

    def test_validation(self):
        t1 = MODEL["types"]["t1"]
        bad = [
            [put("type:t1", {"name": "X"}, t1)],                        # misses component and kind
            [put("type:t1", {**t1, "kind": "blob"}, t1)],               # not in the enum
            [put("cedge:a->b", {"from": "a", "to": "c"}, None)],        # does not match its key
            [put("files:x", {}, None)],                                 # not an editable item
            [put("vocabulary:concepts", {}, None)],                     # concepts are items of their own
            [put("x" * 2000, {}, None)],
            [{"op": "put", "item": "type:t1", "expect": t1}],           # no value
            [{"op": "set_doc", "type": "t1", "doc": "x"}],              # the editor sends put and remove only
            [{"op": "remove", "item": "type:nope"}],
            "nope",
        ]
        for ops in bad:
            with self.subTest(ops=str(ops)[:60]), self.assertRaises((ValueError, KeyError)):
                self.editor(ops)
        self.assertFalse(self.p.target_path.exists())
        with self.assertRaises(ValueError):
            self.editor([{"op": "remove", "item": "comp:x", "expect": None}] * 20001)
        with self.assertRaises(ValueError):
            self.editor([], intent=5)

    def test_largest_batch_is_fast(self):
        import time
        m = copy.deepcopy(MODEL)
        m["components"].update({f"c{i}": {"name": f"c{i}"} for i in range(200)})
        m["dependencies"] = [{"from": f"c{i % 200}", "to": f"c{(i * 7 + 1) % 200}", "weight": 1, "evidence": ["a b"]}
                             for i in range(20000)]
        m["dependencies"] = list({(d["from"], d["to"]): d for d in m["dependencies"]}.values())
        self.p.model_path.write_text(json.dumps(m))
        ops = [put(f"cedge:{d['from']}->{d['to']}", {**d, "weight": 2}, d) for d in m["dependencies"]]
        ops += [put(f"cedge:x{i}->y", {"from": f"x{i}", "to": "y"}, None) for i in range(20000 - len(ops))]
        self.assertEqual(len(ops), 20000)
        t0 = time.monotonic()
        out = self.editor(ops)
        self.assertLess(time.monotonic() - t0, 20)
        self.assertEqual(len(out["applied"]), 20000)
        t = self.target()
        self.assertTrue(all(d["weight"] == 2 for d in t["dependencies"] if not d["from"].startswith("x")))
        self.assertEqual(t["dependencies"][0]["evidence"], ["a b"])  # stored as JSON data, never executed

    def test_repeated_ops_on_a_large_item_are_fast(self):
        import time
        m = copy.deepcopy(MODEL)
        big = {**m["types"]["t1"], "fields": [{"name": f"f{i}", "type": "str"} for i in range(100000)]}
        m["types"]["t1"] = big
        self.p.model_path.write_text(json.dumps(m))
        small = MODEL["types"]["t1"]
        t0 = time.monotonic()
        with self.assertRaises(targetops.ItemConflict):
            self.editor([put("type:t1", small, small)] * 2000)
        self.assertLess(time.monotonic() - t0, 20)

    def test_item_keys_without_control_characters(self):
        for key in ("comp:a b", "comp:a\u0085b", "comp:a\nb", "comp:a\x1b[31m", "type:\x00"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.editor([put(key, {"name": "x"}, None)])
        # Shell and markdown metacharacters are plain data in a key.
        self.editor([put("comp:a;$(rm -rf)`*[x](y)", {"name": "x"}, None)])
        self.assertIn("a;$(rm -rf)`*[x](y)", self.target()["components"])

    def test_parallel_writers_lose_nothing(self):
        errors = []

        def writer(tid, n):
            try:
                for i in range(n):
                    cur = model.get_item(self.p, f"type:{tid}")
                    self.editor([put(f"type:{tid}", {**cur, "doc": f"{tid}-{i}"}, cur)])
            except Exception as e:  # noqa: BLE001
                errors.append(e)
        ts = [threading.Thread(target=writer, args=(f"t{i}", 10)) for i in range(4)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(errors, [])
        t = self.target()
        self.assertEqual([t["types"][f"t{i}"]["doc"] for i in range(4)], [f"t{i}-9" for i in range(4)])
        self.assertEqual(self.p.state()["target_rev"], 40)

    def test_http(self):
        srv, url = serve_in_thread(self.p)
        try:
            t1 = MODEL["types"]["t1"]
            st, d = call(url, "/api/target/ops", "POST", {"ops": [put("type:t1", {**t1, "doc": "a"}, t1)]})
            self.assertEqual((st, d["target_rev"]), (200, 1))
            st, d = call(url, "/api/target/ops", "POST", {"ops": [put("type:t1", {**t1, "doc": "b"}, t1)]})
            self.assertEqual((st, d["conflicts"], d["target_rev"]), (409, ["type:t1"], 1))
            st, d = call(url, "/api/target/ops", "POST", {"ops": [put("type:t1", {"name": 1}, {**t1, "doc": "a"})]})
            self.assertEqual(st, 400)
            for ops in ([5], [{"op": "put", "item": 5, "value": {}}], [put("type:t1", t1, [[[[0]]]])]):
                self.assertEqual(call(url, "/api/target/ops", "POST", {"ops": ops})[0], 400 if ops[0] == 5 or
                                 ops[0]["item"] == 5 else 409)
            deep = {"ops": [put("type:t1", {**t1, "doc": "x"}, {**t1, "doc": "a"})], "x": None}
            nest = cur = {}
            for _ in range(5000):
                cur["a"] = {}
                cur = cur["a"]
            deep["ops"][0]["value"]["deep"] = nest
            st, _ = call(url, "/api/target/ops", "POST", deep)
            self.assertEqual(st, 400)
            self.assertEqual(self.target()["types"]["t1"]["doc"], "a")
            import http.client
            host, port = url.rsplit("/", 1)[1].split(":")
            # Another site's page may not write; neither may a host name other than this machine.
            for headers in ({"Origin": "http://evil.example"}, {"Host": "evil.example"}):
                c = http.client.HTTPConnection(host, int(port), timeout=10)
                c.request("POST", "/api/target/ops", json.dumps({"ops": []}),
                          {"Content-Type": "application/json", **headers})
                self.assertEqual(c.getresponse().status, 403)
                c.close()
            # A body larger than the cap, or of a length that is not a number, is refused before it is read.
            for n in (str(300 << 20), "-1", "1e3", "x"):
                c = http.client.HTTPConnection(host, int(port), timeout=10)
                c.putrequest("POST", "/api/target/ops")
                c.putheader("Content-Length", n)
                c.endheaders()
                self.assertEqual(c.getresponse().status, 400, n)
                c.close()
            # Bodies of the wrong type, and nesting deeper than the parser allows.
            for raw in (b"[1]", b'"x"', b"[" * 200000 + b"]" * 200000):
                c = http.client.HTTPConnection(host, int(port), timeout=30)
                c.request("POST", "/api/target/ops", raw, {"Content-Type": "application/json"})
                self.assertEqual(c.getresponse().status, 400, raw[:5])
                c.close()
            # A stale suggestion: accepting it answers 409.
            sg = propose(self.p, [{"op": "set_doc", "type": "t3", "doc": "agent"}])
            self.editor([{"op": "remove", "item": "type:t3", "expect": MODEL["types"]["t3"]}])
            self.assertEqual(call(url, f"/api/suggestions/{sg['suggestion']}/accept", "POST", {})[0], 409)
            # A 409 lists at most 100 items.
            ops = [{"op": "remove", "item": f"comp:c{i}", "expect": {"name": "x"}} for i in range(20000)]
            st, d = call(url, "/api/target/ops", "POST", {"ops": ops})
            self.assertEqual((st, len(d["conflicts"]), d["conflict_count"]), (409, 100, 20000))
            self.assertLess(len(json.dumps(d)), 10000)
        finally:
            srv.shutdown()
            srv.server_close()


class EditorOpsTest(unittest.TestCase):
    """The editor's item ops and undo entries (index.html, target ops)."""

    def run_js(self, code):
        src = (ROOT / "src/archplan/static/index.html").read_text()
        body = src[src.index("// ---------- target ops"):src.index("// ---------- end target ops")]
        out = subprocess.run(["node", "-e", "const clone = o => JSON.parse(JSON.stringify(o));\n" + body + code],
                             capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def test_ops_and_undo(self):
        got = self.run_js("""
const raw = {components: {a: {name: 'a', extra: 1}, b: {name: 'b'}}, dependencies: [{from: 'a', to: 'b', weight: 1}],
             policy: {default: 'allow', rules: []}, vocabulary: {concepts: {k: {name: 'K'}}, usage: []}};
const before = {components: {a: {name: 'a'}, b: {name: 'b'}}, dependencies: [{from: 'a', to: 'b', weight: 1}],
                policy: {default: 'allow', rules: []}, vocabulary: {concepts: {k: {name: 'K'}}, usage: []}};
const after = clone(before);
after.components.a.doc = 'x'; after.dependencies = []; after.vocabulary.concepts.n = {name: 'N'};
const ops = targetOps(raw, before, after);
const mirror = clone(raw); applyOps(mirror, ops);
// undo entries on the page's own model ('deps')
const m0 = {components: {a: {name: 'a'}, b: {name: 'b'}}, deps: [], types: {}};
const m1 = clone(m0); m1.components.a.name = 'A';
const e = itemDiff(m0, m1, 'deps');
const page = clone(m1); page.components.b.name = 'B';  // the agent's later edit to another item
const ok = applyEntry(page, e, true);
const later = clone(m1); later.components.a.name = 'agent';
const moved = applyEntry(later, e, true);
console.log(JSON.stringify({ops, mirror, e, ok, page, moved, later: later.components.a}));
""")
        self.assertEqual(got["ops"], [
            {"op": "put", "item": "comp:a", "value": {"name": "a", "doc": "x"}, "expect": {"name": "a", "extra": 1}},
            {"op": "remove", "item": "cedge:a->b", "expect": {"from": "a", "to": "b", "weight": 1}},
            {"op": "put", "item": "concept:n", "value": {"name": "N"}, "expect": None}])
        self.assertEqual(got["mirror"]["dependencies"], [])
        self.assertEqual(got["mirror"]["vocabulary"]["concepts"]["n"], {"name": "N"})
        self.assertEqual(got["e"], [["comp:a", {"name": "a"}, {"name": "A"}]])
        self.assertEqual(got["ok"], [])
        self.assertEqual(got["page"]["components"], {"a": {"name": "a"}, "b": {"name": "B"}})
        self.assertEqual(got["moved"], ["comp:a"])
        self.assertEqual(got["later"], {"name": "agent"})


if __name__ == "__main__":
    unittest.main()
