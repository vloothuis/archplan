import json
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

COMPS = [
    {"id": "a", "name": "a", "path": "internal/a"},
    {"id": "b", "name": "b", "path": "internal/b"},
    {"id": "s", "name": "store", "path": "internal/store"},
    {"id": "sq", "name": "sql", "path": "internal/store/sql"},
    {"id": "m", "name": "main", "path": "cmd/main"},
    {"id": "r", "name": "react", "path": "react", "ext": True},
]
DEPS = [
    {"from": "a", "to": "s", "key": "a->s"},
    {"from": "b", "to": "s", "key": "b->s"},
    {"from": "m", "to": "a", "key": "m->a"},
    {"from": "sq", "to": "r", "key": "sq->r"},
    {"from": "s", "to": "sq", "key": "s->sq"},
]


@unittest.skipUnless(shutil.which("node"), "needs node")
class OutlineLayoutTest(unittest.TestCase):
    """The Outline view's drawing is a pure function of the components, the
    dependencies and the folded rows."""

    def run_js(self, expr):
        src = (ROOT / "src/archplan/static/index.html").read_text()
        body = src[src.index("// ---------- outline layout"):src.index("// ---------- end outline layout")]
        out = subprocess.run(["node", "-e", body + f"console.log(JSON.stringify({expr}));"],
                             capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def layout(self, comps=COMPS, deps=DEPS, folded=()):
        return self.run_js(f"outlineLayout({json.dumps(comps)}, {json.dumps(deps)}, {json.dumps(list(folded))})")

    def test_tree_follows_paths(self):
        rows = self.layout()["rows"]
        self.assertEqual([(r["id"], r["depth"]) for r in rows], [
            ("c:m", 0), ("d:internal", 0), ("c:a", 1), ("c:b", 1), ("c:s", 1), ("c:sq", 2),
            ("d:\uffffexternal", 0), ("c:r", 1)])
        self.assertEqual(rows[1]["label"], "internal/")
        self.assertEqual(rows[5]["parent"], "c:s")

    def test_dependencies_to_one_target_share_a_lane(self):
        links = {tuple(k["keys"]): k for k in self.layout()["links"]}
        a, b = links[("a->s",)], links[("b->s",)]
        self.assertEqual(a["lane"], b["lane"])
        self.assertTrue(b["dot"])  # b joins the lane between a and store
        self.assertFalse(a["dot"])  # a is the lane's corner

    def test_lanes_pack_greedily_without_overlap(self):
        L = self.layout()
        links = {k["keys"][0]: k for k in L["links"]}
        self.assertEqual(links["m->a"]["lane"], 0)  # rows 0-2
        self.assertEqual(links["a->s"]["lane"], 1)  # rows 2-4 touch row 2
        self.assertEqual(links["s->sq"]["lane"], 0)  # rows 4-5 fit lane 0 again
        self.assertEqual(links["sq->r"]["lane"], 1)  # rows 5-7
        nets = {}
        for k in L["links"]:
            n = nets.setdefault(k["dst"], [k["lane"], k["netLo"], k["netHi"]])
            self.assertEqual(n[0], k["lane"])
        spans = list(nets.values())
        for i, (l1, lo1, hi1) in enumerate(spans):
            for l2, lo2, hi2 in spans[i + 1:]:
                if l1 == l2:
                    self.assertTrue(hi1 < lo2 or hi2 < lo1)
        self.assertEqual(L["lanes"], 2)

    def test_folding_reroutes_to_the_visible_ancestor(self):
        L = self.layout(folded=["c:s"])
        ids = [r["id"] for r in L["rows"]]
        self.assertNotIn("c:sq", ids)
        store = L["rows"][ids.index("c:s")]
        self.assertTrue(store["folded"])
        self.assertEqual(store["inner"], 1)  # store -> sql is inside the folded row
        to_react = [k for k in L["links"] if k["keys"] == ["sq->r"]][0]
        self.assertEqual(L["rows"][to_react["src"]]["id"], "c:s")
        L = self.layout(folded=["d:internal"])
        self.assertEqual([r["id"] for r in L["rows"]], ["c:m", "d:internal", "d:\uffffexternal", "c:r"])
        self.assertEqual(L["rows"][1]["inner"], 3)
        self.assertEqual(sorted(tuple(k["keys"]) for k in L["links"]), [("m->a",), ("sq->r",)])

    def test_folded_parents_merge_parallel_dependencies(self):
        deps = DEPS + [{"from": "m", "to": "b", "key": "m->b", "st": "added"}]
        L = self.layout(deps=deps, folded=["d:internal"])
        k = [k for k in L["links"] if k["src"] == 0][0]
        self.assertEqual(k["keys"], ["m->a", "m->b"])
        self.assertEqual(k["st"], "changed")  # mixed states

    def test_levels(self):
        got = self.run_js(f"outlineLevelFold(outlineTree({json.dumps(COMPS)}), 2)")
        self.assertEqual(got, ["c:s"])
        got = self.run_js(f"outlineLevelFold(outlineTree({json.dumps(COMPS)}), 1)")
        self.assertEqual(got, ["d:internal", "c:s", "d:\uffffexternal"])

    def test_input_order_does_not_matter(self):
        a = self.layout()
        b = self.layout(comps=COMPS[::-1], deps=DEPS[::-1])
        self.assertEqual(a, b)
        self.assertEqual(a, self.layout())

    def test_a_new_dependency_changes_only_its_own_lane(self):
        before = self.layout()
        after = self.layout(deps=DEPS + [{"from": "m", "to": "b", "key": "m->b"}])
        self.assertEqual(before["rows"], after["rows"])
        old = {tuple(k["keys"]): k["lane"] for k in before["links"]}
        new = {tuple(k["keys"]): k["lane"] for k in after["links"]}
        self.assertEqual({k: v for k, v in new.items() if k in old}, old)

    def test_long_names_are_cut_and_odd_ids_stay_data(self):
        comps = [{"id": "__proto__", "name": "x" * 200, "path": "p/q"}, {"id": "<b>", "name": "<b>", "path": "p/r"}]
        L = self.layout(comps=comps, deps=[{"from": "__proto__", "to": "<b>", "key": "__proto__-><b>"}])
        self.assertEqual(len(L["rows"][1]["label"]), 60)
        self.assertEqual(L["links"][0]["keys"], ["__proto__-><b>"])

    def test_hostile_values_do_not_crash(self):
        comps = [{"id": 7, "name": 7, "path": {"x": 1}}, {"id": "u", "name": "a\u2028b\u0085c", "path": None}]
        L = self.layout(comps=comps, deps=[{"from": 7, "to": "u", "key": "7->u"}, {"from": "zz", "to": "u", "key": "zz->u"}])
        self.assertEqual(len(L["rows"]), 2)
        self.assertEqual(len(L["links"]), 1)  # the unknown source is left out

    def test_large_flat_model_stays_fast(self):
        got = self.run_js("""(() => {
            const comps = [...Array(3000)].map((_, i) => ({id: 'c' + i, name: 'c' + i, path: 'p/c' + i}));
            const deps = [];
            // distinct pairs, each spanning half the rows, so the lanes overlap a lot
            for (let i = 0; i < 20000; i++) { const a = i % 3000, b = (a + 1000 + Math.floor(i / 3000) * 150) % 3000; deps.push({from: 'c' + a, to: 'c' + b, key: a + '->' + b}); }
            const t = Date.now(), L = outlineLayout(comps, deps, []);
            return [Date.now() - t, L.rows.length, L.links.length, L.lanes]; })()""")
        ms, rows, links, lanes = got
        self.assertLess(ms, 3000)
        self.assertEqual(rows, 3001)
        self.assertEqual(links, 20000)
        self.assertLessEqual(lanes, 3000)  # at most one lane per target row

    def test_deep_paths_are_capped(self):
        L = self.layout(comps=[{"id": "d", "name": "d", "path": "/".join(["x"] * 5000)}], deps=[])
        self.assertLessEqual(max(r["depth"] for r in L["rows"]), 64)


if __name__ == "__main__":
    unittest.main()
