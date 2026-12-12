import json
import os
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from archplan import code, model, project  # noqa: E402
from test_archplan import call, serve_in_thread  # noqa: E402

MODEL = {
    "format": "archmodel/1",
    "components": {"order": {"name": "order", "path": "app/order"}},
    "files": {"app/order/service.py": {"component": "order"}, "app/order/big.py": {"component": "order"},
              "app/order/bin.dat": {"component": "order"}, "app/order/gone.py": {"component": "order"},
              "app/order/untracked.py": {"component": "order"}, "app/order/link.py": {"component": "order"},
              ".env": {"component": "order"}, "app/order/server.pem": {"component": "order"},
              "app/vendor/x.py": {"component": "order"}, "app/order/many.py": {"component": "order"}},
    "types": {"order.Service": {"name": "Service", "component": "order", "kind": "class",
                                "file": "app/order/service.py", "line": 3}},
    "dependencies": [{"from": "order", "to": "db", "evidence": ["app/order/repo.py:2"]}],
}
SERVICE = "import db\r\n\nclass Service:\x0c\u2028\x85\n    pass\n"


def git(root, *args):
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *args], cwd=root, check=True,
                   capture_output=True)


class CodeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "repo"
        self.env = unittest.mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(Path(self.tmp.name) / "cfg")})
        self.env.start()
        files = {"app/order/service.py": SERVICE, "app/order/repo.py": "x\ny\n", "app/order/bin.dat": "a\0b",
                 "app/order/big.py": "x" * (3 << 20), "app/order/gone.py": "", ".env": "SECRET=1\n",
                 "app/order/server.pem": "key", "app/vendor/x.py": "v\n", "outside.py": "o\n",
                 "app/order/many.py": "\n" * ((2 << 20) - 1)}
        for k, v in files.items():
            f = self.root / k
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(v, newline="")
        os.symlink(self.root / "outside.py", self.root / "app/order/link.py")
        if subprocess.run(["git", "--version"], capture_output=True).returncode != 0:
            self.skipTest("no git")
        git(self.root, "init", "-q")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "x")
        (self.root / "app/order/gone.py").unlink()
        (self.root / "app/order/untracked.py").write_text("u\n")
        self.p = project.init(self.root)
        cfg = json.loads((self.p.dir / "config.json").read_text())
        cfg["exclude"] = ["app/vendor"]
        (self.p.dir / "config.json").write_text(json.dumps(cfg))
        self.p = project.Project(self.root)
        (self.p.model_path).write_text(json.dumps(MODEL))
        self.c = code.Code(self.p)

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def status(self, path):
        try:
            self.c.read(path)
            return 200
        except code.CodeError as e:
            return e.status

    def test_named_paths(self):
        n = code.named_paths(MODEL)
        self.assertIn("app/order/service.py", n)
        self.assertIn("app/order/repo.py", n)  # from evidence, line cut off
        self.assertIsNone(code.norm("../x.py"))
        self.assertIsNone(code.norm("/etc/passwd"))
        self.assertIsNone(code.norm("C:\\x.py"))
        self.assertIsNone(code.norm("a\0b.py"))
        self.assertIsNone(code.norm("a/" * 600))
        self.assertIsNone(code.norm(["a.py"]))
        self.assertEqual(code.norm(".\\a\\b.py:12"), "a/b.py")

    def test_read_splits_on_newline_only(self):
        r = self.c.read("app/order/service.py")
        self.assertEqual(r["lines"], ["import db", "", "class Service:\x0c\u2028\x85", "    pass"])
        self.assertEqual(r["count"], 4)
        self.assertFalse(r["truncated"])
        self.assertEqual(self.c.read("./app/order/repo.py:2")["lines"], ["x", "y"])

    def test_worst_case_file(self):
        """The largest allowed file in its worst form, one empty line per byte:
        bounded in time and in the lines sent."""
        import time
        t = time.monotonic()
        r = self.c.read("app/order/many.py")
        self.assertLess(time.monotonic() - t, 2.0)
        self.assertTrue(r["truncated"])
        self.assertEqual(len(r["lines"]), code.MAX_LINES)
        self.assertEqual(r["count"], (2 << 20) - 1)

    def test_refusals(self):
        self.assertEqual(self.status("outside.py"), 404)            # not named by the model
        self.assertEqual(self.status("../etc/passwd"), 400)
        self.assertEqual(self.status("x" * 2000), 400)
        self.assertEqual(self.status(".env"), 403)                  # hidden
        self.assertEqual(self.status("app/order/server.pem"), 403)  # key file
        self.assertEqual(self.status("app/vendor/x.py"), 403)       # excluded
        self.assertEqual(self.status("app/order/untracked.py"), 403)
        self.assertEqual(self.status("app/order/gone.py"), 404)
        self.assertEqual(self.status("app/order/link.py"), 403)     # symlink
        self.assertEqual(self.status("app/order/big.py"), 413)
        self.assertEqual(self.status("app/order/bin.dat"), 415)

    def test_target_does_not_widen_allowlist(self):
        t = dict(MODEL, files={**MODEL["files"], "outside.py": {"component": "order"}})
        self.p.target_path.write_text(json.dumps(t))
        self.assertEqual(self.status("outside.py"), 404)
        self.assertIn("error", model.get_item(self.p, "file:outside.py#L1")["code"])

    def test_get_item(self):
        it = model.get_item(self.p, "file:app/order/service.py#L3")
        self.assertEqual(it["line"], 3)
        self.assertEqual(it["component"], "order")
        self.assertEqual(it["types"], ["order.Service"])
        self.assertEqual(it["code"]["start"], 1)
        self.assertIn("class Service:\x0c\u2028\x85", it["code"]["lines"])
        self.assertIn("error", model.get_item(self.p, "file:app/order/service.py#L99")["code"])

    def test_endpoint(self):
        import urllib.request
        srv, url = serve_in_thread(self.p)
        try:
            st, body = call(url, "/api/code?file=app%2Forder%2Fservice.py")
            self.assertEqual(st, 200)
            self.assertEqual(body["lines"][0], "import db")
            st, body = call(url, "/api/code?file=.env")
            self.assertEqual(st, 403)
            with urllib.request.urlopen(url + "/api/code?file=app/order/repo.py", timeout=5) as r:
                self.assertEqual(r.headers["Cross-Origin-Resource-Policy"], "same-origin")
                self.assertEqual(r.headers["X-Content-Type-Options"], "nosniff")
            for host in ("evil.com", "127.0.0.1.evil.com"):
                req = urllib.request.Request(url + "/api/code?file=app/order/repo.py", headers={"Host": host})
                with self.assertRaises(urllib.error.HTTPError) as e:
                    urllib.request.urlopen(req, timeout=5)
                self.assertEqual(e.exception.code, 403)
                e.exception.close()
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
