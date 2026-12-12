import io
import json
import re
import unittest
import unittest.mock
from contextlib import redirect_stdout
from pathlib import Path

import os

from test_archplan import TempProject
from test_ci import EXPORT

from archplan import ci, cli, diagram, project

HOSTILE = 'x"]\n```\n<script>alert(1)</script> %%{init: {}}%% click n0 href "javascript:alert(1)" ‮evil​\'\\#60;'


def model(comps, deps, ext=()):
    return {"format": "archmodel/1",
            "components": {**{c: {"name": n, "path": p} for c, (n, p) in comps.items()},
                           **{c: {"name": c, "kind": "external"} for c in ext}},
            "dependencies": [{"from": a, "to": b, "weight": 1} for a, b in deps]}


OLD = model({"api": ("api", "src/api"), "store": ("store", "src/store"), "util": ("util", "src/util")},
            [("api", "store"), ("store", "util")])
NEW = model({"api": ("api", "src/api"), "store": ("store", "src/store"), "web": ("web", "src/web")},
            [("api", "store"), ("web", "api"), ("web", "requests")], ext=("requests",))


class BuildTest(unittest.TestCase):
    def test_one_model(self):
        g = diagram.build(OLD)
        self.assertEqual(set(g.nodes), {"api", "store", "util"})
        self.assertEqual(set(g.edges), {("api", "store"), ("store", "util")})
        self.assertEqual(g.counts(), {"same": 5})

    def test_diff(self):
        g = diagram.build(OLD, NEW)
        st = {c: n["status"] for c, n in g.nodes.items()}
        self.assertEqual(st, {"api": "same", "store": "same", "util": "removed", "web": "added"})
        self.assertEqual(g.edges[("web", "api")]["status"], "added")
        self.assertEqual(g.edges[("store", "util")]["status"], "removed")
        self.assertNotIn("requests", g.nodes)
        self.assertIn("requests", diagram.build(OLD, NEW, external=True).nodes)

    def test_rename_is_a_change(self):
        new = model({"api": ("api", "src/api"), "db": ("db", "src/store"), "util": ("util", "src/util")},
                    [("api", "db"), ("db", "util")])
        g = diagram.build(OLD, new)
        self.assertEqual({c: n["status"] for c, n in g.nodes.items()},
                         {"api": "same", "db": "changed", "util": "same"})
        self.assertEqual({e["status"] for e in g.edges.values()}, {"same"})

    def test_focus_and_collapse(self):
        m = model({"a": ("a", "src/a"), "a.x": ("x", "src/a/x"), "a.y": ("y", "src/a/y"), "b": ("b", "src/b"),
                   "c": ("c", "src/c")}, [("a.x", "b"), ("a.y", "a.x"), ("b", "c")])
        self.assertEqual(set(diagram.build(m, focus=["b"]).nodes), {"a.x", "b", "c"})
        self.assertEqual(set(diagram.build(m, focus=["a.*"], depth=0).nodes), {"a.x", "a.y"})
        with self.assertRaisesRegex(diagram.DiagramError, "did you mean .*a.x"):
            diagram.build(m, focus=["a.z"])
        g = diagram.build(m, collapse=True)
        self.assertEqual(set(g.nodes), {"a", "b", "c"})
        self.assertEqual(set(g.edges), {("a", "b"), ("b", "c")})

    def test_nesting_lifts_children_linked_to_ancestors(self):
        m = model({"a": ("a", "src/a"), "a.x": ("x", "src/a/x"), "a.y": ("y", "./src/a/y/"), "r": ("r", ".")},
                  [("a", "a.x")])
        g = diagram.build(m)
        par = diagram.nest(g)
        self.assertIsNone(par["a.x"])
        self.assertEqual(par["a.y"], "a")
        self.assertIsNone(par["r"])
        self.assertIn("\n    y = component 'y'", diagram.likec4(g))

    def test_size_cap(self):
        m = model({f"c{i}": (f"c{i}", f"src/c{i}") for i in range(20)}, [])
        diagram.check_size(diagram.build(m), 20)
        with self.assertRaisesRegex(diagram.DiagramError, "--collapse"):
            diagram.check_size(diagram.build(m), 19)


class EscapeTest(unittest.TestCase):
    def hostile(self):
        m = model({"evil": (HOSTILE, HOSTILE), "ok": ("ok", "src/ok")}, [("evil", "ok")])
        m["components"]["evil\n```"] = {"name": "id", "path": "src/id"}
        return diagram.build(m), diagram.build(OLD, m)

    def test_mermaid(self):
        for g in self.hostile():
            text = diagram.mermaid(g)
            self.assertNotIn("`", text)
            self.assertNotIn("<", text)
            self.assertNotIn("#", "".join(x for x in text.splitlines() if '["' in x))
            self.assertNotIn("%%", text)
            self.assertNotIn("‮", text)
            self.assertNotIn("​", text)
            for line in text.splitlines()[1:]:
                self.assertRegex(line, r'^  (n\d+\["[^"\n]*"\]|n\d+ (-->|==>|-\.->) n\d+|linkStyle \d+ [^"]+'
                                       r'|classDef \w+ [^"]+|class [n\d,]+ \w+)$')

    def test_svg(self):
        for g in self.hostile():
            text = diagram.svg(g)
            self.assertNotIn("<script", text)
            self.assertNotIn("‮", text)
            tags = set(re.findall(r"<(\w+)", text))
            self.assertLessEqual(tags, {"svg", "title", "rect", "defs", "marker", "path", "g", "text"})
            import xml.etree.ElementTree as ET
            ET.fromstring(text)

    def test_likec4(self):
        for g in self.hostile():
            text = diagram.likec4(g)
            self.assertNotIn("<script>alert(1)</script>'", text)
            for line in text.splitlines():
                self.assertEqual(line.count("'") % 2, 0, line)
                self.assertNotIn("\\", line)
            ids = re.findall(r"^\s*(\S+) = component", text, re.M)
            self.assertTrue(all(re.fullmatch(r"[a-z_][a-z0-9_]*", i) for i in ids), ids)
            self.assertEqual(len(ids), len(set(ids)))


class HostileModelTest(unittest.TestCase):
    def test_line_separators(self):
        for sep in ("\u0085", "\u2028", "\u2029", "\r", "\x00"):
            m = model({"a": (f"a{sep}b", "src/a")}, [])
            g = diagram.build(m)
            for text in (diagram.mermaid(g), diagram.svg(g), diagram.likec4(g)):
                self.assertNotIn(sep, text)
                self.assertIn("a b", text)

    def test_wrong_types(self):
        bad = [{"format": "archmodel/1", "components": [1, 2]},
               {"format": "archmodel/1", "components": {"a": {"name": 5, "path": ["x"]}}, "dependencies": "x"},
               model({"a": ("a", "a"), "b": ("b", "b")}, [("a", "b")]) | {"dependencies": [{"from": "a", "to": "b",
                                                                                          "weight": "many"}]},
               model({"a": ("a", "a")}, []) | {"dependencies": [{"from": ["a"], "to": "a"}]}]
        for m in bad:
            try:
                g = diagram.build(m, m, external=True)
            except diagram.DiagramError as e:
                self.assertIn("malformed", str(e))
            else:
                diagram.mermaid(g), diagram.svg(g), diagram.likec4(g)
        self.assertIn("no diagram", ci.change_diagram(bad[2], OLD, [])["note"])
        inf = json.loads('{"format": "archmodel/1", "components": {"a": {}, "b": {}}, '
                         '"dependencies": [{"from": "a", "to": "b", "weight": Infinity}]}')
        with self.assertRaisesRegex(diagram.DiagramError, "malformed"):
            diagram.build(inf)
        self.assertIn("no diagram", ci.change_diagram(OLD, inf, [])["note"])
        huge = {"format": "archmodel/1", "components": {f"c{i}": {} for i in range(diagram.MODEL_COMPONENTS + 1)}}
        with self.assertRaisesRegex(diagram.DiagramError, "too large"):
            diagram.build(huge)

    def test_worst_case_size_and_time(self):
        """The largest graph the command draws by default: 150 components, 600
        dependencies that span many layers, and labels at the length cap."""
        import time
        n = diagram.MAX_NODES
        comps = {f"c{i}": ("&" * 200 + str(i), f"src/{'d/' * 30}c{i}") for i in range(n)}
        deps = [(f"c{i}", f"c{j}") for i in range(n) for j in (i + 1, i + 7, i + 31, n - 1 - i) if j < n and j != i]
        deps = deps[:diagram.MAX_EDGES]
        m = model(comps, deps)
        t = time.monotonic()
        g = diagram.build(m, m)
        diagram.check_size(g)
        texts = [diagram.mermaid(g), diagram.svg(g), diagram.likec4(g)]
        took = time.monotonic() - t
        self.assertLess(took, 5, took)
        self.assertLess(max(len(x) for x in texts), 1_000_000)

    def test_large_nested_model_in_ci(self):
        """Folding and nesting work on the whole model before the cap."""
        import time
        n = 4000
        comps = {f"c{i}": (f"c{i}", "src/" + "/".join(f"c{j}" for j in range(i % 50 + 1)) + f"/x{i}")
                 for i in range(n)}
        old = model(comps, [(f"c{i}", f"c{i + 1}") for i in range(n - 1)])
        new = model(comps, [(f"c{i + 1}", f"c{i}") for i in range(n - 1)])
        t = time.monotonic()
        d = ci.change_diagram(old, new, [])
        self.assertLess(time.monotonic() - t, 5)
        self.assertIn("too many to draw", d["note"])


class LayoutTest(unittest.TestCase):
    def test_layers_and_cycles(self):
        m = model({c: (c, f"src/{c}") for c in "abcde"}, [("a", "b"), ("b", "c"), ("c", "a"), ("a", "d"),
                                                          ("a", "e"), ("d", "e")])
        g = diagram.build(m)
        labels = {c: c for c in g.nodes}
        boxes, routes, w, h = diagram.layout(g, labels)
        self.assertEqual(set(boxes), set(g.nodes))
        rows = {}
        for c, (x, y, bw) in boxes.items():
            rows.setdefault(y, []).append((x - bw / 2, x + bw / 2))
        for spans in rows.values():
            spans.sort()
            self.assertTrue(all(a[1] <= b[0] for a, b in zip(spans, spans[1:])))
        self.assertEqual(len(routes), len(g.edges))
        self.assertTrue(all(0 <= x <= w and 0 <= y <= h for _, _, pts in routes for x, y in pts))


class PngTest(unittest.TestCase):
    def test_missing_rasterizer(self):
        with unittest.mock.patch.object(diagram, "rasterizer", return_value=None):
            with self.assertRaisesRegex(diagram.DiagramError, "librsvg"):
                diagram.png("<svg/>", Path("/nonexistent/x.png"))


class CommandTest(TempProject):
    def run_ci(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), self.assertRaises(SystemExit) as e, unittest.mock.patch("sys.stderr", err), \
                unittest.mock.patch.dict(os.environ, {}):
            os.environ.pop("GITHUB_STEP_SUMMARY", None)
            cli.main(["ci", "--dir", str(self.root), *args])
        return e.exception.code, out.getvalue(), err.getvalue()

    def model(self, m):
        self.p.model_path.write_text(json.dumps(m))

    def setUp(self):
        super().setUp()
        self.p = project.init(self.root, export=EXPORT)
        self.model(OLD)

    def diagram(self, *args):
        out = io.StringIO()
        with redirect_stdout(out):
            cli.main(["diagram", "--dir", str(self.root), *args])
        return out.getvalue()

    def test_formats(self):
        self.assertTrue(self.diagram().startswith("flowchart TB"))
        out = Path(self.tmp.name) / "o" / "m.c4"
        with unittest.mock.patch("sys.stderr", io.StringIO()):
            self.diagram("-o", str(out))
            self.diagram("-o", str(out.with_suffix(".svg")))
        self.assertIn("views {", out.read_text())
        self.assertTrue(out.with_suffix(".svg").read_text().startswith("<svg"))
        with self.assertRaises(SystemExit), unittest.mock.patch("sys.stderr", io.StringIO()):
            self.diagram("--format", "png")
        with self.assertRaises(SystemExit), unittest.mock.patch("sys.stderr", io.StringIO()):
            self.diagram("--diff")
        self.p.target_path.write_text(json.dumps(NEW))
        self.assertIn("==>", self.diagram("--diff"))
        self.assertIn("web", self.diagram("--target"))
        base = Path(self.tmp.name) / "base.json"
        base.write_text(json.dumps(NEW))
        self.assertIn("-.->", self.diagram("--base-model", str(base)))

    def test_ci_summary(self):
        base = Path(self.tmp.name) / "base.json"
        base.write_text(json.dumps(OLD))
        self.model(NEW)
        summary, out = Path(self.tmp.name) / "s.md", Path(self.tmp.name) / "d"
        code, _, err = self.run_ci("--no-export", "--base-model", str(base), "--summary", str(summary),
                                   "--diagram-dir", str(out))
        self.assertIn(code, (0, 1), err)
        text = summary.read_text()
        self.assertIn("### Dependencies", text)
        block = text.split("```mermaid\n", 1)[1].split("```", 1)[0]
        self.assertIn("==>", block)
        self.assertIn("requests", block)       # external dependencies count in a PR
        for name in ("before", "after", "diff"):
            self.assertTrue((out / f"{name}.svg").is_file())
        code, js, _ = self.run_ci("--no-export", "--base-model", str(base), "--json")
        self.assertIn("flowchart", json.loads(js)["diagram"]["mermaid"])
        self.run_ci("--no-export", "--base-model", str(base), "--summary", str(summary), "--no-diagram")
        self.assertNotIn("mermaid", summary.read_text())

    def test_ci_symlinked_dir_refused(self):
        base = Path(self.tmp.name) / "base.json"
        base.write_text(json.dumps(OLD))
        self.model(NEW)
        link = self.root / "diagrams"
        link.symlink_to(Path(self.tmp.name))
        code, _, err = self.run_ci("--no-export", "--base-model", str(base), "--diagram-dir", str(link))
        self.assertEqual(code, 2)
        self.assertIn("symlink", err)
        code, _, err = self.run_ci("--no-export", "--base-model", str(base), "--diagram-dir", str(link / "sub"))
        self.assertEqual(code, 2)
        self.assertIn("symlink", err)
        self.assertFalse((Path(self.tmp.name) / "sub").exists())


class ChangeDiagramTest(unittest.TestCase):
    def test_neighbourhood_and_findings(self):
        d = ci.change_diagram(OLD, NEW, [{"components": ["web"]}])
        g = d["graph"]
        self.assertTrue(g.nodes["web"]["finding"])
        self.assertIn("⚠", diagram.mermaid(g))
        same = ci.change_diagram(OLD, OLD, [])
        self.assertEqual(same, {"same": True})
        self.assertIn("are the same as on the base", "\n".join(ci.diagram_section(same)))
        # Nothing changed, but the PR touched store: store and its dependencies.
        d = ci.change_diagram(OLD, OLD, [], touched=["store"])
        self.assertEqual(set(d["graph"].nodes), {"api", "store", "util"})
        self.assertIn("No dependency between components changed", "\n".join(ci.diagram_section(d)))
        self.assertEqual(ci.change_diagram(OLD, OLD, [], touched=["gone"]), {"same": True})
        # Too much context: the neighbours of touched are left out first.
        g, keep = diagram.changed(OLD, OLD, touched=["store"], fits=lambda g: len(g.nodes) <= 1)
        self.assertEqual(keep, {"store"})
        self.assertEqual(ci.diagram_json(same), {"same": True})
        self.assertIsNone(ci.change_diagram(None, OLD, []))

    def test_cap_collapses_then_notes(self):
        many = model({f"p.c{i}": (f"c{i}", f"src/p/c{i}") for i in range(40)} | {"p": ("p", "src/p"),
                     "q": ("q", "src/q")}, [])
        grown = json.loads(json.dumps(many))
        grown["dependencies"] = [{"from": f"p.c{i}", "to": "q", "weight": 1} for i in range(40)]
        d = ci.change_diagram(many, grown, [])
        self.assertTrue(d["collapsed"])
        self.assertEqual(set(d["graph"].nodes), {"p", "q"})
        wide = model({f"c{i}": (f"c{i}", f"src/c{i}") for i in range(40)}, [])
        w2 = json.loads(json.dumps(wide))
        w2["dependencies"] = [{"from": f"c{i}", "to": f"c{i + 1}", "weight": 1} for i in range(39)]
        d = ci.change_diagram(wide, w2, [])
        self.assertIn("too many to draw", d["note"])
        self.assertIn("too many to draw", "\n".join(ci.diagram_section(d)))


if __name__ == "__main__":
    unittest.main()
