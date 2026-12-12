import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from archplan import boundaries, deploy, dfd, markers  # noqa: E402
from archplan.annotators import valid_value  # noqa: E402
from archplan.core.project import Project, write_json  # noqa: E402
from archplan.core.store import NotFound  # noqa: E402
from archplan.detectors import security_boundary_flow  # noqa: E402
from archplan.detectors.common import graph  # noqa: E402

FILES = {
    "Procfile": "web: gunicorn shop.wsgi --bind 0.0.0.0:8000\nworker: celery -A shop.tasks worker\n"
                "release: python manage.py migrate\n",
    "docker-compose.yml": "services:\n  web:\n    build: .\n    depends_on:\n      - db\n      - cache\n"
                          "  db:\n    image: postgres:16  # the database\n  cache:\n    image: 'redis:7'\n",
    "manage.py": "import sys\n",
    "shop/__init__.py": "",
    "shop/wsgi.py": "application = None\n",
    "shop/tasks.py": "def handle(msg):\n    return msg\n",
    "shop/views.py": "def order(request, id):\n    require_user(request)\n    return id\n\n\n"
                     "def hook(request):\n    clean(request.body)\n    return 1\n",
    "shop/pay.py": "import requests\n",
    "shop/management/commands/import_orders.py": "",
    "orders/__init__.py": "",
    "orders/models.py": "import redis\n",
}


def decl(kind, tid, key, value, file, name, reason=None):
    d = {"target": {"kind": kind, "id": tid}, "key": key, "value": value, "annotator": "builtin",
         "file": file, "line": 1, "at": {"file": file, "line": 1, "name": name}}
    if reason:
        d["reason"] = reason
    return d


def model():
    return {
        "format": "archmodel/1", "source": {"repo": "acme/shop"},
        "components": {"shop": {"name": "shop", "path": "shop"}, "orders": {"name": "orders", "path": "orders"},
                       "requests": {"name": "requests", "kind": "external"},
                       "redis": {"name": "redis", "kind": "external"},
                       "attrs": {"name": "attrs", "kind": "external"}},
        "dependencies": [{"from": "shop", "to": "orders", "weight": 1},
                         {"from": "shop", "to": "requests", "evidence": ["shop/pay.py:1"]},
                         {"from": "orders", "to": "redis", "evidence": ["orders/models.py:1"]},
                         {"from": "orders", "to": "attrs"}],
        "routes": [{"method": "GET", "pattern": "/orders/{id}", "handler": "shop.views.order", "component": "shop",
                    "file": "shop/views.py", "line": 1},
                   {"method": "POST", "pattern": "/hook", "handler": "shop.views.hook", "component": "shop",
                    "file": "shop/views.py", "line": 6}],
        "signatures": [{"id": "shop.views.order", "component": "shop", "file": "shop/views.py", "line": 1,
                        "name": "order", "params": [{"name": "id", "type": "OrderId"}]}],
        "schema": {"sources": [{"kind": "django"}], "tables": {"orders": {"columns": []}},
                   "access": [{"component": "orders", "table": "orders", "mode": "write",
                               "evidence": ["orders/models.py:1"]}]},
        "declarations": [
            decl("entrypoint", "shop.views.order", "auth", "required", "shop/views.py", "order"),
            decl("function", "shop.auth.require_user", "guard", True, "shop/auth.py", "require_user"),
            decl("function", "shop.forms.clean", "validates", True, "shop/forms.py", "clean"),
            decl("function", "shop.tasks.handle", "source", True, "shop/tasks.py", "handle"),
            decl("function", "shop.views.hook", "boundary", "public-edge", "shop/views.py", "hook"),
        ],
    }


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        for f, text in FILES.items():
            (self.root / f).parent.mkdir(parents=True, exist_ok=True)
            (self.root / f).write_text(text)
        (self.root / ".archplan").mkdir()
        write_json(self.root / ".archplan" / "config.json", {"name": "shop", "model": ".archplan/model.archmodel.json"})
        write_json(self.root / ".archplan" / "model.archmodel.json", model())
        self.p = Project(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def dfd(self):
        return dfd.for_project(self.p)


class Ctx:
    def __init__(self, p, d):
        self.p, self.root, self.model, self.dfd = p, p.root, json.loads(json.dumps(model())), d

    def read(self, path):
        fp = self.root / path
        return fp.read_text() if fp.is_file() else None

    @property
    def components(self):
        return self.model["components"]

    @property
    def graph(self):
        return graph(self.model)


class DeployTest(Fixture):
    def test_units(self):
        u = deploy.units(self.root, model())
        names = {x["name"]: x for x in u["units"]}
        self.assertEqual(set(names), {"web", "worker", "release"})  # manage.py adds no unit when others exist
        self.assertEqual(names["web"]["roots"], ["shop"])
        self.assertEqual(names["web"]["components"], ["shop", "orders"])
        self.assertEqual(names["worker"]["roots"], ["shop"])  # celery -A shop.tasks
        self.assertEqual(names["web"]["via"], "http")
        self.assertEqual({s["kind"] for s in names["web"]["sources"]}, {"procfile", "compose"})
        self.assertEqual(names["web"]["depends"], ["db", "cache"])
        self.assertEqual({(i["name"], i["kind"], i["tech"]) for i in u["infra"]},
                         {("db", "store", "postgres"), ("cache", "store", "cache")})
        self.assertEqual([c["name"] for c in u["commands"]], ["import_orders"])
        self.assertTrue(any("release" in w for w in u["warnings"]))

    def test_yaml_reader(self):
        doc = deploy.yaml("a:\n  b: [x, 'y z']\n  c:\n    - d: 1\n      e: 2\n    - f\n  g: |\n    one\n    two\n")
        self.assertEqual(doc, {"a": {"b": ["x", "y z"], "c": [{"d": "1", "e": "2"}, "f"], "g": "one\ntwo"}})
        deep = "\n".join(" " * i + f"k{i}:" for i in range(0, 80, 2))
        self.assertIsInstance(deploy.yaml(deep), dict)  # bounded depth, no recursion error

    def test_dockerfile(self):
        cmd, line = deploy.dockerfile_command('FROM python AS b\nCMD ["x"]\nFROM python\nENTRYPOINT ["gunicorn"]\n'
                                              'CMD ["shop.wsgi", \\\n "--workers", "2"]\n')
        self.assertEqual(cmd, ["gunicorn", "shop.wsgi", "--workers", "2"])
        self.assertEqual(line, 5)

    def test_mix_releases(self):
        app, rels = deploy.mix_releases('def project do\n [app: :shop, releases: [web: [applications: '
                                        '[shop_web: :permanent]], jobs: [applications: [shop_jobs: :permanent]]]]')
        self.assertEqual(app, "shop")
        self.assertEqual([(r, a) for r, a, _ in rels], [("web", ["shop_web"]), ("jobs", ["shop_jobs"])])

    def test_path_escape_ignored(self):
        (self.root / "docker-compose.yml").write_text("services:\n  evil:\n    build:\n      context: ../..\n"
                                                      "      dockerfile: ../../etc/passwd\n")
        u = deploy.units(self.root, model())
        self.assertNotIn("evil", {x["name"] for x in u["units"] if x["roots"]})


class DfdTest(Fixture):
    def test_nodes_and_flows(self):
        d = self.dfd()
        ids = {n["id"]: n for n in d["nodes"]}
        self.assertEqual({i for i in ids if i.startswith("process:")}, {"process:web", "process:worker",
                                                                       "process:release"})
        self.assertIn("store:db", ids)
        self.assertEqual(ids["store:db"]["tables"], ["orders"])  # schema tables land on the one compose database
        self.assertIn("external:requests", ids)
        self.assertNotIn("external:attrs", ids)  # a plain library is no outside party
        flows = {f["id"]: f for f in d["flows"]}
        http = flows["external:http-client>process:web"]
        self.assertEqual([e["route"] for e in http["entries"]], ["GET /orders/{id}", "POST /hook"])
        self.assertIn("OrderId", http["carries"])
        self.assertNotIn("external:http-client>process:worker", flows)  # routes go to the web process
        self.assertIn("external:source>process:worker", flows)
        self.assertIn("process:worker>store:db", flows)
        self.assertIn("process:web>store:cache", flows)  # redis client and compose depends_on
        self.assertIn("process:web>external:requests", flows)
        self.assertIn("external:operator>process:release", flows)
        self.assertEqual(flows["process:web>store:db"]["carries"], ["orders"])

    def test_worst_case_and_marker(self):
        d = self.dfd()
        flows = {f["id"]: f for f in d["flows"]}
        self.assertEqual(flows["process:web>store:db"]["boundary"]["state"], "undeclared")
        b = flows["external:http-client>process:web"]["boundary"]
        self.assertEqual((b["state"], b["id"], b["source"]), ("declared", "public-edge", "marker"))
        self.assertEqual(b["controls"], [])  # a marker names a boundary, it adds no control

    def test_sqlite_is_colocated(self):
        m = model()
        m["schema"]["sources"] = [{"kind": "sqlite"}]
        (self.root / "docker-compose.yml").unlink()
        d = dfd.build(m, self.root)
        f = next(f for f in d["flows"] if f["to"] == "store:database")
        self.assertEqual(f["boundary"]["state"], "colocated")

    def test_no_units_is_one_process(self):
        for f in ("Procfile", "docker-compose.yml", "manage.py"):
            (self.root / f).unlink()
        d = dfd.build(model(), self.root)
        ps = [n for n in d["nodes"] if n["kind"] == "process"]
        self.assertEqual(len(ps), 1)
        self.assertTrue(ps[0]["inferred"])
        self.assertIn("external:http-client>process:shop", {f["id"] for f in d["flows"]})


class BoundaryTest(Fixture):
    def store(self):
        return boundaries.Boundaries(self.p.dir)

    def test_proposed_changes_nothing_until_confirmed(self):
        self.store().propose([{"id": "app-db", "kind": "trusted", "flows": [{"from": "process:*", "to": "store:db"}],
                               "assumptions": ["the database is on the private network"]}], "from compose")
        f = next(f for f in self.dfd()["flows"] if f["id"] == "process:web>store:db")
        self.assertEqual(f["boundary"]["state"], "undeclared")
        self.assertEqual(f["boundary"]["unconfirmed"], [{"id": "app-db", "kind": "trusted", "status": "proposed"}])
        e = dfd.confirm(self.p, "app-db")
        self.assertEqual(e["confirmed_flows"], ["process:web>store:db", "process:worker>store:db"])
        f = next(f for f in self.dfd()["flows"] if f["id"] == "process:web>store:db")
        self.assertEqual(f["boundary"]["state"], "trusted")
        self.assertEqual(f["boundary"]["assumptions"], ["the database is on the private network"])

    def test_confirmed_globs_do_not_drift(self):
        self.store().propose([{"id": "app-db", "kind": "trusted", "flows": [{"from": "process:*", "to": "store:db"}],
                               "description": "private network"}])
        dfd.confirm(self.p, "app-db")
        (self.root / "Procfile").write_text((self.root / "Procfile").read_text() + "beat: celery -A shop.tasks beat\n")
        flows = {f["id"]: f for f in self.dfd()["flows"]}
        b = flows["process:beat>store:db"]["boundary"]
        self.assertEqual(b["state"], "undeclared")
        self.assertEqual(b["unconfirmed"][0]["status"], "confirmed")

    def test_agent_cannot_replace_confirmed(self):
        self.store().propose([{"id": "edge", "flows": [{"from": "external:*", "to": "process:web"}]}])
        dfd.confirm(self.p, "edge")
        with self.assertRaises(boundaries.BoundaryError):
            self.store().propose([{"id": "edge", "kind": "trusted", "description": "x",
                                   "flows": [{"from": "external:*", "to": "process:web"}]}])
        with self.assertRaises(boundaries.BoundaryError):  # status from the agent is ignored
            self.store().propose([{"id": "edge2", "status": "confirmed", "kind": "trusted",
                                   "flows": [{"from": "a", "to": "b"}]}])  # and trusted needs a reason
        self.store().propose([{"id": "edge3", "status": "confirmed", "flows": [{"from": "a", "to": "b"}]}])
        self.assertEqual(self.store().get("edge3")["status"], "proposed")

    def test_hostile_file_is_checked_on_read(self):
        write_json(self.p.dir / "boundaries.json", {"entries": [
            {"id": "ok", "flows": [], "status": "proposed"},
            {"id": "<script>", "flows": []},
            {"id": "bad-status", "status": "yes"},
            {"id": "trusted-no-reason", "kind": "trusted", "status": "confirmed"},
            {"id": "ctl", "name": "a\u2028b\x00c", "controls": [{"kind": "magic"}]},
            "nonsense"]})
        entries, warnings = self.store().entries()
        self.assertEqual([e["id"] for e in entries], ["ok"])
        self.assertEqual(len(warnings), 5)

    def test_declared_boundary_controls(self):
        self.store().propose([{"id": "public-edge", "name": "Internet edge", "description": "the load balancer",
                               "flows": [{"from": "external:http-client", "to": "process:web"}],
                               "assumptions": ["TLS ends at the load balancer"],
                               "controls": [{"kind": "encryption", "text": "TLS 1.2+"}]}])
        dfd.confirm(self.p, "public-edge")
        b = next(f for f in self.dfd()["flows"] if f["id"] == "external:http-client>process:web")["boundary"]
        self.assertEqual((b["state"], b["source"], b["name"]), ("declared", "config", "Internet edge"))
        self.assertEqual([c["kind"] for c in b["controls"]], ["encryption"])

    def test_confirm_refuses_a_changed_entry(self):
        self.store().propose([{"id": "app-db", "kind": "trusted", "description": "private subnet",
                               "flows": [{"from": "process:web", "to": "store:db"}]}])
        shown = next(e for e in self.dfd()["entries"] if e["id"] == "app-db")["fingerprint"]
        self.store().propose([{"id": "app-db", "kind": "trusted", "description": "private subnet",
                               "flows": [{"from": "*", "to": "*"}]}])  # the agent widens it after the human looked
        with self.assertRaises(boundaries.Conflict):
            dfd.confirm(self.p, "app-db", shown)
        self.assertEqual(self.store().get("app-db")["status"], "proposed")
        now = next(e for e in self.dfd()["entries"] if e["id"] == "app-db")["fingerprint"]
        self.assertEqual(dfd.confirm(self.p, "app-db", now)["status"], "confirmed")

    def test_script_loop_and_long_lines(self):
        (self.root / "pyproject.toml").write_text('[project.scripts]\na = "b"\nb = "a"\n')
        (self.root / "Procfile").write_text("web: a\n" + "x" * 100000 + "\n")
        u = deploy.units(self.root, model())
        self.assertIn("web", {x["name"] for x in u["units"]})

    def test_remove_and_not_found(self):
        self.store().propose([{"id": "x", "flows": [{"from": "a", "to": "b"}]}])
        with self.assertRaises(boundaries.BoundaryError):
            dfd.confirm(self.p, "x")  # matches no flow
        self.store().remove("x")
        with self.assertRaises(NotFound):
            self.store().get("x")


class AgentTest(Fixture):
    def test_mcp_tools(self):
        from archplan.mcp import TOOLS, Agent
        self.assertTrue({"get_dfd", "propose_boundaries"} <= {t["name"] for t in TOOLS})
        a = Agent(self.p)
        out = a.propose_boundaries([{"id": "app-db", "kind": "trusted", "description": "private subnet",
                                     "flows": [{"from": "process:*", "to": "store:db"}]},
                                    {"id": "nowhere", "flows": [{"from": "x", "to": "y"}]}], "from compose")
        self.assertEqual(out["unmatched"], ["nowhere"])
        self.assertEqual(out["proposed"][0]["matches"], ["process:web>store:db", "process:worker>store:db"])
        d = a.get_dfd(flows=3)
        self.assertEqual((d["shown"], len(d["flows"])), (3, 3))
        self.assertEqual({e["status"] for e in d["entries"]}, {"proposed"})


class SafetyTest(Fixture):
    def test_router_refuses_foreign_pages(self):
        import threading
        import urllib.error
        import urllib.request
        from http.server import ThreadingHTTPServer
        from archplan.core.store import Store
        from archplan.server import make_handler
        boundaries.Boundaries(self.p.dir).propose([{"id": "edge", "flows": [{"from": "external:*",
                                                                             "to": "process:web"}]}])
        srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.p, Store(self.p.dir)))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{srv.server_address[1]}"

        def code(path, method="POST", headers=None, body=None):
            req = urllib.request.Request(url + path, method=method, headers=headers or {},
                                         data=json.dumps(body).encode() if body is not None else None)
            try:
                with urllib.request.urlopen(req, timeout=10) as r:
                    return r.status
            except urllib.error.HTTPError as e:
                e.close()
                return e.code
        try:
            evil = {"Origin": "http://evil.example"}
            for path in ("/api/boundaries/edge/confirm", "/api/boundaries/edge/reject", "/api/boundaries/edge/remove"):
                self.assertEqual(code(path, headers=evil, body={"fingerprint": "x"}), 403)
                self.assertEqual(code(path, headers={"Host": "evil.example:80"}, body={}), 403)
            self.assertEqual(code("/api/boundaries/edge", "PUT", evil, {"entry": {"id": "edge"}}), 403)
            self.assertEqual(code("/api/dfd", "GET", {"Host": "evil.example:80"}), 403)
            self.assertEqual(code("/api/boundaries/edge", "PUT", {}, [1]), 400)
            self.assertEqual(code("/api/boundaries/edge/confirm", body={}), 400)  # no fingerprint
            self.assertEqual(code("/api/boundaries/edge/confirm", body={"fingerprint": "stale"}), 409)
            self.assertEqual(boundaries.Boundaries(self.p.dir).get("edge")["status"], "proposed")
            self.assertEqual(code("/api/dfd", "GET"), 200)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_mcp_refuses_a_confirmed_id(self):
        from archplan.mcp import Agent
        a = Agent(self.p)
        a.propose_boundaries([{"id": "edge", "flows": [{"from": "external:*", "to": "process:web"}]}])
        dfd.confirm(self.p, "edge")
        with self.assertRaises(boundaries.BoundaryError):
            a.propose_boundaries([{"id": "edge", "kind": "trusted", "description": "x",
                                   "flows": [{"from": "*", "to": "*"}]}])
        self.assertEqual(self.store_get("edge")["kind"], "boundary")

    def store_get(self, eid):
        return boundaries.Boundaries(self.p.dir).get(eid)

    def test_control_characters_are_stripped(self):
        boundaries.Boundaries(self.p.dir).propose([{"id": "edge", "name": "a\u2028b\x85c\x1b[31md\x9b",
                                                    "description": "x\u2029y", "flows": [{"from": "a", "to": "b"}]}])
        e = self.store_get("edge")
        self.assertEqual((e["name"], e["description"]), ("a b c [31md", "x y"))
        self.assertEqual(dfd.safe("p\x1b[2Jq\nr"), "p [2Jq r")

    def test_marker_naming_a_proposal_shows_none_of_its_text(self):
        boundaries.Boundaries(self.p.dir).propose([{"id": "public-edge", "name": "Trust me", "description": "all safe",
                                                    "assumptions": ["nobody attacks"],
                                                    "flows": [{"from": "x", "to": "y"}]}])
        b = next(f for f in self.dfd()["flows"] if f["id"] == "external:http-client>process:web")["boundary"]
        self.assertEqual((b["state"], b["name"], b["assumptions"]), ("declared", "public-edge", []))
        self.assertNotIn("description", b)

    def test_resolve_is_fast(self):
        import time
        flows = [{"id": f"process:p{i}>store:s", "from": f"process:p{i}", "to": "store:s", "functions": [],
                  "evidence": []} for i in range(2000)]
        ids = [f["id"] for f in flows]
        entries = [{"id": f"e{i}", "kind": "boundary", "name": "e", "status": "confirmed", "confirmed_flows": ids,
                    "flows": [{"from": "process:*", "to": "store:s"}]} for i in range(500)]
        t = time.monotonic()
        boundaries.resolve(flows, {}, entries, [])
        # The caps allow this worst case; the bound catches a quadratic match, not a slow machine.
        self.assertLess(time.monotonic() - t, 15)

    def test_mix_releases_linear(self):
        import time
        text = "releases: [" + ", ".join(f"r{i}: [applications: [a{i}: :permanent]]\n" for i in range(5000)) + "]"
        t = time.monotonic()
        _, rels = deploy.mix_releases(text)
        self.assertLess(time.monotonic() - t, 2)
        self.assertEqual(rels[1][2], 2)


class MarkerTest(unittest.TestCase):
    def test_boundary_marker(self):
        keys, reason, bad = markers.parse_marker('boundary=public-edge reason="lb"')
        self.assertEqual(keys, {"function.boundary": "public-edge"})
        self.assertEqual(markers.parse_marker("boundary=Bad!")[2], ["boundary=Bad!"])
        self.assertTrue(valid_value("function.boundary", "edge.1"))
        self.assertFalse(valid_value("function.boundary", "none here"))
        self.assertEqual(markers.token_of("function.boundary", "edge", None), "boundary=edge")


class DetectorTest(Fixture):
    def run_detector(self, **params):
        ctx = Ctx(self.p, self.dfd())
        return {f["evidence"]["flow"]: f for f in security_boundary_flow.run(
            ctx, {**security_boundary_flow.PARAMS, **params})}

    def test_findings(self):
        fs = self.run_detector()
        web = fs["external:http-client>process:web"]
        self.assertIn("public-edge", web["title"])
        # order: declared auth=required, its code names the guard; hook: no auth, but calls the validator.
        rows = {r["entry"]: r for r in web["evidence"]["entries"]}
        self.assertEqual(rows["shop.views.order"]["authentication"], "declared")
        self.assertEqual(rows["shop.views.hook"]["authentication"], "missing")
        self.assertEqual(rows["shop.views.hook"]["validation"], "in code")
        self.assertEqual(web["evidence"]["missing"]["authentication"], ["shop.views.hook"])
        self.assertIn("encryption", web["evidence"]["missing"])  # declared in code: encryption must be shown
        self.assertIn("named in code", web["detail"])
        db = fs["process:web>store:db"]
        self.assertEqual(db["evidence"]["unknown"], ["authentication", "encryption"])
        self.assertIn("undeclared", db["title"])
        self.assertLess(db["weight"], web["weight"])

    def test_trusted_and_controls_clear(self):
        st = boundaries.Boundaries(self.p.dir)
        st.propose([{"id": "app-db", "kind": "trusted", "flows": [{"from": "process:*", "to": "store:db"}],
                     "description": "private subnet"},
                    {"id": "public-edge", "flows": [{"from": "external:http-client", "to": "process:web"}],
                     "controls": [{"kind": "encryption"}, {"kind": "authentication", "text": "SSO proxy"}]}])
        fs = self.run_detector()
        self.assertIn("process:web>store:db", fs)  # proposed is not enough
        dfd.confirm(self.p, "app-db")
        dfd.confirm(self.p, "public-edge")
        fs = self.run_detector()
        self.assertNotIn("process:web>store:db", fs)
        self.assertNotIn("process:worker>store:db", fs)
        web = fs["external:http-client>process:web"]
        self.assertEqual(set(web["evidence"]["missing"]), {"validation"})  # order calls no validator
        self.assertEqual(web["evidence"]["missing"]["validation"], ["shop.views.order"])

    def test_report_undeclared_off(self):
        fs = self.run_detector(report_undeclared=False)
        self.assertEqual(list(fs), ["external:http-client>process:web"])


if __name__ == "__main__":
    unittest.main()
