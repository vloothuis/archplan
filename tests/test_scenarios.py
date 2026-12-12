import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from archplan.scenarios import scenarios  # noqa: E402
from test_security import Ctx, decl, model, msg  # noqa: E402


def verdicts(m):
    s = scenarios(Ctx(m))["sequences"]
    return {sid: [r["verdict"] for r in x["requests"]] for sid, x in s.items()}


class ScenarioTest(unittest.TestCase):
    def test_verdicts_follow_the_detectors(self):
        m = model()
        self.assertEqual(verdicts(m), {"get-order": ["allowed"], "list-orders": ["unguarded"],
                                       "export": ["unguarded"], "health": ["exempt"]})
        r = scenarios(Ctx(m))
        self.assertEqual(r["entries"]["internal/web/orders.go:getOrder"]["missing"], ["refusal"])
        self.assertEqual(r["entries"]["internal/web/orders.go:getOrder"]["component"], "web")
        self.assertEqual(r["entries"]["internal/web/orders.go:listOrders"]["missing"], [])
        # marks by position: the guard call
        self.assertEqual(r["sequences"]["get-order"]["marks"], {"0": ["entry"], "1": ["guard:both"]})

    def test_refusal_clears_missing(self):
        m = model()
        m["sequences"]["get-order-anon"] = {"title": "get order", "entry": "internal/web.(*App).getOrder", "messages": [
            msg("Caller", "web", "(*App).getOrder(w, r)", 0),
            {**msg("web", "internal/auth.Verifier", "(*Verifier).VerifySubject(ctx, raw)", 1), "outcome": "error"}]}
        r = scenarios(Ctx(m))
        self.assertEqual([x["verdict"] for x in r["sequences"]["get-order-anon"]["requests"]], ["refused"])
        self.assertEqual(r["sequences"]["get-order-anon"]["marks"]["1"], ["guard:both", "refused"])
        self.assertEqual(r["entries"]["internal/web/orders.go:getOrder"]["missing"], [])
        self.assertEqual(r["entries"]["internal/web/orders.go:getOrder"]["sequences"], ["get-order", "get-order-anon"])

    def test_refusal_by_another_call_is_not_a_denial(self):
        m = model()
        m["sequences"]["get-order"]["messages"][2]["outcome"] = "raise"
        self.assertEqual(verdicts(m)["get-order"], ["allowed"])

    def test_authz_needs_an_authz_guard(self):
        m = model()
        m["declarations"][0]["value"] = "authn"
        m["declarations"][1]["value"] = "authz"
        self.assertEqual(verdicts(m)["get-order"], ["unguarded"])
        m["declarations"][0]["value"] = "authz"
        self.assertEqual(verdicts(m)["get-order"], ["allowed"])

    def test_off_failed_and_turned_away(self):
        m = model()
        m["sequences"]["list-orders"]["guards"] = "off"
        m["sequences"]["get-order"]["title"] = "gets an order (failed)"
        m["sequences"]["export"]["messages"].insert(1, {**msg("web", "web", "checkMethod(r)", 1), "outcome": "status:405"})
        self.assertEqual(verdicts(m), {"get-order": ["failed"], "list-orders": ["off"],
                                       "export": ["turned away"], "health": ["exempt"]})

    def test_plain_without_guards(self):
        m = model()
        m["declarations"] = [d for d in m["declarations"] if d["key"] != "guard"]
        self.assertEqual(set(v for vs in verdicts(m).values() for v in vs), {"plain", "exempt"})

    def test_two_requests_in_one_sequence(self):
        m = model()
        m["sequences"]["both"] = {"title": "both", "messages": [
            msg("Caller", "web", "(*App).getOrder(w, r)", 0),
            msg("web", "internal/auth.Verifier", "(*Verifier).VerifySubject(ctx, raw)", 1),
            msg("Caller", "web", "(*App).listOrders(w, r)", 0),
            msg("web", "orders", "List()", 1)]}
        r = scenarios(Ctx(m))["sequences"]["both"]["requests"]
        self.assertEqual([(x["entry"], x["verdict"], x["first"], x["last"]) for x in r],
                         [("internal/web/orders.go:getOrder", "allowed", 0, 1),
                          ("internal/web/orders.go:listOrders", "unguarded", 2, 3)])

    def test_concerns(self):
        m = model()
        m["declarations"] += [
            decl("function", "internal/orders/store.go:Find", "sink", "read", file="internal/orders/store.go"),
            decl("function", "internal/orders/store.go:Save", "sink", "write", file="internal/orders/store.go"),
            decl("function", "internal/orders/query.go:Raw", "interprets", "sql", file="internal/orders/query.go"),
            decl("function", "nowhere/x.go:Y", "validates", True, file="nowhere/x.go")]
        m["routes"] = [{"method": "GET", "pattern": "/orders/{id}", "file": "internal/web/orders.go", "line": 3}]
        c = scenarios(Ctx(m))["concerns"]
        self.assertEqual([x["kind"] for x in c["orders"]], ["sink", "interprets"])
        self.assertEqual(c["orders"][0]["values"], ["read", "write"])
        self.assertEqual([x["kind"] for x in c["auth"]], ["guard"])
        web = {x["kind"]: x for x in c["web"]}
        self.assertEqual(list(web), ["entry"])
        self.assertIn("GET /orders/{id}", [i["name"] for i in web["entry"]["items"]])
        self.assertEqual(web["entry"]["values"], ["required", "none"])
        self.assertNotIn("nowhere", c)
        # hostile values from the model: a line that is not a number is dropped
        m["routes"] = [{"method": "GET", "pattern": "/x", "file": "internal/web/x.go", "line": "1<img src=x onerror=alert(1)>"}]
        items = {x["kind"]: x for x in scenarios(Ctx(m))["concerns"]["web"]}["entry"]["items"]
        self.assertEqual([i["line"] for i in items if i["name"] == "GET /x"], [None])

    def test_long_sequences_are_not_judged(self):
        m = model()
        m["sequences"]["get-order"]["messages"] *= 1000
        self.assertNotIn("get-order", verdicts(m))


class ScenarioRouteTest(unittest.TestCase):
    def test_route(self):
        import json
        import tempfile
        import urllib.error
        import urllib.request
        from archplan import project
        from test_archplan import call, serve_in_thread
        with tempfile.TemporaryDirectory() as d:
            p = project.init(Path(d))
            m = dict(model(), format="archmodel/1", source={"repo": "t", "languages": ["go"]})
            p.model_path.write_text(json.dumps(m))
            srv, url = serve_in_thread(project.Project(Path(d)))
            try:
                st, body = call(url, "/api/scenarios")
                self.assertEqual(st, 200)
                self.assertEqual(body["sequences"]["get-order"]["requests"][0]["verdict"], "allowed")
                self.assertIn("web", body["concerns"])
                etag = body["model_etag"]
                # a changed model is judged again
                m["sequences"]["get-order"]["title"] = "gets an order (failed)"
                p.model_path.write_text(json.dumps(m))
                st, body = call(url, "/api/scenarios")
                self.assertNotEqual(body["model_etag"], etag)
                self.assertEqual(body["sequences"]["get-order"]["requests"][0]["verdict"], "failed")
                # another site that rebinds its name to this machine is refused
                req = urllib.request.Request(url + "/api/scenarios", headers={"Host": "evil.example:80"})
                with self.assertRaises(urllib.error.HTTPError) as e:
                    urllib.request.urlopen(req, timeout=5)
                self.assertEqual(e.exception.code, 403)
                e.exception.close()
            finally:
                srv.shutdown()
                srv.server_close()


if __name__ == "__main__":
    unittest.main()
