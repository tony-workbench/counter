"""The two agents over HTTP, each with its own user's token: the buyer's yes needs `confirm: true` and cannot be given
with the shop's token; the shop's step, send and invoice cannot be run with the buyer's token; and no agent route
answers without a token. The requests go through a real listening server, not through `Platform.respond`."""
import json
import shutil
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

from counter import server
from counter.core import loopback
from counter.core.ids import pin_clock

STORE = "Bright Home Cleaning"
SHEET = {"items": [{"name": "room clean", "unit": "room", "unit_price": "$40.00", "floor_minor": 3500},
                   {"name": "oven clean", "unit": "oven", "unit_price": "$30.00", "floor_minor": 2500}],
         "currency": "USD", "tax_percent": "8.25", "effective_from": "2026-12-01"}
RULES = [{"id": "R-hours", "keywords": ["open", "hours", "saturday"], "answer": "We work Monday to Saturday, 8am to 6pm.", "effective_from": "2026-12-01"}]
CREW = {"name": "Crew A", "zone": "America/New_York", "slot_minutes": 120, "buffer_minutes": 30, "hours": {"mon": [["09:00", "17:00"]], "tue": [["09:00", "17:00"]]}}
SLOTS = {"resources": ["Crew A"], "duration_minutes": 120, "date_from": "2026-12-14", "date_to": "2026-12-15", "show": 3}
WANT = [{"item": "room clean", "quantity": 2}, {"item": "oven clean", "quantity": 1}]
PO = {"po_id": "po-clean", "title": "House clean", "currency": "USD", "quantity": 1, "budget": "$105.00", "must_haves": [], "renewal_acceptable": False,
      "max_rounds": 2, "authority": {"mode": "advice_only", "may_counter": True}, "acceptance": {"method": "inspection_on_delivery"}}


class Base(unittest.TestCase):
    def setUp(self):
        pin_clock("2026-12-13T12:00:00Z")
        self.home = tempfile.mkdtemp(prefix="agents-http-")
        self.kit, self.platform = server.build(self.home)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(self.kit, self.platform))
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}/api"
        self.shop, self.buyer = self.post("/session/anonymous")[1]["token"], self.post("/session/anonymous")[1]["token"]
        for path, body, purpose in (("/quotedesk/pricesheet", SHEET, "save_price_sheet"),
                                    ("/shopdesk/rules", {"store": STORE, "channel": "counter", "rules": RULES}, "publish_shop_rules"),
                                    ("/slots/resources", CREW, "set_slot_resource")):
            self.ok(path, self.shop, body, purpose)
        code = self.ok("/deal/counters/open", self.shop, {"title": STORE}, "open_counter")["code"]
        self.deal = self.ok("/deal/start", self.buyer, {"code": code, "subject": "House clean"}, "start_deal")["deal_id"]

    def tearDown(self):
        pin_clock(None)
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=10)
        self.kit.db.close()
        shutil.rmtree(self.home, ignore_errors=True)

    def post(self, path, token=None, body=None, purpose=None) -> tuple:
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        if purpose:
            headers["X-Purpose"] = purpose
        req = urllib.request.Request(self.base + path, data=json.dumps(body or {}).encode(), headers=headers, method="POST")
        try:
            with loopback.urlopen(req, timeout=30) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read())

    def ok(self, path, token, body=None, purpose=None) -> dict:
        code, out = self.post(path, token, body, purpose)
        self.assertEqual(code, 200, (path, out))
        return out

    def buyer_step(self):
        return self.ok("/agents/buyer/step", self.buyer, {"deal_id": self.deal, "purchase_order": PO, "may_send": "questions_and_counter_offers", "want": WANT})

    def shop_step(self, **more):
        return self.ok("/agents/shop/step", self.shop, {"deal_id": self.deal, "may_send": "answers_and_quotes", "store": STORE, "slots": SLOTS, **more})

    def to_agreed(self) -> dict:
        """Request, quote, counter-offer, new quote; returns what the buyer is asked to approve."""
        self.buyer_step(), self.shop_step(), self.buyer_step(), self.shop_step()
        need = self.buyer_step()["needs_you"][0]
        self.assertEqual((need["what"], need["total_minor"]), ("approve", 10500))
        return need

    def stage(self) -> dict:
        req = urllib.request.Request(self.base + "/deal/thread?deal_id=" + self.deal, headers={"Authorization": "Bearer " + self.buyer, "X-Purpose": "view_deal"})
        with loopback.urlopen(req, timeout=30) as r:
            return json.loads(r.read())["stage"]


class TheBuyersYes(Base):
    def test_approve_without_confirm_true_is_400_and_accepts_nothing(self):
        need = self.to_agreed()
        asked = {"deal_id": self.deal, "evaluation_id": need["evaluation_id"]}
        code, body = self.post("/agents/buyer/approve", self.buyer, asked)
        self.assertEqual((code, body["error"]), (400, "input_error"))
        self.assertIn("confirm: true", body["message"])
        code, body = self.post("/agents/buyer/approve", self.buyer, {**asked, "confirm": False})
        self.assertEqual((code, body["error"]), (400, "input_error"))
        for not_a_yes in ("true", 1, "yes", [True]):
            code, body = self.post("/agents/buyer/approve", self.buyer, {**asked, "confirm": not_a_yes})
            self.assertEqual((code, body["error"]), (400, "input_error"), not_a_yes)
            self.assertIn("confirm", body["message"])
        self.assertIsNone(self.stage()["accepted"])
        self.assertEqual(self.shop_step()["did"], [])

    def test_the_shops_token_cannot_give_the_buyers_yes(self):
        need = self.to_agreed()
        code, body = self.post("/agents/buyer/approve", self.shop, {"deal_id": self.deal, "evaluation_id": need["evaluation_id"], "confirm": True})
        self.assertIn(code, (400, 403, 404))
        self.assertNotIn("accepted", body)
        self.assertIsNone(self.stage()["accepted"])
        self.assertEqual(self.shop_step()["did"], [])

    def test_no_token_is_401_and_with_confirm_true_the_buyer_accepts(self):
        need = self.to_agreed()
        asked = {"deal_id": self.deal, "evaluation_id": need["evaluation_id"], "confirm": True}
        self.assertEqual(self.post("/agents/buyer/approve", None, asked)[0], 401)
        self.assertEqual(self.post("/agents/buyer/approve", "ws-not-a-token", asked)[0], 401)
        self.assertIsNone(self.stage()["accepted"])
        self.ok("/agents/buyer/approve", self.buyer, asked)
        self.assertEqual(self.stage()["accepted"]["total_minor"], 10500)
        self.assertEqual([d["kind"] for d in self.shop_step()["did"]], ["order", "slot_offer"])


class TheShopsRoutes(Base):
    def test_step_quotes_from_the_price_sheet_and_the_buyers_token_cannot_run_it(self):
        self.buyer_step()
        body = {"deal_id": self.deal, "may_send": "answers_and_quotes", "store": STORE, "slots": SLOTS}
        self.assertEqual(self.post("/agents/shop/step", None, body)[0], 401)
        code, out = self.post("/agents/shop/step", self.buyer, body)
        self.assertEqual((code, out["error"]), (400, "input_error"))
        self.assertIsNone(self.stage()["latest_quote"])
        did = self.shop_step()["did"]
        self.assertEqual([(d["kind"], d["fields"]["total_minor"]) for d in did], [("quote", 11908)])

    def test_step_needs_a_deal_and_checks_its_fields(self):
        code, out = self.post("/agents/shop/step", self.shop, {"may_send": "answers_and_quotes"})
        self.assertEqual((code, out["error"]), (400, "input_error"))
        self.assertIn("deal_id", out["message"])
        code, out = self.post("/agents/shop/step", self.shop, {"deal_id": self.deal, "valid_days": 1000})
        self.assertEqual((code, out["error"]), (400, "input_error"))
        self.assertIn("valid_days", out["message"])

    def test_send_takes_only_a_draft_this_shop_was_given(self):
        self.buyer_step()
        drafts = self.ok("/agents/shop/step", self.shop, {"deal_id": self.deal, "may_send": "nothing", "store": STORE, "slots": SLOTS})["drafts"]
        self.assertEqual([d["kind"] for d in drafts], ["quote"])
        self.assertIsNone(self.stage()["latest_quote"])
        self.assertEqual(self.post("/agents/shop/send", None, {"deal_id": self.deal, "draft": drafts[0]})[0], 401)
        code, out = self.post("/agents/shop/send", self.buyer, {"deal_id": self.deal, "draft": drafts[0]})
        self.assertEqual((code, out["error"]), (400, "input_error"))
        code, out = self.post("/agents/shop/send", self.shop, {"deal_id": self.deal, "draft": "a quote for nothing"})
        self.assertEqual((code, out["error"]), (400, "input_error"))
        self.assertIsNone(self.stage()["latest_quote"])
        self.ok("/agents/shop/send", self.shop, {"deal_id": self.deal, "draft": drafts[0]})
        self.assertEqual(self.stage()["latest_quote"]["total_minor"], 11908)

    def test_invoice_needs_confirm_true_the_shops_token_and_an_order(self):
        need = self.to_agreed()
        code, out = self.post("/agents/shop/invoice", self.shop, {"deal_id": self.deal, "confirm": True})
        self.assertEqual((code, out["error"]), (409, "conflict"))                # nothing was ordered yet
        self.ok("/agents/buyer/approve", self.buyer, {"deal_id": self.deal, "evaluation_id": need["evaluation_id"], "confirm": True})
        self.shop_step()
        pick = self.buyer_step()["needs_you"][0]
        self.ok("/agents/buyer/pick", self.buyer, {"deal_id": self.deal, "slot_ref": pick["slots"][0]["slot_ref"]})
        self.shop_step()
        self.assertEqual(self.post("/agents/shop/invoice", None, {"deal_id": self.deal, "confirm": True})[0], 401)
        for body in ({"deal_id": self.deal}, {"deal_id": self.deal, "confirm": False}, {"deal_id": self.deal, "confirm": "true"}):
            code, out = self.post("/agents/shop/invoice", self.shop, body)
            self.assertEqual((code, out["error"]), (400, "input_error"), body)
        code, out = self.post("/agents/shop/invoice", self.buyer, {"deal_id": self.deal, "confirm": True})
        self.assertEqual((code, out["error"]), (400, "input_error"))
        self.assertEqual(self.stage()["name"], "ordered")
        inv = self.ok("/agents/shop/invoice", self.shop, {"deal_id": self.deal, "confirm": True})["fields"]
        self.assertEqual((inv["invoice_ref"], inv["total_minor"]), ("INV-000001", 10500))
        self.assertEqual(self.stage()["name"], "invoiced")


if __name__ == "__main__":
    unittest.main()
