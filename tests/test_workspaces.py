"""A workspace opens only with its own random token: no account, no handle, no household. The routes that opened one
another way answer 404, one workspace's token reaches nothing of another's, and a row that slips past the ordinary check
is stopped at the last one."""
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import sample_call
from counter import server
from counter.core import controls, loopback
from counter.core.kit import CrossWorkspaceRead, Toolkit
from counter.sdk import Client

P = sample_call.PRODUCT
GONE = [("POST", "/session/sign-in", {"handle": "buyer", "passphrase": "long enough"}), ("POST", "/session/open", {"handle": "buyer", "proof": "demo-proof"}),
        ("POST", "/session/trial", {"workspace_id": "ws_x", "accept": True}), ("GET", "/households", None), ("GET", "/households/hh_x", None),
        ("POST", "/households", {"name": "Home"}), ("POST", "/households/invite", {"household_id": "hh_x"}), ("POST", "/households/accept", {"code": "x"}),
        ("POST", "/households/leave", {"household_id": "hh_x"}), ("POST", "/households/remove", {"household_id": "hh_x", "handle": "a"}),
        ("POST", "/households/share", {"household_id": "hh_x"}), ("POST", "/households/unshare", {"share_id": "s"}),
        ("POST", "/households/todos", {"household_id": "hh_x", "title": "t"}), ("POST", "/households/todos/done", {"household_id": "hh_x", "todo_id": "t"})]


class OverHttp(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.kit, platform = server.build(tempfile.mkdtemp(prefix="dk-ws-"))
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(cls.kit, platform))
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def req(self, method, path, body=None, token=None, purpose=None):
        r = urllib.request.Request(self.base + path, data=json.dumps(body).encode() if body is not None else None, method=method)
        for k, v in (("Content-Type", "application/json"), ("Authorization", "Bearer " + token if token else ""), ("X-Purpose", purpose or "")):
            if v:
                r.add_header(k, v)
        try:
            with loopback.urlopen(r, timeout=30) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read() or b"{}")

    def workspace(self):
        return self.req("POST", "/api/session/anonymous", {})[1]["token"]

    def test_account_and_household_routes_are_gone(self):
        tok = self.workspace()
        for method, path, body in GONE:
            for token in (tok, None):
                with self.subTest(route=(method, path), token=bool(token)):
                    # without a token every route that is not public answers 401, gone or not
                    self.assertEqual(self.req(method, "/api" + path, body, token)[0], 404 if token else 401)
        for page in ("/household/", "/household/household.js", "/households"):
            with self.subTest(page=page):
                self.assertEqual(self.req("GET", page)[0], 404)
        for name in ("sign_in", "open_on_device", "merge_trial"):
            self.assertFalse(hasattr(Client, name) or hasattr(Toolkit, name), name)

    def test_each_workspace_gets_its_own_unguessable_token(self):
        seen = {self.workspace() for _ in range(5)}
        self.assertEqual(len(seen), 5)
        self.assertTrue(all(len(t) >= 40 for t in seen))
        self.assertEqual(self.req("GET", "/api/session", token=min(seen)[:-1])[0], 401)
        self.assertEqual(self.req("GET", "/api/haggle/purchases", purpose="list_purchases")[0], 401)
        kept = "".join(json.dumps(dict(r)) for r in self.kit.db.query("SELECT * FROM sessions"))
        self.assertFalse(any(t in kept for t in seen))       # only digests are stored

    def test_one_token_reads_and_changes_nothing_of_another_workspace(self):
        a, b = self.workspace(), self.workspace()
        res = sample_call.save(self.kit, a, 0)
        rid, thread = res["result_id"], res["data"]["quote"]["thread_id"]
        po_id = res["data"]["purchase_order"]["po_id"]
        _, dos = self.req("POST", "/api/dossiers", {"title": "Mine"}, a)
        before = self.snapshot(a)

        self.assertEqual(self.req("GET", "/api/haggle/purchases", None, b, "list_purchases"), (200, {"purchases": []}))
        self.assertEqual(self.req("GET", "/api/haggle/data/export", None, b, "export_haggle_data")[1], {"format": "haggle/1", "purchases": []})
        self.assertEqual(self.req("POST", "/api/haggle/receipts/export", {}, b, "export_receipts")[1]["count"], 0)
        self.assertEqual(self.req("GET", "/api/results", None, b)[1], [])
        todos = self.req("GET", "/api/todos", None, b)[1]
        self.assertFalse(any(todos[k] for k in todos if isinstance(todos[k], list)))
        self.assertEqual(self.req("POST", "/api/search", {"text": "haggle"}, b)[1], [])
        for method, path, body, purpose in (
                ("GET", f"/results/{rid}", None, None), ("POST", f"/results/{rid}/correct", {"corrections": {"quote.valid_until": "2030-01-01"}}, None),
                ("GET", f"/dossiers/{dos['dossier_id']}", None, None),
                ("POST", "/haggle/decide", {"evaluation_id": rid, "decision": "reject", "reason": "x"}, "decide_quote"),
                ("POST", "/haggle/approve", {"evaluation_id": rid, "confirm": True}, "approve_quote"),
                ("POST", "/haggle/verify", {"thread_id": thread, "kind": "inspection_on_delivery", "passed": True, "log": "ok"}, "verify_acceptance"),
                ("POST", "/haggle/purchases/delete", {"po_id": po_id}, "delete_purchase"),
                ("POST", "/haggle/purchases/delete", {"thread_id": thread}, "delete_purchase")):
            with self.subTest(route=(method, path)):
                self.assertIn(self.req(method, "/api" + path, body, b, purpose)[0], (400, 403, 404))
        self.assertEqual(self.req("POST", "/api/me/delete", {"confirm": "delete everything"}, b)[0], 200)
        self.assertEqual(self.snapshot(a), before)
        self.assertEqual(self.req("GET", f"/api/results/{rid}", None, a)[0], 200)

    def snapshot(self, token):
        ws = self.kit.session(token)["workspace_id"]
        return {t: [tuple(r) for r in self.kit.db.query(f"SELECT * FROM {t} WHERE workspace_id=? ORDER BY 1", (ws,))]
                for t in ("results", "records", "reminders", "todos", "evidence", "dossiers")}


class LastCheck(unittest.TestCase):
    """Injected fault: the ordinary check is bypassed; the last check still refuses and pauses the tool."""

    def setUp(self):
        self.kit = Toolkit(tempfile.mkdtemp(prefix="dk-ws-last-")).register_all()
        self.a, self.b = self.kit.anonymous()["token"], self.kit.anonymous()["token"]
        self.res = sample_call.save(self.kit, self.a, 0)

    def test_an_ordinary_refusal_does_not_pause(self):
        with self.assertRaises(PermissionError) as cm:
            self.kit.result(self.b, self.res["result_id"])
        self.assertNotIsInstance(cm.exception, CrossWorkspaceRead)
        self.assertEqual(self.kit.db.query("SELECT * FROM switches"), [])

    def test_a_bypassed_check_pauses_and_resume_needs_every_step(self):
        self.kit._access = lambda session, row: None           # injected fault
        with self.assertRaises(CrossWorkspaceRead):
            self.kit.result(self.b, self.res["result_id"])
        row = controls.state(self.kit.db, "capability:" + P)
        self.assertEqual((row["state"], row["reason"]), ("paused", "cross_workspace_read"))
        with self.assertRaises(controls.Paused):
            sample_call.save(self.kit, self.a, 1)
        steps = {"impact_review": "IR-1", "fix": "PR-2", "independent_retest": ""}
        with self.assertRaises(ValueError):
            controls.resume(self.kit.db, "capability:" + P, steps)
        controls.resume(self.kit.db, "capability:" + P, {**steps, "independent_retest": "RT-3", "user_correction": "not_needed: nothing was shown"})
        self.assertIsNone(controls.state(self.kit.db, "capability:" + P))

    def test_a_leaking_list_is_caught(self):
        leak = self.kit.db.query("SELECT * FROM results WHERE workspace_id=?", (self.kit.session(self.a)["workspace_id"],))
        self.kit._own_result_rows = lambda ws, product=None: leak                # injected fault in the list query
        with self.assertRaises(CrossWorkspaceRead):
            self.kit.results(self.b)


if __name__ == "__main__":
    unittest.main()
