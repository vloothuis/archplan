"""Subprojects and scope (docs/subprojects.md): config validation, assignment
of components, layers per subproject and the crossing detector."""

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from archplan.core import merge  # noqa: E402
from archplan.core.grouping import apply  # noqa: E402
from archplan.core.subprojects import SubprojectError, assign, in_scope, specs_of  # noqa: E402
from archplan.detectors.boundaries_crossing import crossing_findings  # noqa: E402
from archplan.detectors.layers_upward import layer_findings  # noqa: E402


def comp(path, **kw):
    return {"name": path.rsplit("/", 1)[-1], "path": path, "kind": "internal", **kw}


def model():
    """A repository like halyard: a Go server and client, a TypeScript client."""
    return {"format": "archmodel/1", "source": {}, "layers": [],
            "components": {"go/server/hub": comp("go/server/hub"), "go/server/api": comp("go/server/api"),
                           "go/client": comp("go/client"), "ts/src": comp("ts/src"),
                           "tools": comp("tools"), "ext": {"name": "ext", "kind": "external", "subproject": "x"}},
            "files": {"go/server/hub/hub.go": {"component": "go/server/hub"},
                      "go/server/api/api.go": {"component": "go/server/api"},
                      "go/client/c.go": {"component": "go/client"},
                      "ts/src/index.ts": {"component": "ts/src"}, "ts/src/x.tsx": {"component": "ts/src"}},
            "dependencies": [{"from": "go/client", "to": "go/server/hub", "weight": 2,
                              "evidence": ["go/client/c.go:3"]},
                             {"from": "go/server/api", "to": "go/server/hub", "weight": 1},
                             {"from": "tools", "to": "go/client", "weight": 1}]}


CONFIG = {"subprojects": {
    "spec": {"kind": "spec", "match": ["spec/**"]},
    "go-server": {"name": "Go server", "match": ["go/server/**"], "kind": "server", "implements": "spec"},
    "go-client": {"name": "Go client", "match": ["go/client/**"], "kind": "client", "implements": "spec"},
    "ts": {"match": ["ts/**"], "kind": "client", "uses": ["go-client"]}}}


class Tmp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()


class ConfigTest(unittest.TestCase):
    def bad(self, sub, part):
        with self.assertRaises(SubprojectError) as e:
            specs_of({"subprojects": sub})
        self.assertIn(part, str(e.exception))

    def test_rejected_values(self):
        self.bad([], "must be an object")
        self.bad({"bad id": {}}, "subproject id")
        self.bad({"a": {"kind": "daemon"}}, "kind")
        self.bad({"a": {"name": "x" * 101}}, "name")
        self.bad({"a": {"doc": 3}}, "doc")
        self.bad({"a": {"match": ["../etc/**"]}}, "without '..'")
        self.bad({"a": {"match": ["/abs/**"]}}, "relative")
        self.bad({"a": {"match": ["x"] * 21}}, "at most 20")
        self.bad({"a": {"shell": "rm"}}, "unknown keys")
        self.bad({str(i): {} for i in range(33)}, "at most 32")

    def test_unknown_references(self):
        with self.assertRaises(SubprojectError):
            assign(model(), {"subprojects": {"a": {"uses": ["nope"]}}}, Path("."))
        with self.assertRaises(SubprojectError):
            assign(model(), {"subprojects": {"a": {"implements": "b"}, "b": {"kind": "library"}}}, Path("."))

    def test_no_config_no_change(self):
        m = model()
        del m["components"]["ext"]["subproject"]
        self.assertFalse(assign(m, {}, Path(".")))
        self.assertNotIn("subprojects", m)
        self.assertFalse(any("subproject" in v for v in m["components"].values()))


class AssignTest(Tmp):
    def test_assignment(self):
        m = model()
        self.assertTrue(assign(m, CONFIG, self.root))
        c = m["components"]
        self.assertEqual(c["go/server/hub"]["subproject"], "go-server")
        self.assertEqual(c["go/client"]["subproject"], "go-client")
        self.assertEqual(c["ts/src"]["subproject"], "ts")
        self.assertNotIn("subproject", c["tools"])
        self.assertNotIn("subproject", c["ext"])
        s = m["subprojects"]
        self.assertEqual(list(s), ["spec", "go-server", "go-client", "ts"])
        self.assertEqual(s["go-server"]["components"], 2)
        self.assertEqual(s["ts"]["languages"], ["typescript"])
        self.assertEqual(s["spec"]["components"], 0)
        self.assertEqual(s["go-server"]["implements"], "spec")

    def test_path_when_no_files(self):
        m = model()
        m["components"]["go/server/empty"] = comp("go/server/empty")
        assign(m, CONFIG, self.root)
        self.assertEqual(m["components"]["go/server/empty"]["subproject"], "go-server")

    def test_majority_of_files(self):
        m = model()
        m["files"]["go/server/hub/gen.ts"] = {"component": "ts/src"}
        assign(m, CONFIG, self.root)
        self.assertEqual(m["components"]["ts/src"]["subproject"], "ts")

    def test_prefix_tags(self):
        a = {"format": "archmodel/1", "components": {"lib": comp("ts/lib")}, "dependencies": []}
        b = {"format": "archmodel/1", "components": {"lib": comp("ex/lib")}, "dependencies": []}
        m = merge.merge([({"cmd": "a", "prefix": "ts"}, a), ({"cmd": "b", "prefix": "ex"}, b)])
        self.assertEqual(m["components"]["ts/lib"]["subproject"], "ts")
        assign(m, {}, self.root)
        self.assertEqual(sorted(m["subprojects"]), ["ex", "ts"])
        self.assertEqual(m["subprojects"]["ex"]["kind"], "other")
        # config wins over the prefix
        assign(m, {"subprojects": {"all": {"match": ["**"]}}}, self.root)
        self.assertEqual(m["components"]["ex/lib"]["subproject"], "all")

    def test_scope(self):
        m = model()
        assign(m, CONFIG, self.root)
        self.assertIsNone(in_scope(m, None))
        self.assertEqual(in_scope(m, "go-server"), {"go/server/hub", "go/server/api"})
        with self.assertRaises(ValueError) as e:
            in_scope(m, "nope")
        self.assertIn("go-client", str(e.exception))


class LayersTest(Tmp):
    def test_layers_per_subproject(self):
        m = model()
        cfg = {**CONFIG, "layers": [{"name": "api", "components": ["*"], "subproject": "go-server"},
                                    {"name": "core", "components": ["*"], "subproject": "go-client"}]}
        apply(m, cfg, self.root)
        c = m["components"]
        self.assertEqual(c["go/server/hub"]["layer"], "api")
        self.assertEqual(c["go/client"]["layer"], "core")
        self.assertNotIn("layer", c["ts/src"])
        self.assertEqual(m["layers"][0], {"id": "api", "name": "api", "subproject": "go-server"})

    def test_upward_ignores_crossings(self):
        m = model()
        assign(m, CONFIG, self.root)
        prof = {"layers": [{"name": "top", "components": ["go/server/hub"]},
                           {"name": "bottom", "components": ["go/client", "go/server/api"]}]}
        # go/client -> go/server/hub crosses subprojects: not upward.
        # go/server/api -> go/server/hub is upward within go-server.
        fs = layer_findings(prof, m)
        self.assertTrue(fs)
        self.assertTrue(all("go/client" not in f["components"] for f in fs))


class LimitsTest(Tmp):
    def test_layer_subproject_checked(self):
        from archplan.core.grouping import GroupingError
        for sub in ("nope", "bad id", 3):
            with self.assertRaises(GroupingError):
                apply(model(), {**CONFIG, "layers": [{"name": "x", "components": ["*"], "subproject": sub}]},
                      self.root)

    def test_modelcheck_layer_subproject(self):
        from archplan import modelcheck
        m = {"format": "archmodel/1", "layers": [{"id": "a", "name": "a", "subproject": "<b>"}], "components": {}}
        self.assertTrue(any("subproject" in e for e in modelcheck.check(m)["errors"]))

    def test_worst_case_matching_is_bounded(self):
        """The total of 100 long wildcard patterns against 5 000 deep files."""
        import time
        pats = ["/".join(["*a*b*c*"] * 60)[:500] for _ in range(20)]
        cfg = {"subprojects": {f"s{i}": {"match": pats} for i in range(5)}}
        m = {"format": "archmodel/1", "components": {}, "files": {}}
        for i in range(500):
            c = f"pkg{i}"
            m["components"][c] = comp(c)
            for j in range(10):
                m["files"][f"{c}/" + "/".join(["abcabc"] * 20) + f"/f{j}.go"] = {"component": c}
        t = time.monotonic()
        assign(m, cfg, self.root)
        self.assertLess(time.monotonic() - t, 8)
        with self.assertRaises(SubprojectError):
            specs_of({"subprojects": {f"s{i}": {"match": pats} for i in range(6)}})


class CrossingTest(Tmp):
    def test_crossing(self):
        m = model()
        assign(m, CONFIG, self.root)
        fs = crossing_findings(m, None)
        self.assertEqual([f["evidence"]["from_subproject"] for f in fs], ["go-client"])
        self.assertEqual(fs[0]["evidence"]["to_subproject"], "go-server")

    def test_uses_allows(self):
        m = model()
        m["dependencies"].append({"from": "ts/src", "to": "go/client", "weight": 1})
        assign(m, CONFIG, self.root)
        self.assertNotIn("ts", [f["evidence"]["from_subproject"] for f in crossing_findings(m, None)])

    def test_policy_denied_left_to_policy(self):
        m = model()
        assign(m, CONFIG, self.root)
        target = {"policy": {"default": "allow", "rules": [{"from": "go/client", "to": "go/server/hub",
                                                            "effect": "deny"}]}}
        self.assertEqual(crossing_findings(m, target), [])


class ProjectTest(Tmp):
    """Export with config subprojects, then the agent tools with a scope."""

    def test_export_and_agent_scope(self):
        import json
        from archplan import project
        from archplan.mcp import Agent
        files = {"server/__init__.py": "", "server/hub/__init__.py": "class Hub:\n    pass\n",
                 "server/api/__init__.py": "from server.hub import Hub\n",
                 "client/__init__.py": "", "client/conn/__init__.py": "from server.hub import Hub\nclass Conn:\n    pass\n"}
        for f, text in files.items():
            (self.root / f).parent.mkdir(parents=True, exist_ok=True)
            (self.root / f).write_text(text)
        (self.root / "pyproject.toml").write_text("[project]\nname = \"x\"\n")
        p = project.init(self.root, export="archplan export-python -o {out}")
        cfg = json.loads((p.dir / "config.json").read_text())
        cfg["subprojects"] = {"server": {"match": ["server/**"], "kind": "server"},
                              "client": {"match": ["client/**"], "kind": "client"}}
        (p.dir / "config.json").write_text(json.dumps(cfg))
        p = project.Project(self.root)
        p.export()
        m = json.loads(p.model_path.read_text())
        self.assertEqual(m["components"]["client.conn"]["subproject"], "client")
        a = Agent(p)
        self.assertEqual(a.status()["subprojects"]["server"]["kind"], "server")
        self.assertEqual({x["anchor"] for x in a.find("hub", scope="client")}, set())
        self.assertIn("comp:server.hub", {x["anchor"] for x in a.find("hub", scope="server")})
        self.assertIn("type:client.conn.Conn", {x["anchor"] for x in a.find("conn", scope="client")})
        f = a.get_findings(scope="client", state="all")
        self.assertIn("boundaries.subproject_crossing", {x["kind"] for x in f["findings"]})
        self.assertIn("outside_scope", f)
        with self.assertRaises(ValueError):
            a.find("hub", scope="nope")
        for bad in (0, [], False, {"x": 1}):
            with self.assertRaises(ValueError):
                a.get_findings(scope=bad)
        self.assertEqual(a.find("hub", scope=""), a.find("hub"))
        import subprocess
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        subprocess.run(["git", "add", "-A"], cwd=self.root, check=True)
        subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "x"], cwd=self.root,
                       check=True)
        h = a.get_hotspots(scope="client")
        self.assertTrue(all(x["component"].startswith("client") for x in h["hotspots"]))
        self.assertTrue(h["hotspots"])
        with self.assertRaises(ValueError):
            a.get_hotspots(scope="nope")
        self.assertNotIn("outside_scope", a.get_findings())


if __name__ == "__main__":
    unittest.main()
