"""Return By audit fixes: no confirmed date under a guessed policy version or a guessed time zone,
accepted hand-offs only and link proposals, metrics, whole-word category
matching and the ship-back wording."""
from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

import counter.returnby.service as svc
from sample_returnby import add_rules
from counter.core.ids import pin_clock
from counter.core.kit import Toolkit
from counter.core import handoff_file
from counter.returnby import engine, parse, policies
from fixtures import orders as fx
from counter.core import loopback

ROOT = Path(__file__).resolve().parents[1]


class Base(unittest.TestCase):
    clock = "2026-12-02T18:00:00Z"
    products = (svc.PRODUCT,)

    def setUp(self):
        pin_clock(self.clock)
        self.tmp = tempfile.mkdtemp()
        self.kit = Toolkit(self.tmp)
        for p in self.products:
            self.kit.register(p)
        self.anon = add_rules(self.kit, self.kit.anonymous()["token"])

    def tearDown(self):
        pin_clock(None)
        self.kit.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def resolve(self, payload, token=None):
        return self.kit.call(token or self.anon, "POST", "/returns/resolve", payload, purpose="resolve_returns")

    def paste(self, text, token=None, **extra):
        return self.resolve({"source": {"kind": "paste", "text": text}, **extra}, token)

    def workspace(self):
        """The token of a new workspace with the fixture stores' rules."""
        return add_rules(self.kit, self.kit.anonymous()["token"])


class MissingOrderDateAndPolicyChange(Base):
    """P6.4: without an order date, a policy change in the purchase window gives readings under every candidate version."""

    def setUp(self):
        super().setUp()
        recs = fx.policy_records()
        for r in recs:   # make the older Harbor & Pine version clearly shorter so the two versions disagree
            if r["merchant_id"] == "harbor-and-pine" and r["version"] == "2026-01-10":
                r["fields"]["return_window"]["value"] = {"days": 7, "start_event": "delivery", "first_day_counts": False,
                                                         "day_type": "calendar", "final_action": "request"}
                r["fields"]["category_exceptions"] = {"status": "not_stated"}
        add_rules(self.kit, self.anon, recs)
        self.text = fx.source("older-version")["text"]

    def test_with_order_date_the_version_in_force_is_confirmed(self):
        i = self.paste(self.text)["data"]["items"][0]
        self.assertEqual((i["policy_version"], i["last_date"], i["certainty"]), ("2026-01-10", "2026-12-08", "confirmed"))

    def test_without_order_date_the_earliest_version_reading_is_conservative(self):
        r = self.paste(self.text.replace("Order date: November 10, 2026\n", ""))
        i = r["data"]["items"][0]
        self.assertNotEqual(i["certainty"], "confirmed")
        self.assertEqual(i["certainty"], "conservative")
        self.assertEqual(i["last_date"], "2026-12-08")          # earliest across 2026-01-10 (7 days) and 2026-11-15 (15 days)
        self.assertEqual(sorted(i["policy_versions_considered"]), ["2026-01-10", "2026-11-15"])
        labels = " | ".join(x["label"] for x in i["readings"])
        self.assertIn("version 2026-01-10", labels)
        self.assertIn("version 2026-11-15", labels)
        self.assertTrue(any(m["field"].endswith("order_date") for m in r["missing"]))
        self.assertIn("2026-11-15", json.dumps(r["sources"]))   # both candidate versions are listed as sources


class GuessedTimeZone(Base):
    """P6.5: a delivery time converted with a guessed zone (no ship-to region) is never confirmed."""
    clock = "2026-12-03T18:00:00Z"
    TEXT = ("From: Harbor & Pine Orders <orders@harbor-and-pine.example>\nDate: Wed, 02 Dec 2026 09:14:00 -0800\n"
            "Subject: Delivered HP-1\n\nHarbor & Pine Home Goods\nOrder #HP-1\nOrder date: November 20, 2026\n{ship}\n"
            "Delivered December 2, 2026 at 1:30 AM EST\n  1 x Trail running shoes (shoes) - $120.00\n")

    def test_no_ship_to_uses_the_earliest_plausible_date_and_is_conservative(self):
        r = self.paste(self.TEXT.format(ship=""))
        i = r["data"]["items"][0]
        self.assertEqual(i["delivered_on"], "2026-12-01")      # 1:30 AM Eastern is still Dec 1 in the western US zones
        self.assertNotEqual(i["certainty"], "confirmed")

    def test_with_ship_to_the_local_date_is_confirmed(self):
        i = self.paste(self.TEXT.format(ship="Ship to: Boston, MA 02110, United States"))["data"]["items"][0]
        self.assertEqual((i["delivered_on"], i["certainty"]), ("2026-12-02", "confirmed"))

    def test_unknown_zone_today_is_the_latest_us_date(self):
        from datetime import date
        pin_clock("2026-12-06T06:30:00Z")      # 1:30 AM Dec 6 in New York, 10:30 PM Dec 5 in Los Angeles
        self.assertEqual(svc._today(None), date(2026, 12, 6))
        self.assertEqual(svc._today("America/Los_Angeles"), date(2026, 12, 5))

    def test_plausible_local_dates(self):
        from datetime import date
        d, how, guess = parse.plausible_local(date(2026, 12, 2), {"hour": 1, "minute": 30, "tz": "EST"})
        self.assertEqual(d.isoformat(), "2026-12-01")
        self.assertEqual(sorted(guess["dates"]), ["2026-12-01", "2026-12-02"])


class CategoryWords(unittest.TestCase):
    def test_whole_words_only(self):
        self.assertNotEqual(parse.guess_category("Wall socket adapter"), "apparel")
        self.assertEqual(parse.guess_category("Wool socks, 3 pack"), "apparel")
        self.assertEqual(parse.guess_category("Wireless game controller"), "electronics")
        self.assertNotEqual(parse.guess_category("Game night snack box"), "toys")
        self.assertEqual(parse.guess_category("Family board game"), "toys")

    def test_word_in(self):
        self.assertTrue(parse.word_in("sock", "red sock"))
        self.assertFalse(parse.word_in("sock", "socket set"))


class TermsWording(unittest.TestCase):
    def test_ship_it_back_is_the_ship_action(self):
        for text in ("Please ship it back within 30 days of delivery.", "You must ship the item back within 30 days of delivery."):
            with self.subTest(text=text):
                t = engine.parse_terms(text)
                self.assertEqual(t["final_action"], "ship")


class HandOffs(Base):
    """P2.6: values from another product are used only through a hand-off the user accepted; a matching purchase record
    gets a "Link this receipt to ...?" proposal. Store Policy Book's record arrives as a hand-off file the user imported."""

    def setUp(self):
        super().setUp()
        self.tok = self.workspace()
        doc = handoff_file.build("policybook", "returnby", {"merchant_id": "harbor-and-pine", "policy_version": "2026-11-15",
                                                            "channel": "online"}, "Studio headphones")
        imp = self.kit.import_handoff(self.tok, doc)
        self.look = {"result_id": imp["imported_result_id"]}
        self.did = imp["dossier_id"]
        self.src = fx.source("can-i-return")

    def test_link_proposal_then_declined(self):
        r = self.resolve({"source": self.src}, self.tok)
        lp = r["data"]["link_proposal"]
        self.assertEqual(lp["question"], "Link this receipt to Studio headphones?")
        self.assertEqual(lp["state"], "proposed")
        self.assertEqual(lp["fields"]["merchant_id"], "harbor-and-pine")
        self.kit.decide_link(self.tok, lp["handoff_id"], False)
        self.assertIsNone(self.resolve({"source": self.src}, self.tok)["data"].get("link_proposal"))

    def test_no_proposal_without_a_matching_record(self):
        r = self.resolve({"source": fx.source("older-version")}, self.tok)
        self.assertEqual(r["data"]["order"]["merchant_id"], "harbor-and-pine")
        other = self.workspace()
        self.assertIsNone(self.resolve({"source": self.src}, other)["data"].get("link_proposal"))

    def test_only_accepted_hand_off_fields_are_used(self):
        prop = self.kit.propose_link(self.tok, self.look["result_id"], "returnby",
                                     {"merchant_id": "harbor-and-pine", "policy_version": "2026-01-10"}, self.did)
        r = self.resolve({"source": self.src, "handoff_id": prop["handoff_id"]}, self.tok)
        self.assertFalse(r["data"]["handoff"]["used"])
        self.assertEqual(r["data"]["handoff"]["fields"], {})
        self.kit.decide_link(self.tok, prop["handoff_id"], True)
        r = self.resolve({"source": self.src, "handoff_id": prop["handoff_id"]}, self.tok)
        self.assertTrue(r["data"]["handoff"]["used"])
        self.assertEqual(r["data"]["handoff"]["accepted_fields"]["policy_version"], "2026-01-10")
        self.kit.unlink(self.tok, prop["handoff_id"])
        self.assertFalse(self.resolve({"source": self.src, "handoff_id": prop["handoff_id"]}, self.tok)["data"]["handoff"]["used"])

    def test_raw_hand_off_values_are_ignored(self):
        r = self.resolve({"source": self.src, "handoff": {"merchant_id": "maple-row", "policy_version": "2026-01-10"}}, self.tok)
        self.assertFalse(r["data"]["handoff"]["used"])
        self.assertEqual(r["data"]["order"]["merchant_id"], "harbor-and-pine")

    def test_other_workspace_hand_off_is_refused(self):
        prop = self.kit.propose_link(self.tok, self.look["result_id"], "returnby", {"merchant_id": "harbor-and-pine"}, self.did)
        self.kit.decide_link(self.tok, prop["handoff_id"], True)
        other = self.workspace()
        self.assertFalse(self.resolve({"source": self.src, "handoff_id": prop["handoff_id"]}, other)["data"]["handoff"]["used"])


class Metrics(Base):
    """Completion, next use (with or without a prompt) and user-confirmed refunds are recorded."""

    def rows(self, tok):
        ws = self.kit.session(tok)["workspace_id"]
        return [(r["name"], json.loads(r["value_json"])) for r in
                self.kit.db.query("SELECT name, value_json FROM metrics WHERE workspace_id=? AND product='returnby' ORDER BY metric_id", (ws,))]

    def test_completion_and_unprompted_next_use(self):
        tok = self.workspace()
        self.resolve({"source": fx.source("can-i-return")}, tok)
        self.resolve({"source": fx.source("older-version")}, tok)
        names = [n for n, _ in self.rows(tok)]
        self.assertIn("task_completed", names)
        nu = [v for n, v in self.rows(tok) if n == "next_use"]
        self.assertEqual(len(nu), 1)
        self.assertFalse(nu[0]["prompted"])
        self.assertTrue(nu[0]["unprompted"])
        self.assertTrue(nu[0]["result_id"])

    def test_prompted_next_use_through_batch(self):
        tok = self.workspace()
        texts = [fx.source(s) for s in ("can-i-return", "older-version")]
        out = self.kit.call(tok, "POST", "/returns/batch", {"sources": texts, "prompted": True}, purpose="import_orders_batch")
        self.assertEqual(out["imported"], 2)
        nu = [v for n, v in self.rows(tok) if n == "next_use"]
        self.assertTrue(nu and nu[0]["prompted"])


class WebPage(unittest.TestCase):
    """P2.5, P2.7, P8.3: the page opens ?result=<id> and ?order=<key>, takes stores and orders, imports a batch, reads and
    writes the JSON file, re-checks saved orders on request, and claims no automatic rematch."""

    def test_page_wiring(self):
        js = (ROOT / "site" / "returnby" / "returnby.js").read_text()
        html = (ROOT / "site" / "returnby" / "index.html").read_text()
        for needle in ('"result"', '"order"', "/results/", "/returns/batch", "/returns/rematch", "/returns/stores", "/returns/stores/delete",
                       "/returns/orders/delete", "/returns/data/export", "/returns/data/import", "/links/"):
            self.assertIn(needle, js, needle)
        self.assertIn("multiple", html)
        for text in (js, html, (ROOT / "counter" / "returnby" / "engine.py").read_text(),
                     (ROOT / "counter" / "returnby" / "service.py").read_text()):
            self.assertNotIn("rematched automatically", text)


class WebCallsOverHttp(unittest.TestCase):
    """The calls the page makes, through the real HTTP service: rules, batch import, re-check and ?result=<id>."""

    def test_page_calls(self):
        import threading
        import urllib.request
        from http.server import ThreadingHTTPServer
        from counter import server
        home = tempfile.mkdtemp(prefix="dk-rb-http-")
        kit, platform = server.build(home)
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(kit, platform))
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        threading.Thread(target=httpd.serve_forever, daemon=True).start()

        def req(method, path, body=None, token=None, purpose=None):
            r = urllib.request.Request(base + path, data=json.dumps(body).encode() if body is not None else None, method=method)
            r.add_header("Content-Type", "application/json")
            if token:
                r.add_header("Authorization", "Bearer " + token)
            if purpose:
                r.add_header("X-Purpose", purpose)
            with loopback.urlopen(r, timeout=30) as resp:
                return json.loads(resp.read())
        try:
            tok = req("POST", "/api/session/anonymous", {})["token"]
            entry = {**fx.TYPED_STORES[0], "effective_from": ""}
            saved = req("POST", "/api/returns/stores", entry, tok, "save_store_rules")["saved"]
            self.assertEqual(saved["store"], "Harbor & Pine Home Goods")
            sources = [fx.source(n) for n in ("can-i-return", "older-version")]
            b = req("POST", "/api/returns/batch", {"sources": sources}, tok, "import_orders_batch")
            self.assertEqual(b["imported"], 2)
            got = req("GET", "/api/results/" + b["results"][0]["result_id"], None, tok)
            self.assertEqual(got["product"], "returnby")
            re_ = req("POST", "/api/returns/rematch", {"all": True}, tok, "rematch_returns")
            self.assertEqual(len(re_["rematched"]), 2)
        finally:
            httpd.shutdown()
            httpd.server_close()
            kit.db.close()
            shutil.rmtree(home, ignore_errors=True)


class RestoredEventName(Base):
    def test_switch_on_event_triggers_the_rematch_handler(self):
        handlers = dict((n, f) for n, f in svc.PRODUCT.event_handlers["source.restored"])
        self.assertIn("returnby.rematch_on_restore", handlers)
        from counter.core import controls
        tok = self.workspace()
        controls.switch_off(self.kit.db, "source:" + policies.SOURCE, "test outage")
        down = self.resolve({"source": fx.source("can-i-return")}, tok)
        self.assertNotEqual(down["status"], "ok")
        controls.switch_on(self.kit.db, "source:" + policies.SOURCE)
        self.kit.run_queue()
        o = self.kit.call(tok, "GET", "/returns/orders", {}, purpose="list_return_orders")["orders"][0]
        self.assertEqual(o["status"], "ok")
        self.assertNotEqual(o["last_result_id"], down["result_id"])


class CategoryExceptionExclusions(unittest.TestCase):
    def test_excluded_item_falls_back_to_the_general_window(self):
        from counter.returnby import engine
        exc = {"category": "electronics", "examples": [], "days": 15, "exclusions": ["drones"]}
        self.assertEqual(engine._excluded_by({"title": "Skyline X2 camera drone", "category": "electronics"}, exc), "drones")
        self.assertIsNone(engine._excluded_by({"title": "Bluetooth speaker", "category": "electronics"}, exc))
        self.assertIsNone(engine._excluded_by({"title": "Drone", "category": "toys"}, {"category": "toys"}))


if __name__ == "__main__":
    unittest.main()
