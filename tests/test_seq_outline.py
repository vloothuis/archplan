import json
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def msg(i, frm, to, label="f()", **kw):
    return {"id": str(i), "from": frm, "to": to, "label": label, **kw}


# Caller -> web -> store -> db, then web -> log, then a callback.
FLOW = [
    msg(1, "Caller", "web", "Handle()"),
    msg(2, "web", "store", "Find()"),
    msg(3, "store", "db", "Query()"),
    msg(4, "web", "log", "Info()"),
    msg(5, "web", "web", "render()"),
    msg(6, "web", "queue", "Publish()", **{"async": True}),
    msg(7, "web", "acl", "Check()"),
]


@unittest.skipUnless(shutil.which("node"), "needs node")
class SeqOutlineTest(unittest.TestCase):
    """The sequence outline is a pure function of the messages, the
    participants and the folded rows."""

    def run_js(self, expr):
        src = (ROOT / "src/archplan/static/index.html").read_text()
        body = src[src.index("// ---------- outline layout"):src.index("// ---------- end outline layout")]
        out = subprocess.run(["node", "-e", body + f"console.log(JSON.stringify({expr}));"],
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def tree(self, msgs):
        return [(r["mid"], r["depth"], r["parent"]) for r in self.run_js(f"seqTree({json.dumps(msgs)})")]

    def layout(self, msgs=FLOW, parts=(), folded=()):
        return self.run_js(f"seqOutline({json.dumps(msgs)}, {json.dumps(list(parts))}, {json.dumps(list(folded))})")

    def test_calls_nest_under_the_call_whose_receiver_makes_them(self):
        self.assertEqual(self.tree(FLOW), [
            ("1", 0, None), ("2", 1, "m:1"), ("3", 2, "m:2"), ("4", 1, "m:1"),
            ("5", 1, "m:1"), ("6", 1, "m:1"), ("7", 1, "m:1")])

    def test_async_and_self_calls_do_not_nest(self):
        msgs = [msg(1, "a", "b"), msg(2, "b", "q", **{"async": True}), msg(3, "q", "r"),
                msg(4, "a", "c")]
        # q handles the async call later: q -> r is top level and closes the
        # open calls, so a -> c is top level too (flat fallback).
        self.assertEqual(self.tree(msgs), [("1", 0, None), ("2", 1, "m:1"), ("3", 0, None), ("4", 0, None)])
        msgs = [msg(1, "a", "b"), msg(2, "b", "b"), msg(3, "b", "c")]
        self.assertEqual(self.tree(msgs), [("1", 0, None), ("2", 1, "m:1"), ("3", 1, "m:1")])

    def test_unknown_sender_falls_back_to_flat(self):
        msgs = [msg(1, "a", "b"), msg(2, "x", "y"), msg(3, "b", "c")]
        self.assertEqual(self.tree(msgs), [("1", 0, None), ("2", 0, None), ("3", 0, None)])

    def test_trace_depth_wins_and_mixes_with_drawn_calls(self):
        msgs = [msg(1, "C", "a", depth=0), msg(2, "a", "b", depth=1), msg(3, "b", "a", depth=2),
                msg(4, "a", "b", depth=1), msg(5, "b", "q", depth=2, **{"async": True}),
                msg(6, "q", "r", depth=3)]
        self.assertEqual(self.tree(msgs), [
            ("1", 0, None), ("2", 1, "m:1"), ("3", 2, "m:2"), ("4", 1, "m:1"), ("5", 2, "m:4"), ("6", 3, "m:5")])
        # Without depths the callback b -> a stays open, so the second a -> b nests under it.
        bare = [{k: v for k, v in m.items() if k != "depth"} for m in msgs[:4]]
        self.assertEqual(self.tree(bare)[3], ("4", 3, "m:3"))
        # A call drawn by hand (no depth) amid traced calls nests by the rule.
        mixed = msgs[:3] + [msg(9, "a", "d")] + msgs[3:4]
        self.assertEqual(self.tree(mixed), [
            ("1", 0, None), ("2", 1, "m:1"), ("3", 2, "m:2"), ("9", 3, "m:3"), ("4", 1, "m:1")])

    def test_bad_depths_are_ignored(self):
        for bad in (-1, 1.5, "2", None, 1e9, True):
            msgs = [msg(1, "a", "b", depth=0), msg(2, "x", "y", depth=bad)]
            self.assertEqual(self.tree(msgs)[1], ("2", 0, None), bad)

    def test_every_parent_is_an_ancestor_of_the_row_above(self):
        import random
        rnd = random.Random(7)
        ps = list("abcdef")
        msgs = [msg(i, rnd.choice(ps), rnd.choice(ps), **({"async": True} if rnd.random() < .2 else {}),
                    **({"depth": rnd.randint(0, 4)} if rnd.random() < .3 else {})) for i in range(400)]
        rows = self.run_js(f"seqTree({json.dumps(msgs)})")
        path = []
        for r in rows:
            while path and path[-1]["id"] != r["parent"]:
                path.pop()
            self.assertEqual(r["parent"], path[-1]["id"] if path else None)
            self.assertEqual(r["depth"], len(path))
            path.append(r)

    def test_columns_and_arrows(self):
        L = self.layout(parts=[{"id": "Caller", "name": "Caller"}, {"id": "web", "name": "Web server", "st": "added"}])
        cols = [c["id"] for c in L["cols"]]
        self.assertEqual(cols, ["Caller", "web", "store", "db", "log", "queue", "acl"])
        self.assertEqual(L["cols"][1]["st"], "added")
        rows = {r["mid"]: r for r in L["rows"]}
        self.assertEqual((rows["2"]["from"], rows["2"]["to"]), (1, 2))
        self.assertEqual(rows["2"]["label"], "store.Find()")
        self.assertEqual(rows["1"]["label"], "Web server.Handle()")
        L = self.layout(msgs=[msg(1, "a", "pkg.store", "pkg.store.Find()")])
        self.assertEqual(L["rows"][0]["label"], "pkg.store.Find()")  # no second receiver prefix
        self.assertTrue(rows["5"]["self"])
        self.assertTrue(rows["6"]["async"])
        self.assertGreater(L["cols"][0]["x"], max(r["labelEnd"] for r in L["rows"]))

    def test_folding(self):
        L = self.layout(folded=["m:2"])
        self.assertEqual([r["mid"] for r in L["rows"]], ["1", "2", "4", "5", "6", "7"])
        store = L["rows"][1]
        self.assertTrue(store["folded"])
        self.assertEqual(store["inner"], 1)
        self.assertEqual(L["at"], [0, 1, 1, 2, 3, 4, 5])
        L = self.layout(folded=["m:1", "m:2"])
        self.assertEqual([r["mid"] for r in L["rows"]], ["1"])
        self.assertEqual(L["rows"][0]["inner"], 6)
        self.assertEqual(self.run_js(f"outlineLevelFold(seqTree({json.dumps(FLOW)}), 2)"), ["m:2"])
        self.assertEqual(self.run_js(f"outlineLevelFold(seqTree({json.dumps(FLOW)}), 1)"), ["m:1", "m:2"])

    def test_diff_states_steps_and_hidden_changes(self):
        msgs = [dict(m) for m in FLOW]
        msgs[2]["st"] = "added"
        msgs[3]["st"] = "removed"
        msgs[4]["st"] = "moved"
        L = self.layout(msgs=msgs, folded=["m:2"])
        rows = {r["mid"]: r for r in L["rows"]}
        self.assertEqual(rows["2"]["innerSt"], "added")
        self.assertEqual(rows["4"]["st"], "removed")
        self.assertEqual(rows["4"]["num"], "·")
        self.assertEqual(rows["5"]["num"], "4")  # removed calls are no step
        self.assertEqual(L["steps"], [0, 1, 2, 4, 5, 6])
        L = self.layout(msgs=msgs, folded=["m:1"])
        self.assertEqual(L["rows"][0]["innerSt"], "removed")

    def test_deterministic(self):
        a = self.layout(folded=["m:2"])
        self.assertEqual(a, self.layout(folded=["m:2"]))
        # A new call changes only rows from its own position on.
        b = self.layout(msgs=FLOW + [msg(8, "Caller", "web", "Again()")], folded=["m:2"])
        self.assertEqual(b["rows"][:len(a["rows"])], a["rows"])

    def test_hostile_labels_and_ids_stay_data(self):
        msgs = [msg("__proto__", "<b>", "constructor", "<script>" + "x" * 200),
                msg("__proto__", "constructor", "__proto__", None, depth="1"),
                {"id": None, "from": None, "to": 7, "label": {"a": 1}},
                msg(4, "a", "b", "x\u2028y\u0085z `$(id)` *md*")]
        L = self.layout(msgs=msgs, parts=[{"id": "<b>", "name": None}])
        self.assertEqual([r["id"] for r in L["rows"]], ["m:__proto__", "m:__proto__#2", "m:", "m:4"])
        self.assertEqual(L["rows"][3]["label"], "b.x\u2028y\u0085z `$(id)` *md*")
        self.assertEqual(len(L["rows"][0]["label"]), 60)
        self.assertTrue(L["rows"][0]["label"].startswith("constructor.<script>"))
        self.assertEqual(L["rows"][1]["parent"], "m:__proto__")
        self.assertEqual(L["cols"][0]["full"], "<b>")
        self.assertEqual([c["id"] for c in L["cols"]], ["<b>", "constructor", "__proto__", "", "7", "a", "b"])

    def test_deep_and_large_sequences(self):
        deep = [msg(i, f"p{i}", f"p{i + 1}") for i in range(5000)]
        L = self.run_js(f"(() => {{ const L = seqOutline({json.dumps(deep)}, [], []); return [L.rows.length, L.rows[4999].depth, L.rows[4999].x, L.width]; }})()")
        self.assertEqual(L[:2], [5000, 4999])
        self.assertLess(L[2], 64 * 16 + 20)  # indentation stops at 64 levels
        big = ("(() => { const ms = []; for (let i = 0; i < 20000; i++) ms.push({id: 'm' + i, from: 'p' + (i * 7 % 200), to: 'p' + (i * 13 % 200), label: 'call' + i, async: i % 9 === 0, depth: i % 5 ? undefined : i % 4});"
               " const t = Date.now(), L = seqOutline(ms, [], outlineLevelFold(seqTree(ms), 3)); return [L.rows.length > 0, L.cols.length, L.at.length, Date.now() - t]; })()")
        ok, cols, at, ms = self.run_js(big)
        self.assertTrue(ok)
        self.assertEqual((cols, at), (200, 20000))
        self.assertLess(ms, 3000)


if __name__ == "__main__":
    unittest.main()
