import copy
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from archplan.core import targetops  # noqa: E402
from archplan.core.modelformat import dumps  # noqa: E402

HOSTILE = ['</script><img src=x onerror=alert(1)>', 'a"b\\c', 'x->y', 'line sep', 'nel\u0085x','emoji \U0001f600', '{[,]}:', '']

MODEL = {
    "format": "archmodel/1",
    "source": {"languages": ["go"]},
    "layers": [{"id": "web", "name": "Web"}],
    "components": {"web": {"name": "web", "layer": "web"}, "core": {"name": "core", "doc": "a\nb"}},
    "dependencies": [{"from": "web", "to": "core", "weight": 2, "evidence": ["x.go"]}],
    "policy": {"default": "allow", "rules": [{"from": "web", "to": "core", "effect": "deny"}]},
    "types": {"core.Order": {"name": "Order", "component": "core", "fields": [{"name": "n", "type": "int"}]}},
    "sequences": {"buy": {"title": "buy", "participants": ["web", "core"], "messages": [
        {"id": "m1", "from": "web", "to": "core", "label": "save()"},
        {"id": "m2", "from": "core", "to": "core", "label": "check()"}]}},
    "vocabulary": {"concepts": {"order": {"name": "Order", "owner": "core"}},
                   "components": {"core": {"uses": ["order"]}}, "usage": []},
    "notes": {"comp:web": "see"},
}


def hostile_model():
    m = copy.deepcopy(MODEL)
    for i, s in enumerate(HOSTILE):
        cid = s or "empty"
        m["components"][cid] = {"name": s, "doc": s}
        m["types"][f"{cid}.T{i}"] = {"name": s, "component": cid, "doc": s}
        m["dependencies"].append({"from": "web", "to": cid, "weight": 1})
        m["sequences"][cid] = {"title": s, "messages": [{"id": s or "e", "from": "web", "to": cid, "label": s}]}
        m["vocabulary"]["concepts"][cid] = {"name": s, "owner": cid}
    return m


def lookup(m, key):
    """targetops.get, also for ids the ops refuse (a line separator)."""
    try:
        return targetops.get(m, key)
    except ValueError:
        kind, _, rest = key.partition(":")
        if kind == "cedge":
            a, _, b = rest.partition("->")
            return next(d for d in m["dependencies"] if (d["from"], d["to"]) == (a, b))
        d = m
        for k in targetops.MAPS[kind]:
            d = d[k]
        return d[rest]


@unittest.skipUnless(shutil.which("node"), "needs node")
class ModelTextTest(unittest.TestCase):
    """The pane finds each item of the canonical text by its #39 key."""

    def run_js(self, text, expr):
        src = (ROOT / "src/archplan/static/index.html").read_text()
        body = src[src.index("// ---------- model text"):src.index("// ---------- end model text")]
        body = next(x for x in src.splitlines() if x.startswith("const esc = ")) + "\n" + body
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
            f.write(text)
        try:
            js = body + f"const text = require('fs').readFileSync({json.dumps(f.name)}, 'utf8');" \
                        f"console.log(JSON.stringify({expr}));"
            out = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=120)
        finally:
            Path(f.name).unlink()
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def spans(self, m):
        text = dumps(m)
        return text, self.run_js(text, "mtScan(text)")

    def check_items(self, m):
        """Each item key's span holds exactly that item, and every item of the
        model has a span."""
        text, spans = self.spans(m)
        by = {}
        for s in spans:
            by.setdefault(s["key"], s)
        # JS offsets count UTF-16 code units.
        u = text.encode("utf-16-le")
        sl = lambda a, b: u[2 * a:2 * b].decode("utf-16-le")
        for key, s in by.items():
            v = json.loads(sl(s["va"], s["b"]))
            if key.startswith("msg:"):
                seq = lookup(m, s["op"])
                self.assertIn(v, seq["messages"], key)
                continue
            self.assertEqual(v, lookup(m, key), key)
            if s["a"] != s["va"]:  # a map member: its key comes first
                self.assertTrue(sl(s["a"], s["va"]).rstrip().endswith(":"), key)
        want = {f"comp:{k}" for k in m["components"]} | {f"type:{k}" for k in m["types"]} \
            | {f"seq:{k}" for k in m["sequences"]} | {f"cedge:{d['from']}->{d['to']}" for d in m["dependencies"]} \
            | {f"concept:{k}" for k in m["vocabulary"]["concepts"]} \
            | {f"gloss:{k}" for k in m["vocabulary"]["components"]} | {"policy", "layers", "vocabulary:usage"}
        self.assertEqual(want - set(by), set())
        return text, spans

    def test_every_item_has_its_span(self):
        text, spans = self.check_items(MODEL)
        keys = [s["key"] for s in spans]
        self.assertIn("msg:buy:m1", keys)
        self.assertNotIn("comp:comp:web", keys)  # notes are not items

    def test_hostile_strings(self):
        self.check_items(hostile_model())

    def test_click_finds_innermost_item(self):
        text = dumps(MODEL)
        lines = text.split("\n")
        at = lambda needle: sum(len(x) + 1 for x in lines[:next(i for i, x in enumerate(lines) if needle in x)]) \
            + (len(lines[next(i for i, x in enumerate(lines) if needle in x)]) - len(lines[next(i for i, x in enumerate(lines) if needle in x)].lstrip()))
        got = self.run_js(text, "[" + ",".join(f"mtAt(mtScan(text), {at(n)})?.key ?? null" for n in (
            '"label": "check()"', '"title": "buy"', '"default": "allow"', '"format"', '"evidence"')) + "]")
        self.assertEqual(got, ["msg:buy:m2", "seq:buy", "policy", None, "cedge:web->core"])

    def test_item_text_is_the_item(self):
        text = dumps(MODEL)
        got = self.run_js(text, "Object.fromEntries(mtScan(text).map(s => [s.key, mtItemText(text, s)]))")
        self.assertEqual(json.loads(got["comp:core"]), MODEL["components"]["core"])
        self.assertEqual(got["comp:core"], json.dumps(MODEL["components"]["core"], indent=2, ensure_ascii=False))
        self.assertEqual(json.loads(got["policy"]), MODEL["policy"])

    def test_selection_keys(self):
        got = self.run_js("{}", "[mtSelKey({kind: 'comp', id: 'a'}, 'components', ''), mtSelKey({kind: 'tedge', id: 'has:x.A->y.B'}, 'types', ''),"
                                "mtSelKey({kind: 'cedge', id: 'a->b'}), mtSelKey({kind: 'msg', seq: 's', id: 'm'}),"
                                "mtSelKey(null, 'seq', 'buy'), mtSelKey(null, 'types', 'buy'), mtSelKey({kind: 'file', id: 'x'})]")
        self.assertEqual(got, ["comp:a", "type:x.A", "cedge:a->b", "msg:s:m", "seq:buy", None, None])

    def test_line_of_offset(self):
        got = self.run_js("ab\ncd\n\nef", "[0, 2, 3, 6, 7, 9].map(o => mtLineOf(mtLineStarts(text), o))")
        self.assertEqual(got, [0, 0, 1, 2, 3, 3])

    def test_bad_text_fails_cleanly(self):
        for bad in ('{"components": {"a": ', '{"components": {"a" 1}}', '[1, 2'):
            got = self.run_js(bad, "(() => { try { mtScan(text); return 'ok'; } catch (e) { return e.message.slice(0, 11); } })()")
            self.assertEqual(got, "not JSON at", bad)

    def test_large_model(self):
        m = copy.deepcopy(MODEL)
        for i in range(8000):
            m["components"][f"c{i}"] = {"name": f"c{i}", "path": f"internal/c{i}"}
            m["types"][f"c{i}.T"] = {"name": "T", "component": f"c{i}", "fields": [{"name": "x", "type": "int"}]}
            m["dependencies"].append({"from": f"c{i}", "to": f"c{(i * 7) % 8000}", "weight": 1})
        text = dumps(m)
        got = self.run_js(text, "(() => { const t = Date.now(), s = mtScan(text); mtLineStarts(text); return [s.length, Date.now() - t]; })()")
        self.assertGreater(got[0], 24000)
        self.assertLess(got[1], 5000)

    def test_lines_are_escaped(self):
        text = dumps(hostile_model())
        html = "".join(self.run_js(text, "mtLineStarts(text).map((_, i, s) => mtLineHTML(text, s, i, '', 2000))"))
        self.assertNotIn("<img", html)
        self.assertNotIn("<script", html)
        self.assertNotIn("</script", html)
        self.assertIn("&lt;/script&gt;&lt;img src=x onerror=alert(1)&gt;", html)

    def test_worst_case_item(self):
        # One huge item on one line: 6M characters of escaped backslashes and quotes.
        m = copy.deepcopy(MODEL)
        m["components"]["big"] = {"name": "big", "doc": '\\"' * 2_000_000}
        text = dumps(m)
        got = self.run_js(text, """(() => {
            const t = Date.now(), s = mtScan(text), st = mtLineStarts(text), big = s.find(x => x.key === 'comp:big');
            const i = mtLineOf(st, text.indexOf('"doc": "\\\\\\\\', big.va)), h = mtLineHTML(text, st, i, '', 2000);
            return [big.b - big.va, h.length, Date.now() - t]; })()""")
        self.assertGreater(got[0], 6_000_000)
        self.assertLess(got[1], 2000 * 6 + 200)  # the shown line is cut, whatever its length
        self.assertLess(got[2], 5000)


if __name__ == "__main__":
    unittest.main()
