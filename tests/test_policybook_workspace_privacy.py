"""A book is opened only by its workspace's random token. Over HTTP: there is no sign-in, device or household route, and one
workspace's token reads, changes and deletes nothing of another's. Inside: the egress guard pauses a capability when a
row of another workspace gets past the ordinary check."""
import json
import shutil
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from urllib.parse import urlencode

import fixture_store as fx
import sample_policybook as sample_call
from counter import server
from counter.core import controls, loopback
from counter.core.kit import CrossWorkspaceRead, Toolkit
from counter.sdk import Client

P = sample_call.PRODUCT
GONE = [("POST", "/session/sign-in"), ("POST", "/session/open"), ("POST", "/session/trial"),
        ("GET", "/households"), ("POST", "/households"), ("GET", "/households/hh_1"),
        *(("POST", "/households/" + x) for x in ("invite", "accept", "leave", "remove", "share", "unshare", "todos", "todos/done"))]
ANY_BODY = {"handle": "ann", "proof": "demo-proof", "merge_trial": True, "name": "Home", "code": "c", "role": "member", "title": "t"}


class OverHttp(unittest.TestCase):
    def setUp(self):
        home = tempfile.mkdtemp(prefix="dk-priv-")
        self.kit, platform = server.build(home)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(self.kit, platform))
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(shutil.rmtree, home, True)
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.mine, self.other = (self.req("POST", "/api/session/anonymous", {})[1]["token"] for _ in range(2))

    def req(self, method, path, body=None, token=None, purpose=None):
        if method == "GET" and body:
            path, body = path + "?" + urlencode(body), None
        r = urllib.request.Request(self.base + path, data=None if body is None else json.dumps(body).encode(), method=method)
        r.add_header("Content-Type", "application/json")
        if token:
            r.add_header("Authorization", "Bearer " + token)
        if purpose:
            r.add_header("X-Purpose", purpose)
        try:
            with loopback.urlopen(r, timeout=30) as resp:
                raw = resp.read().decode()
                return resp.status, json.loads(raw) if resp.headers["Content-Type"].startswith("application/json") else raw
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read() or b"{}")

    def product(self, method, path, body, token):
        return self.req(method, "/api" + path, body, token, self.kit.routes[(method, path)][1].purpose)

    def test_sign_in_device_and_household_routes_are_404(self):
        for method, path in GONE:
            for token in (None, self.mine):
                for prefix in ("/api", ""):
                    with self.subTest(route=f"{method} {prefix}{path}", token=bool(token)):
                        code, out = self.req(method, prefix + path, ANY_BODY if method == "POST" else None, token)
                        # without a token every route that is not public answers 401, gone or not; a GET outside /api is a page
                        refused = token is None and not (method == "GET" and prefix == "")
                        self.assertEqual((code, out["error"]), (401, "auth_error") if refused else (404, "not_found"))
        for page in ("/household/", "/household/index.html", "/household/household.js"):
            self.assertEqual(self.req("GET", page)[0], 404, page)

    def test_a_name_opens_nothing(self):
        code, s = self.req("POST", "/api/session/anonymous", {"handle": "ann", "workspace_id": self.kit.session(self.mine)["workspace_id"]})
        self.assertEqual(code, 200)
        self.assertNotEqual(self.kit.session(s["token"])["workspace_id"], self.kit.session(self.mine)["workspace_id"])
        self.assertEqual(set(self.req("GET", "/api/session", token=self.mine)[1]), {"workspace_id"})
        for thing in (self.kit, Client(home=tempfile.mkdtemp(prefix="dk-sdk-"))):
            for name in ("sign_in", "open_on_device", "merge_trial"):
                self.assertFalse(hasattr(thing, name), name)

    def test_one_token_cannot_read_or_change_another_workspace(self):
        vid = self.product("POST", "/policies/save", fx.ENTRY, self.mine)[1]["version_id"]
        rid = self.product("GET", "/policies", {"merchant": fx.NAME, "date": "2026-04-01"}, self.mine)[1]["result_id"]
        did = self.req("POST", "/api/dossiers", {"title": "Private lamp"}, self.mine)[1]["dossier_id"]
        hid = self.req("POST", "/api/links/propose", {"result_id": rid, "to_product": "returnby", "values": sample_call.LINK_VALUES,
                                                      "dossier_id": did}, self.mine)[1]["handoff_id"]
        self.req("POST", "/api/support", {"topic": "other", "message": "private note"}, self.mine)

        refused = [self.req("GET", f"/api/results/{rid}", token=self.other),
                   self.req("POST", f"/api/results/{rid}/correct", {"corrections": {"date": "2026-04-02"}}, self.other),
                   self.req("GET", f"/api/dossiers/{did}", token=self.other),
                   self.req("POST", f"/api/dossiers/{did}/attach", {"result_id": rid}, self.other),
                   self.req("POST", "/api/links/propose", {"result_id": rid, "to_product": "returnby", "values": sample_call.LINK_VALUES}, self.other),
                   self.req("POST", f"/api/links/{hid}/accept", {}, self.other),
                   self.req("GET", f"/api/links/{hid}/export", token=self.other),
                   self.product("GET", "/policies/version", {"version_id": vid}, self.other),
                   self.product("POST", "/policies/save", {**fx.ENTRY, "version_id": vid}, self.other),
                   self.product("POST", "/policies/delete", {"version_id": vid}, self.other)]
        for n, (code, out) in enumerate(refused):
            self.assertIn(code, (403, 404), (n, out))
            self.assertNotIn(fx.NAME, json.dumps(out), n)

        # lists, search and export of the other workspace: nothing of this one, under any known name or id
        reads = [self.req("GET", "/api" + x, token=self.other) for x in ("/results", "/todos", "/dossiers", "/support")]
        reads.append(self.req("POST", "/api/search", {"text": "corner"}, self.other))
        reads += [self.product("GET", "/policies/stores", None, self.other), self.product("GET", "/policies/search", {"q": "corner"}, self.other)]
        reads += [self.product("GET", "/policies/export", {"format": f}, self.other) for f in ("json", "csv", "jsonld")]
        for n, (code, out) in enumerate(reads):
            self.assertEqual(code, 200, (n, out))
            for private in (fx.NAME, vid, rid, did, "Private lamp", "private note"):
                self.assertNotIn(private, json.dumps(out), n)

        for token in (None, "ann", "anon-" + "x" * 32, self.kit.session(self.mine)["workspace_id"]):
            for path in ("/results", f"/results/{rid}", "/dossiers", "/session"):
                self.assertEqual(self.req("GET", "/api" + path, token=token)[0], 401, (token, path))

        # still whole for its owner, and no ordinary refusal paused anything
        self.assertEqual(self.product("GET", "/policies/stores", None, self.mine)[1]["count"], 1)
        self.assertFalse(self.req("GET", f"/api/results/{rid}", token=self.mine)[1]["stale"])
        self.assertEqual(self.kit.db.query("SELECT * FROM switches"), [])

    def test_a_book_moves_by_export_and_import(self):
        self.product("POST", "/policies/save", fx.ENTRY, self.mine)
        out = self.product("GET", "/policies/export", {"format": "json"}, self.mine)[1]
        code, got = self.product("POST", "/policies/import", {"file": json.loads(out["content"])}, self.other)
        self.assertEqual(code, 200, got)
        books = [[(s["merchant_id"], s["name"]) for s in self.product("GET", "/policies/stores", None, t)[1]["stores"]] for t in (self.mine, self.other)]
        self.assertEqual(books[0], books[1])
        self.assertEqual(len(books[0]), 1)


class EgressGuard(unittest.TestCase):
    """Injected fault: the ordinary check is bypassed, the egress guard still refuses and pauses."""

    def setUp(self):
        self.kit = Toolkit(tempfile.mkdtemp(prefix="dk-egress-")).register_all()
        self.a, self.b = self.kit.anonymous()["token"], self.kit.anonymous()["token"]
        self.res = sample_call.save(self.kit, self.a)

    def test_bypassed_access_check_pauses_and_resume_needs_every_step(self):
        self.kit._access = lambda session, row: None          # injected fault
        with self.assertRaises(CrossWorkspaceRead):
            self.kit.result(self.b, self.res["result_id"])
        row = controls.state(self.kit.db, "capability:" + P)
        self.assertEqual((row["state"], row["reason"]), ("paused", "cross_workspace_read"))
        with self.assertRaises(controls.Paused):
            sample_call.save(self.kit, self.a)
        with self.assertRaises(ValueError):
            controls.resume(self.kit.db, "capability:" + P, {"impact_review": "IR-1", "fix": "PR-2", "independent_retest": ""})
        del self.kit._access
        controls.resume(self.kit.db, "capability:" + P, {"impact_review": "IR-1", "fix": "PR-2", "independent_retest": "RT-3",
                                                         "user_correction": "not_needed: no other workspace saw the row"})
        self.assertIsNone(controls.state(self.kit.db, "capability:" + P))

    def test_leaking_row_source_is_caught_in_lists(self):
        leak = self.kit.db.query("SELECT * FROM results WHERE workspace_id=?", (self.kit.session(self.a)["workspace_id"],))
        self.kit._own_result_rows = lambda ws, product=None: leak                # injected fault in the list query
        with self.assertRaises(CrossWorkspaceRead):
            self.kit.results(self.b)
        self.assertEqual(controls.state(self.kit.db, "capability:" + P)["reason"], "cross_workspace_read")


if __name__ == "__main__":
    unittest.main()
