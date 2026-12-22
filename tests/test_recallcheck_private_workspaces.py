"""A workspace is opened only by its own random token: no route signs in by name or opens, merges or shares a
workspace, and one token never reads or changes another workspace's records. The user's file is how data moves."""
import json
import shutil
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import sample_recallcheck as sample_call

from counter import server
from counter.core import controls, handoff_file, loopback
from counter.core.kit import CrossWorkspaceRead
from counter.sdk import Client

GONE = [("POST", "/session/sign-in"), ("POST", "/session/open"), ("POST", "/session/trial"), ("GET", "/households"), ("POST", "/households"),
        ("GET", "/households/hh_1"), *(("POST", "/households/" + x) for x in (
            "invite", "accept", "leave", "remove", "share", "unshare", "todos", "todos/done"))]
LABEL = sample_call.CHECKS[1]


class Http(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="dk-private-")
        self.kit, platform = server.build(self.home)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(self.kit, platform))
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.a, self.b = (self.req("POST", "/api/session/anonymous", {})[1]["token"] for _ in range(2))

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.kit.db.close()
        shutil.rmtree(self.home, ignore_errors=True)

    def req(self, method, path, body=None, token=None, purpose=None):
        r = urllib.request.Request(self.base + path, data=json.dumps(body or {}).encode() if method == "POST" else None, method=method)
        for k, v in (("Content-Type", "application/json"), ("Authorization", token and "Bearer " + token), ("X-Purpose", purpose)):
            if v:
                r.add_header(k, v)
        try:
            with loopback.urlopen(r, timeout=30) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read() or b"{}")

    def ok(self, *args, **kw):
        code, out = self.req(*args, **kw)
        self.assertEqual(code, 200, (args, out))
        return out


class RemovedRoutes(Http):
    def test_no_route_signs_in_or_opens_merges_or_shares_a_workspace(self):
        body = {"handle": "someone", "proof": "demo-proof", "workspace_id": "ws_1", "accept": True, "household_id": "hh_1", "name": "Home", "code": "c"}
        for token in (None, self.a):
            for method, path in GONE:
                for prefix in ("/api", ""):
                    with self.subTest(call=(method, prefix + path), token=bool(token)):
                        # without a token every route that is not public answers 401, gone or not; a GET outside /api is a page
                        refused = token is None and not (method == "GET" and prefix == "")
                        self.assertEqual(self.req(method, prefix + path, body, token=token)[0], 401 if refused else 404)
        for page in ("/household/", "/household/household.js"):
            self.assertEqual(self.req("GET", page)[0], 404, page)

    def test_a_session_is_only_a_workspace(self):
        self.assertEqual(set(self.ok("GET", "/api/session", token=self.a)), {"workspace_id"})
        self.assertNotEqual(self.ok("GET", "/api/session", token=self.a), self.ok("GET", "/api/session", token=self.b))


class OneTokenOneWorkspace(Http):
    def setUp(self):
        super().setUp()
        a, api = self.a, "/api"
        self.notice = self.ok("POST", api + "/recalls/notices", {"form": sample_call.NOTICE}, a, "add_recall_notices")["notices"][0]["notice_id"]
        self.result = self.ok("POST", api + "/recalls/check", LABEL, a, "check_recalls")["result_id"]
        self.item = self.ok("POST", api + "/recalls/items", {**LABEL, "alerts": ["new_notice"], "nickname": "Pram"}, a, "save_recall_item")["item_id"]
        doc = handoff_file.build("returnby", "recallcheck", {"item_title": "Pram", "brand": "Pebblecart", "model": "PB-310", "product_name": "stroller"}, "Pram")
        self.link = self.ok("POST", api + "/handoffs/import", {"file": doc}, a)["handoff_id"]
        self.dossier = self.ok("POST", api + "/dossiers", {"title": "Pram"}, a)["dossier_id"]
        self.ok("POST", api + "/support", {"topic": "other", "message": "Pram question"}, a)
        self.mine = self.everything(a)

    def everything(self, token):
        get = lambda path, purpose=None: self.ok("GET", "/api" + path, None, token, purpose)  # noqa: E731
        return {"results": get("/results"), "todos": get("/todos"), "dossiers": get("/dossiers"), "support": get("/support"),
                "notices": get("/recalls/notices", "list_recall_notices")["notices"], "items": get("/recalls/items", "list_recall_items"),
                "file": get("/recalls/notices/export", "export_recall_notices"), "memory": get("/memory/export", "export_memory"),
                "search": self.ok("POST", "/api/search", {"text": "recallcheck"}, token)}

    def test_lists_of_another_workspace_are_empty(self):
        self.assertTrue(all(self.mine[k] for k in ("results", "todos", "dossiers", "support", "notices", "items", "search")))
        text = json.dumps(self.everything(self.b))
        for mine in (self.notice, self.result, self.item, self.link, self.dossier, "Pebblecart", "PB-310", "Pram"):
            self.assertNotIn(mine, text)

    def test_ids_of_another_workspace_are_refused_and_nothing_changes(self):
        calls = [("GET", f"/results/{self.result}", None, None), ("POST", f"/results/{self.result}/correct", {"corrections": {"identifiers.lot": "1"}}, None),
                 ("GET", f"/dossiers/{self.dossier}", None, None), ("POST", f"/dossiers/{self.dossier}/attach", {"result_id": self.result}, None),
                 ("POST", "/links/propose", {"result_id": self.result, "to_product": "returnby"}, None),
                 *(("POST", f"/links/{self.link}/{x}", {}, None) for x in ("accept", "decline", "unlink")), ("GET", f"/links/{self.link}/export", None, None),
                 ("POST", "/recalls/notices/update", {"notice_id": self.notice, "form": sample_call.NOTICE}, "update_recall_notice"),
                 ("POST", "/recalls/notices/delete", {"notice_id": self.notice}, "delete_recall_notice"),
                 ("POST", "/recalls/results/delete", {"result_id": self.result}, "delete_recall_result"),
                 ("POST", "/recalls/items/correct", {"item_id": self.item, "identifiers": {"lot": "1"}}, "correct_recall_item"),
                 ("POST", "/recalls/items/delete", {"item_id": self.item}, "delete_recall_item"),
                 ("POST", "/recalls/alerts", {"item_id": self.item, "alerts": []}, "set_recall_alerts")]
        for method, path, body, purpose in calls:
            with self.subTest(call=(method, path)):
                code, out = self.req(method, "/api" + path, body, self.b, purpose)
                self.assertIn(code, (400, 403, 404), out)
                self.assertNotIn("Pebblecart", json.dumps(out))
        # a check that names someone else's hand-off gets nothing from it
        out = self.ok("POST", "/api/recalls/check", {"category": "child_product", "identifiers": {"model": "ZZ"}, "handoff_id": self.link}, self.b, "check_recalls")
        self.assertNotIn("Pebblecart", json.dumps(out))
        self.ok("POST", "/api/me/delete", {"confirm": "delete everything"}, self.b)
        self.assertEqual(self.everything(self.a), self.mine)
        self.assertEqual(self.kit.db.query("SELECT * FROM switches"), [])        # ordinary refusals pause nothing

    def test_no_token_or_a_guessed_one_opens_nothing(self):
        for token in (None, "anon-guess", self.kit.session(self.a)["workspace_id"]):
            self.assertEqual(self.req("GET", "/api/results", token=token)[0], 401)

    def test_the_file_moves_notices_and_saved_labels(self):
        out = self.ok("POST", "/api/recalls/notices", {"json": self.mine["file"]}, self.b, "add_recall_notices")
        self.assertEqual((out["total"], out["labels"], out["skipped"]), (1, 1, []))
        self.assertEqual(self.everything(self.b)["file"], self.mine["file"])
        again = self.ok("POST", "/api/recalls/notices", {"json": self.mine["file"]}, self.b, "add_recall_notices")
        self.assertEqual((again["labels"], again["notices"][0]["state"]), (0, "unchanged"))
        self.assertEqual(self.ok("POST", "/api/recalls/check", LABEL, self.b, "check_recalls")["status"], "matches")
        self.assertEqual(self.everything(self.a), self.mine)

    def test_a_file_with_only_labels_and_an_unreadable_one(self):
        doc = {"format": "recallcheck-data/1", "notices": [], "saved_labels": [LABEL, {"category": "boat"}, "x"]}
        out = self.ok("POST", "/api/recalls/notices", {"json": doc}, self.b, "add_recall_notices")
        self.assertEqual((out["labels"], [s["label"] for s in out["skipped"]]), (1, [2, 3]))


class EgressGuard(unittest.TestCase):
    """Injected fault: the ordinary check is bypassed, the guard still refuses and pauses."""

    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="dk-egress-")
        self.kit, _ = server.build(self.home)
        self.addCleanup(shutil.rmtree, self.home, True)
        self.addCleanup(self.kit.db.close)
        self.a, self.b = self.kit.anonymous()["token"], self.kit.anonymous()["token"]
        self.res = sample_call.save(self.kit, self.a)

    def paused(self):
        row = controls.state(self.kit.db, "capability:recallcheck")
        return row and (row["state"], row["reason"])

    def test_bypassed_access_check_pauses_and_resume_needs_every_step(self):
        self.kit._access = lambda session, row: None
        with self.assertRaises(CrossWorkspaceRead):
            self.kit.result(self.b, self.res["result_id"])
        self.assertEqual(self.paused(), ("paused", "cross_workspace_read"))
        with self.assertRaises(controls.Paused):
            sample_call.save(self.kit, self.a)
        steps = {"impact_review": "IR-1", "fix": "PR-2", "independent_retest": "", "user_correction": "not_needed: nobody saw the row"}
        with self.assertRaises(ValueError):
            controls.resume(self.kit.db, "capability:recallcheck", steps)
        controls.resume(self.kit.db, "capability:recallcheck", {**steps, "independent_retest": "RT-3"})
        self.assertIsNone(self.paused())

    def test_leaking_row_source_is_caught_in_lists(self):
        leak = self.kit.db.query("SELECT * FROM results WHERE workspace_id=?", (self.kit.session(self.a)["workspace_id"],))
        self.kit._own_result_rows = lambda ws, product=None: leak
        with self.assertRaises(CrossWorkspaceRead):
            self.kit.results(self.b)
        self.assertEqual(self.paused(), ("paused", "cross_workspace_read"))


class Sdk(unittest.TestCase):
    def test_a_client_opens_its_own_workspace(self):
        home = tempfile.mkdtemp(prefix="dk-sdk-")
        self.addCleanup(shutil.rmtree, home, True)
        one, two = Client(home=home), Client(home=home)
        self.addCleanup(one.kit.db.close)
        self.addCleanup(two.kit.db.close)
        one.add_notices(form=sample_call.NOTICE)
        self.assertEqual((len(one.notices()), two.notices()), (1, []))
        self.assertFalse([n for n in ("sign_in", "open_on_device", "merge_trial") if hasattr(one, n)])


if __name__ == "__main__":
    unittest.main()
