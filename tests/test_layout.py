import json
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


@unittest.skipUnless(shutil.which("node"), "needs node")
class LayoutHelpersTest(unittest.TestCase):
    """The editor's drawing follows fixed rules: sorted input, seeded random
    numbers, new nodes next to their neighbours, and kept positions that are
    read back as untrusted data."""

    def run_js(self, expr):
        src = (ROOT / "src/archplan/static/index.html").read_text()
        body = src[src.index("// ---------- layout helpers"):src.index("// ---------- end layout helpers")]
        store = """
            const mem = () => { const m = new Map(); return {m, getItem: k => m.has(k) ? m.get(k) : null,
              setItem: (k, v) => m.set(k, String(v)), removeItem: k => m.delete(k)}; };"""
        out = subprocess.run(["node", "-e", body + store + f"console.log(JSON.stringify({expr}));"],
                             capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def test_elements_sort_by_id_parents_first(self):
        got = self.run_js("""sortEls([
            {group: 'edges', data: {id: 'e:a'}}, {group: 'nodes', data: {id: 't:b', parent: 'c:x'}},
            {group: 'nodes', data: {id: 'c:x'}}, {group: 'nodes', data: {id: 't:a', parent: 'c:x'}},
            {group: 'nodes', data: {id: 'c:a'}}]).map(e => e.data.id)""")
        self.assertEqual(got, ["c:a", "c:x", "t:a", "t:b", "e:a"])

    def test_seeded_random_repeats_and_restores(self):
        a, b, same = self.run_js("""(() => { const r = Math.random;
            const a = withSeed(1, () => [Math.random(), Math.random()]);
            const b = withSeed(1, () => [Math.random(), Math.random()]);
            return [a, b, Math.random === r]; })()""")
        self.assertEqual(a, b)
        self.assertNotEqual(a[0], a[1])
        self.assertTrue(same)

    def test_new_node_goes_next_to_its_neighbour_without_moving_others(self):
        placed = {"a": {"x": 0, "y": 0, "w": 100, "h": 50}, "b": {"x": 300, "y": 0, "w": 100, "h": 50}}
        todo = [{"id": "n", "w": 100, "h": 50, "nb": ["b"]}, {"id": "m", "w": 100, "h": 50, "nb": ["n"]},
                {"id": "z", "w": 100, "h": 50, "nb": []}]
        got = self.run_js(f"placeNew({json.dumps(placed)}, {json.dumps(todo)})")
        self.assertEqual(set(got), {"n", "m", "z"})
        self.assertLess(abs(got["n"]["x"] - 300), 200)  # near b, not near a
        boxes = [(v["x"], v["y"]) for v in placed.values()] + [(p["x"], p["y"]) for p in got.values()]
        for i, (x1, y1) in enumerate(boxes):  # no two boxes overlap
            for x2, y2 in boxes[i + 1:]:
                self.assertTrue(abs(x1 - x2) >= 100 or abs(y1 - y2) >= 50, (x1, y1, x2, y2))
        self.assertGreater(got["z"]["x"], 350)  # no neighbours: right of the drawing
        again = self.run_js(f"placeNew({json.dumps(placed)}, {json.dumps(todo[::-1])})")
        self.assertEqual(got, again)  # input order does not matter

    def test_layouts_round_trip_and_reject_junk(self):
        got = self.run_js("""(() => { const ls = mem(), k = layoutKey('acme@m', 'types', '|0');
            saveLayout(ls, k, {'t:a': {x: 1.234, y: 2}, 't:b': {x: NaN, y: 0}});
            const back = loadLayout(ls, k);
            ls.setItem('bad', '{"__proto__": [1, 2], "t:c": ["1", 2], "t:d": [3, 4]}');
            const junk = loadLayout(ls, 'bad');
            ls.setItem('worse', 'not json');
            return [back, Object.getPrototypeOf(junk) === null, Object.keys(junk).sort(), loadLayout(ls, 'worse')]; })()""")
        back, no_proto, keys, worse = got
        self.assertEqual(back, {"t:a": {"x": 1.2, "y": 2}})
        self.assertTrue(no_proto)
        self.assertEqual(keys, ["__proto__", "t:d"])  # kept as plain data, no prototype change
        self.assertIsNone(worse)

    def test_keeps_only_recent_layouts_and_survives_a_full_store(self):
        got = self.run_js("""(() => { const ls = mem();
            ls.setItem('archplan.theme', 'dark');
            ls.setItem(LAYOUT_INDEX, JSON.stringify(['archplan.theme']));
            for (let i = 0; i < 20; i++) saveLayout(ls, layoutKey('p', 'types', 's' + i), {'t:a': {x: i, y: 0}});
            const kept = [...ls.m.keys()].filter(k => k.startsWith(LAYOUT_PREFIX)).length;
            let n = 0; const set = ls.setItem; ls.setItem = (k, v) => { if (k.startsWith(LAYOUT_PREFIX) && n++ < 3) throw new Error('quota'); set(k, v); };
            saveLayout(ls, layoutKey('p', 'types', 'new'), {'t:a': {x: 9, y: 9}});
            return [kept, ls.getItem('archplan.theme'), loadLayout(ls, layoutKey('p', 'types', 'new'))]; })()""")
        kept, theme, new = got
        self.assertEqual(kept, 16)
        self.assertEqual(theme, "dark")  # the index only ever names layout keys
        self.assertEqual(new, {"t:a": {"x": 9, "y": 9}})


if __name__ == "__main__":
    unittest.main()
