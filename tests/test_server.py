"""The HTTP service end to end on a free local port: pages, the shared endpoints, product calls and error codes."""
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import sample_call
from counter import server
from counter.core import dossier, handoff_file, loopback

PAGES = ["/", "/tools/", "/live/", "/live/live.js", "/assets/counter.js", "/assets/counter.css", "/assets/route.js", "/assets/route.css", "/assets/counter.svg",
         "/under-the-hood/", "/under-the-hood/hood.js", "/measured/", "/measured/measured.js", "/dossier/", "/help.html", "/status.html", "/assets/app.js", "/assets/app.css", "/assets/home.js", "/dossier/dossier.js",
         *[f"/{p}/{f}" for p in ("haggle", "fineprint", "policybook", "returnby", "recallcheck") for f in ("", p + ".css", p + ".js")]]


class Http(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.kit, cls.platform = server.build(tempfile.mkdtemp(prefix="dk-http-"))
        cls.platform.new_sessions = server.RateLimit(100_000)   # these tests open hundreds of workspaces; the limit has its own test (test_public_routes.py)
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(cls.kit, cls.platform))
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def req(self, method, path, body=None, token=None, purpose=None, idem=None):
        data = json.dumps(body).encode() if body is not None else None
        r = urllib.request.Request(self.base + path, data=data, method=method)
        r.add_header("Content-Type", "application/json")
        if token:
            r.add_header("Authorization", "Bearer " + token)
        if purpose:
            r.add_header("X-Purpose", purpose)
        if idem:
            r.add_header("Idempotency-Key", idem)
        try:
            with loopback.urlopen(r, timeout=30) as resp:
                raw = resp.read()
                ctype = resp.headers.get("Content-Type", "")
                return resp.status, (json.loads(raw) if ctype.startswith("application/json") else raw.decode())
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read() or b"{}")

    def workspace(self):
        return self.req("POST", "/api/session/anonymous", {})[1]["token"]

    def test_every_page_is_served_in_english(self):
        for p in PAGES:
            code, text = self.req("GET", p)
            self.assertEqual(code, 200, p)
            self.assertFalse(any("\u4e00" <= ch <= "\u9fff" for ch in text), p)

    def test_an_empty_form_is_refused_never_a_server_error(self):
        """The buyer starts from an empty form: sending it empty, or half empty, gets a plain answer on every route."""
        routes = [(m, p, None) for m, p in self.platform.routes] + \
                 [(e.method, e.path, e.purpose) for pr in self.kit.products.values() for e in pr.endpoints]
        bodies = [{}, {"quote": {"text": ""}}, {"purchase_order": {"title": "", "budget": ""}, "quote": {"text": "", "lines": []}},
                  {"quotes": []}, {"data": {}}, {"text": ""}, {"file": ""}]
        for method, path, purpose in routes:
            tok = self.workspace()  # a fresh one each time, since /me/delete ends the workspace it is sent from
            for body in (bodies if method == "POST" else [None]):
                with self.subTest(route=f"{method} {path}", body=body):
                    code, _ = self.req(method, "/api" + path, body, token=tok, purpose=purpose)
                    self.assertLess(code, 500)

    def test_the_new_pages_are_linked_and_carry_their_parts(self):
        home, hood, measured, live = (self.req("GET", p)[1] for p in ("/", "/under-the-hood/", "/measured/", "/live/"))
        self.assertIn('href="/under-the-hood/"', home)
        self.assertIn('href="/measured/"', home)
        self.assertIn('src="/assets/app.js"', live)                                       # the live page draws the shared header
        self.assertIn("/under-the-hood/", self.req("GET", "/assets/app.js")[1])            # the shared header links it
        for part in ('id="count"', 'id="ask-first"', "Ask me before anything is sent", 'id="waiting-list"', 'id="stored-list"'):
            self.assertIn(part, hood)
        self.assertIn("Send this once", self.req("GET", "/under-the-hood/hood.js")[1])
        self.assertIsNone(__import__("re").search(r"\d", __import__("re").sub(r"<[^>]*>", "", measured)), "no number is typed into the measured page")
        self.assertIn("What Counter won't do", self.req("GET", "/help.html")[1])
        for tool in ("haggle", "fineprint", "policybook", "returnby", "recallcheck"):       # every tool page can draw the chip
            self.assertIn("/assets/route.js", self.req("GET", f"/{tool}/")[1], tool)

    def test_reader_route_says_whether_a_reader_is_on(self):
        self.assertEqual(self.req("GET", "/api/reader"), (200, {"on": False, "sent_to": None}))

        class Stub:
            name, sent_to = "stub", "a stand-in reader in this test"

            def read(self, task, instructions, text="", images=()):
                return {}
        kit, platform = server.build(tempfile.mkdtemp(prefix="dk-http-reader-"), Stub())
        try:
            self.assertEqual(platform.routes[("GET", "/reader")]("", {}, {}), {"on": True, "sent_to": Stub.sent_to})
        finally:
            kit.db.close()

    def test_purchase_evidence_route_returns_the_files_as_they_are(self):
        code, out = self.req("GET", "/api/evidence/purchase")
        self.assertEqual(code, 200)
        self.assertIsInstance(out["sets"], list)
        folder = tempfile.mkdtemp(prefix="dk-evidence-")
        self.assertEqual(server.purchase_evidence(server.Path(folder)), {"sets": []})          # no file: an empty list, said plainly on the page
        ways = {w: {"all": {"cases": 2, "correct": 1, "wrong_yes": 0}} for w in ("rules_only", "model_only", "model_and_rules")}
        for name, doc in (("dev1", {"ways": ways, "summary": ways["model_and_rules"], "verdicts": [{"id": "S1", "correct": False}]}),
                          ("blind1", {"ways": ways, "verdicts": []}), ("claims", [{"claim": "x"}])):
            with open(f"{folder}/{name}.json", "w", encoding="utf-8") as f:
                json.dump(doc, f)
        with open(f"{folder}/half-written.json", "w", encoding="utf-8") as f:
            f.write("{")
        got = server.purchase_evidence(server.Path(folder))["sets"]
        self.assertEqual([s["name"] for s in got], ["blind1", "dev1"])                        # only the measurement files, each under its name
        self.assertEqual(got[1]["ways"]["rules_only"]["all"], {"cases": 2, "correct": 1, "wrong_yes": 0})
        self.assertEqual(got[1]["verdicts"], [{"id": "S1", "correct": False}])

    def test_outbound_is_empty_and_ask_first_switches_without_a_reader(self):
        tok = self.workspace()
        code, out = self.req("GET", "/api/outbound", token=tok)
        self.assertEqual((code, out["left_this_computer"], out["requests"], out["ask_first"]), (200, 0, [], False))
        self.assertEqual(self.req("POST", "/api/outbound/ask-first", {"on": True}, token=tok), (200, {"ask_first": True}))
        self.assertTrue(self.req("GET", "/api/outbound", token=tok)[1]["ask_first"])

    def test_unknown_page_and_path_escape_are_404(self):
        self.assertEqual(self.req("GET", "/nope.html")[0], 404)
        self.assertEqual(self.req("GET", "/../counter/server.py")[0], 404)

    def test_status_lists_versions_and_no_simulated_parts(self):
        code, st = self.req("GET", "/api/status")
        self.assertEqual(code, 200)
        self.assertIn("app_version", st)
        self.assertIn("rule_versions", st)
        self.assertNotIn("simulated", json.dumps(st))

    def test_product_call_with_purpose_and_replay(self):
        tok = self.workspace()
        m, p, body, purpose = sample_call.request(0)
        other_body = sample_call.request(1)[2]
        c1, r1 = self.req(m, "/api" + p, body, token=tok, purpose=purpose, idem="h1")
        c2, r2 = self.req(m, "/api" + p, body, token=tok, purpose=purpose, idem="h1")
        self.assertEqual((c1, c2), (200, 200))
        self.assertEqual(r1["result_id"], r2["result_id"])
        c3, e3 = self.req(m, "/api" + p, other_body, token=tok, purpose=purpose, idem="h1")
        self.assertEqual((c3, e3["error"]), (409, "conflict"))
        code, got = self.req("GET", "/api/results/" + r1["result_id"], token=tok)
        self.assertEqual(code, 200)
        other = self.workspace()
        code, err = self.req("GET", "/api/results/" + r1["result_id"], token=other)
        self.assertEqual((code, err["error"]), (403, "forbidden"))

    def test_error_codes(self):
        tok = self.workspace()
        m, p, body, _ = sample_call.request(0)
        self.assertEqual(self.req(m, "/api" + p, body, token=tok, purpose="wrong")[0], 400)
        self.assertEqual(self.req("GET", "/api/results", token="not-a-token")[0], 401)
        # a missing result and someone else's result answer the same, so ids cannot be probed
        self.assertEqual(self.req("GET", "/api/results/res_missing", token=tok)[0], 403)
        self.assertEqual(self.req("GET", "/api/dossiers/dos_missing", token=tok)[0] in (403, 404), True)
        self.assertEqual(self.req("POST", "/api/nowhere", {}, token=tok)[0], 404)

    def test_dossiers_and_links_over_http(self):
        tok = self.workspace()
        _, d = self.req("POST", "/api/dossiers", {"title": "Coffee machine"}, token=tok)
        P = sample_call.PRODUCT
        out = [(f, t) for (f, t) in dossier.HANDOFF_FIELDS if f == P]
        if out:                                   # this tool's own result, handed on
            m, p, body, purpose = sample_call.request(0)
            _, res = self.req(m, "/api" + p, body, token=tok, purpose=purpose)
            frm, to = out[0]
            values = {k: sample_call._VALUES[k] for k in dossier.HANDOFF_FIELDS[(frm, to)]}
            _, prop = self.req("POST", "/api/links/propose", {"result_id": res["result_id"], "to_product": to,
                                                              "values": values, "dossier_id": d["dossier_id"]}, token=tok)
        else:                                     # a tool that hands nothing on takes a hand-off file in
            frm = [f for (f, t) in dossier.HANDOFF_FIELDS if t == P][0]
            doc = handoff_file.build(frm, P, {k: sample_call._VALUES[k] for k in dossier.HANDOFF_FIELDS[(frm, P)]}, "Coffee machine")
            code, prop = self.req("POST", "/api/handoffs/import", {"file": doc}, token=tok)
            self.assertEqual(code, 200)
        _, lst = self.req("GET", "/api/dossiers", token=tok)
        self.assertEqual(len(lst["pending_links"]), 1)
        code, dec = self.req("POST", f"/api/links/{prop['handoff_id']}/accept", {}, token=tok)
        self.assertEqual((code, dec["state"]), (200, "accepted"))
        code, view = self.req("GET", "/api/dossiers/" + d["dossier_id"], token=tok)
        self.assertEqual(code, 200)

    def test_support_requests_are_kept_per_workspace(self):
        tok = self.workspace()
        code, out = self.req("POST", "/api/support", {"topic": "wrong_result", "message": "The deadline looks one day early."}, token=tok)
        self.assertEqual(code, 200)
        self.assertTrue(out.get("reference"))
        _, lst = self.req("GET", "/api/support", token=tok)
        self.assertEqual(len(lst["requests"]), 1)
        _, other = self.req("GET", "/api/support", token=self.workspace())
        self.assertEqual(other["requests"], [])
        self.assertEqual(self.req("POST", "/api/support", {"topic": "free_money", "message": "x"}, token=tok)[0], 400)

    def test_delete_everything_needs_the_exact_words(self):
        tok = self.workspace()
        m, p, body, purpose = sample_call.request(0)
        self.req(m, "/api" + p, body, token=tok, purpose=purpose)
        self.assertEqual(self.req("POST", "/api/me/delete", {"confirm": "yes"}, token=tok)[0], 400)
        code, out = self.req("POST", "/api/me/delete", {"confirm": "delete everything"}, token=tok)
        self.assertEqual(code, 200)


if __name__ == "__main__":
    unittest.main()
