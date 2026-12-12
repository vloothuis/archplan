import io
import json
import os
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from archplan import cli, project  # noqa: E402
from archplan.core.modelformat import canonical, dumps, loads  # noqa: E402

MODEL = {
    "format": "archmodel/1",
    "source": {"languages": ["python", "go"], "capabilities": ["types", "components", "calls"]},
    "layers": [{"id": "web", "name": "Web"}, {"id": "core", "name": "Core"}, {"id": "data", "name": "Data"}],
    "components": {"web": {"name": "web", "layer": "web"}, "core": {"name": "core", "layer": "core"},
                   "data": {"name": "data", "layer": "data"}},
    "dependencies": [{"from": "web", "to": "data", "weight": 1}, {"from": "core", "to": "data", "weight": 2},
                     {"from": "web", "to": "core", "weight": 3}],
    "policy": {"default": "deny", "rules": [{"from": "web", "to": "core", "effect": "allow"},
                                            {"from": "*", "to": "data", "effect": "allow"}]},
    "types": {"core.Order": {"name": "Order", "component": "core", "kind": "class",
                             "fields": [{"name": "zeta", "type": "int"}, {"name": "alpha", "type": "str"}],
                             "implements": ["core.Z", "core.A"], "uses": ["core.Z", "core.A"]},
              "core.A": {"name": "A", "component": "core"}, "core.Z": {"name": "Z", "component": "core"}},
    "sequences": {"buy": {"title": "buy", "participants": ["Caller", "web", "core", "data"], "messages": [
        {"id": "Caller>web:post#1", "from": "Caller", "to": "web", "label": "post()", "depth": 0},
        {"id": "web>core:save#1", "from": "web", "to": "core", "label": "save()", "depth": 1,
         "in": ["wrap", "handler"]},
        {"id": "core>data:insert#1", "from": "core", "to": "data", "label": "insert()", "depth": 2},
        {"id": "web>core:audit#1", "from": "web", "to": "core", "label": "audit()", "depth": 1}]}},
    "routes": [{"method": "GET", "pattern": "/z"}, {"method": "GET", "pattern": "/a"}],
    "vocabulary": {"concepts": {"order": {"name": "Order", "owner": "core", "terms": ["order", "basket"]}}},
    "notes": {"type:core.Order": "check this"},
}


def shuffled(x):
    """x with the keys of every object in reverse order."""
    if isinstance(x, dict):
        return {k: shuffled(x[k]) for k in reversed(list(x))}
    if isinstance(x, list):
        return [shuffled(v) for v in x]
    return x


class CanonicalTest(unittest.TestCase):
    def test_idempotent(self):
        once = dumps(MODEL)
        self.assertEqual(dumps(loads(once)), once)
        self.assertEqual(dumps(json.loads(dumps(json.loads(once)))), once)

    def test_key_order_does_not_matter(self):
        self.assertEqual(dumps(shuffled(MODEL)), dumps(MODEL))
        self.assertEqual(list(json.loads(dumps(shuffled(MODEL)))), list(MODEL))

    def test_text_shape(self):
        text = dumps({"format": "archmodel/1", "notes": {"x": "é"}})
        self.assertTrue(text.endswith("}\n") and not text.endswith("\n\n"))
        self.assertIn('\n  "notes": {\n    "x": "é"\n  }', text)

    def test_meaningful_order_is_kept(self):
        out = json.loads(dumps(shuffled(MODEL)))
        seq = out["sequences"]["buy"]
        self.assertEqual([m["id"] for m in seq["messages"]], [m["id"] for m in MODEL["sequences"]["buy"]["messages"]])
        self.assertEqual(seq["participants"], ["Caller", "web", "core", "data"])
        self.assertEqual(seq["messages"][1]["in"], ["wrap", "handler"])
        self.assertEqual([x["id"] for x in out["layers"]], ["web", "core", "data"])
        self.assertEqual([f["name"] for f in out["types"]["core.Order"]["fields"]], ["zeta", "alpha"])
        self.assertEqual(out["policy"]["rules"], MODEL["policy"]["rules"])
        self.assertEqual(out["routes"], MODEL["routes"])
        self.assertEqual(out["vocabulary"]["concepts"]["order"]["terms"], ["order", "basket"])

    def test_set_like_lists_are_sorted(self):
        out = json.loads(dumps(MODEL))
        self.assertEqual([(d["from"], d["to"]) for d in out["dependencies"]],
                         [("core", "data"), ("web", "core"), ("web", "data")])
        self.assertEqual(out["types"]["core.Order"]["implements"], ["core.A", "core.Z"])
        self.assertEqual(out["source"]["capabilities"], ["calls", "components", "types"])

    def test_sort_is_stable_for_equal_entries(self):
        deps = [{"from": "a", "to": "b", "weight": 2}, {"from": "a", "to": "b", "weight": 1}]
        self.assertEqual(canonical({"dependencies": deps})["dependencies"], deps)

    def test_no_content_is_lost(self):
        m = {k: v for k, v in MODEL.items() if k not in ("dependencies", "source", "types")}
        self.assertEqual(canonical(shuffled(m)), m)

    def test_whole_floats_become_integers(self):
        out = canonical({"dependencies": [{"from": "a", "to": "b", "weight": 2.0}], "x": 0.5, "b": True})
        self.assertIs(type(out["dependencies"][0]["weight"]), int)
        self.assertEqual(out["x"], 0.5)
        self.assertIs(out["b"], True)

    def test_strict_parse(self):
        for bad in ('{"a": 1, "a": 2}', '{"a": NaN}', '{"a": Infinity}', "[" * 100000):
            with self.assertRaises(ValueError):
                loads(bad)

    def test_deep_nesting_is_a_value_error(self):
        for depth in (300, 600, 900, 2000):
            try:
                dumps({"x": loads("[" * depth + "]" * depth)})
            except ValueError:
                pass  # a RecursionError would fail the test

    def test_large_model_is_fast(self):
        m = {"format": "archmodel/1",
             "components": {f"c{i}": {"name": f"c{i}"} for i in range(2000)},
             "dependencies": [{"from": f"c{i % 2000}", "to": f"c{(i * 7) % 2000}", "weight": 1}
                              for i in range(100000, 0, -1)],
             "types": {f"t{i}": {"name": f"t{i}", "uses": [f"t{j}" for j in range(20, 0, -1)]}
                       for i in range(20000)}}
        start = time.monotonic()
        text = dumps(m)
        self.assertLess(time.monotonic() - start, 30)
        self.assertEqual(len(text), len(json.dumps(m, indent=2, ensure_ascii=False)) + 1)


class CommandTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err), self.assertRaises(SystemExit) as e:
            cli.main(list(args))
        return e.exception.code, out.getvalue(), err.getvalue()

    def test_check_and_format(self):
        f = self.dir / "m.json"
        f.write_text(json.dumps(shuffled(MODEL)))
        code, out, _ = self.run_cli("model", "check", str(f))
        self.assertEqual(code, 1)
        self.assertIn("not in canonical form", out)
        code, out, _ = self.run_cli("model", "format", str(f))
        self.assertEqual((code, out), (0, dumps(MODEL)))
        self.assertEqual(self.run_cli("model", "format", "--write", str(f))[0], 0)
        self.assertEqual(f.read_text(), dumps(MODEL))
        code, out, _ = self.run_cli("model", "check", "--json", str(f))
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out)[0]["canonical"])

    def test_unreadable(self):
        f = self.dir / "dup.json"
        f.write_text('{"format": "archmodel/1", "format": "archmodel/1"}')
        code, _, err = self.run_cli("model", "check", str(f))
        self.assertEqual(code, 2)
        self.assertIn("duplicate key", err)
        link = self.dir / "link.json"
        os.symlink(self.dir / "dup.json", link)
        self.assertEqual(self.run_cli("model", "format", "--write", str(link))[0], 2)
        self.assertTrue(link.is_symlink())


class WriterTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "pyproject.toml").write_text("[project]\nname = 'shop'\n")
        for pkg in ("shop", "shop/orders", "shop/billing"):
            (self.root / pkg).mkdir(exist_ok=True)
            (self.root / pkg / "__init__.py").write_text("")
        (self.root / "shop/orders/model.py").write_text("from shop.billing import pay\n")
        (self.root / "shop/billing/pay.py").write_text("def pay(): pass\n")

    def tearDown(self):
        self.tmp.cleanup()

    def test_export_and_save_target_write_canonical_bytes(self):
        p = project.init(self.root)
        with redirect_stderr(io.StringIO()):
            p.export()
        text = p.model_path.read_text()
        self.assertEqual(dumps(loads(text)), text)
        etag = project.etag(p.model_path)
        self.assertFalse(project.write_model(p.model_path, loads(text)))
        self.assertEqual(project.etag(p.model_path), etag)
        p.save_target(shuffled(MODEL), "editor", etag)
        self.assertEqual(p.target_path.read_text(), dumps(MODEL))
        p.save_target(MODEL, "agent")
        self.assertEqual(p.target_path.read_text(), dumps(MODEL))


if __name__ == "__main__":
    unittest.main()
