"""The counter between a buyer and a shop: who can read a deal, what a message may carry, and the order of a purchase."""
from __future__ import annotations

import shutil
import tempfile
import unittest

from counter.core.ids import pin_clock
from counter.core.kit import InputError, Toolkit
from counter.deal import thread
from counter.deal.service import PRODUCT

QUOTE = {"quote_ref": "Q-1", "version": 1, "text": "Grinder: $60.00\nShipping: $4.00\nTotal: $64.00", "currency": "USD",
         "total_minor": 6400, "valid_until": "2026-12-20"}


class Base(unittest.TestCase):
    def setUp(self):
        pin_clock("2026-12-13T12:00:00Z")
        self.tmp = tempfile.mkdtemp(prefix="deal-")
        self.kit = Toolkit(self.tmp).register(PRODUCT)
        self.shop, self.buyer, self.other = (self.kit.anonymous() for _ in range(3))
        self.code = self.post(self.shop, "counters/open", "open_counter", title="Corner shop")["code"]
        self.deal = self.post(self.buyer, "start", "start_deal", code=self.code, subject="A coffee grinder")["deal_id"]

    def tearDown(self):
        pin_clock(None)
        self.kit.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def post(self, who, path, purpose, **payload):
        return self.kit.call(who["token"], "POST", "/deal/" + path, payload, purpose=purpose)

    def get(self, who, path, purpose, **payload):
        return self.kit.call(who["token"], "GET", "/deal/" + path, payload, purpose=purpose)

    def send(self, who, kind, fields=None, **more):
        return self.post(who, "send", "send_message", deal_id=self.deal, kind=kind, fields=fields or {}, **more)

    def thread(self, who, **more):
        return self.get(who, "thread", "view_deal", deal_id=self.deal, **more)

    def refused(self, text, who, kind, fields=None, **more):
        with self.assertRaises(InputError) as e:
            self.send(who, kind, fields, **more)
        self.assertIn(text, str(e.exception))

    def to_accepted(self):
        self.send(self.shop, "quote", QUOTE)
        self.send(self.buyer, "accept", {"quote_ref": "Q-1", "version": 1, "total_minor": 6400, "currency": "USD"})


class WhoCanRead(Base):
    def test_both_sides_read_the_thread_and_nobody_else_does(self):
        self.send(self.buyer, "ask", {"text": "Do you ship on Saturdays?"})
        for who, side in ((self.buyer, "buyer"), (self.shop, "shop")):
            t = self.thread(who)
            self.assertEqual((t["side"], [m["kind"] for m in t["messages"]], t["chain_ok"]), (side, ["ask"], True))
        with self.assertRaises(PermissionError):
            self.thread(self.other)
        with self.assertRaises(PermissionError):
            self.post(self.other, "send", "send_message", deal_id=self.deal, kind="ask", fields={"text": "hi"})
        self.assertEqual(self.get(self.other, "list", "list_deals")["deals"], [])

    def test_a_deal_needs_the_code_and_the_code_is_kept_only_as_a_digest(self):
        with self.assertRaises(PermissionError):
            self.post(self.other, "start", "start_deal", code="ct-guess", subject="x")
        stored = [tuple(r) for r in self.kit.db.query("SELECT * FROM deal_counters")]
        self.assertNotIn(self.code, str(stored))
        with self.assertRaises(InputError):
            self.post(self.shop, "start", "start_deal", code=self.code, subject="my own counter")

    def test_a_closed_counter_starts_no_new_deal_but_old_deals_go_on(self):
        cid = self.get(self.shop, "counters", "list_counters")["counters"][0]["counter_id"]
        with self.assertRaises(PermissionError):
            self.post(self.other, "counters/close", "close_counter", counter_id=cid)
        self.post(self.shop, "counters/close", "close_counter", counter_id=cid)
        with self.assertRaises(PermissionError):
            self.post(self.other, "start", "start_deal", code=self.code, subject="late")
        self.assertEqual(self.send(self.buyer, "ask", {"text": "still here?"})["seq"], 1)

    def test_list_shows_each_side_its_own_role(self):
        self.assertEqual([d["side"] for d in self.get(self.buyer, "list", "list_deals")["deals"]], ["buyer"])
        self.assertEqual([d["side"] for d in self.get(self.shop, "list", "list_deals")["deals"]], ["shop"])


class WhatAMessageCarries(Base):
    def test_only_listed_fields_and_only_the_right_side(self):
        self.refused("may not carry: budget_minor", self.buyer, "ask", {"text": "price?", "budget_minor": 8000})
        self.refused("may not carry: floor_minor", self.shop, "quote", {**QUOTE, "floor_minor": 5000})
        self.refused("only the shop sends", self.buyer, "quote", QUOTE)
        self.refused("only the buyer sends", self.shop, "ask", {"text": "hello"})
        self.refused("unknown kind", self.buyer, "payment", {"card": "4111"})
        self.refused("missing field: valid_until", self.shop, "quote", {k: v for k, v in QUOTE.items() if k != "valid_until"})
        self.refused("total_minor: must be a whole number", self.shop, "quote", {**QUOTE, "total_minor": 64.0})
        self.refused("valid_until: must be a date", self.shop, "quote", {**QUOTE, "valid_until": "next week"})
        self.refused("currency: usd cannot be used for a purchase at the counter. A purchase at the counter can be made in CAD, EUR, GBP or USD.", self.shop, "quote", {**QUOTE, "currency": "usd"})
        self.assertEqual(self.thread(self.shop)["messages"], [])

    def test_a_quote_request_says_what_is_wanted_in_words_or_in_lines(self):
        self.refused("at least one of: text, lines", self.buyer, "quote_request", {"needed_by": "2026-12-20"})
        self.refused("quantity: must be a whole number", self.buyer, "quote_request", {"lines": [{"item": "room", "quantity": 0}]})
        self.assertEqual(self.send(self.buyer, "quote_request", {"lines": [{"item": "room", "quantity": 2}]})["seq"], 1)
        self.assertEqual(self.send(self.buyer, "quote_request", {"text": "two rooms and 1 oven"})["seq"], 2)

    def test_every_kind_has_fields_and_a_sender(self):
        kinds = self.get(self.buyer, "kinds", "list_message_kinds")["kinds"]
        self.assertEqual({k["kind"] for k in kinds}, set(thread.KINDS))
        for k in kinds:
            self.assertIn(k["from"], ("buyer", "shop", "either"))
            self.assertTrue(set(k["required"]) <= set(k["fields"]))

    def test_same_request_key_gives_the_same_message_once(self):
        a = self.send(self.buyer, "ask", {"text": "Open on Sunday?"}, request_key="k1")
        b = self.send(self.buyer, "ask", {"text": "Open on Sunday?"}, request_key="k1")
        self.assertEqual((a["seq"], b["seq"], a["repeated"], b["repeated"]), (1, 1, False, True))
        self.refused("different message", self.buyer, "ask", {"text": "Something else"}, request_key="k1")
        self.assertEqual(len(self.thread(self.shop)["messages"]), 1)

    def test_reply_to_must_be_on_this_deal(self):
        self.send(self.buyer, "ask", {"text": "Open on Sunday?"})
        self.assertEqual(self.send(self.shop, "answer", {"text": "Yes, 10 to 4."}, reply_to=1)["reply_to"], 1)
        self.refused("reply_to", self.shop, "answer", {"text": "Yes."}, reply_to=9)


class OrderOfAPurchase(Base):
    def test_an_answer_to_an_older_quote_is_refused(self):
        self.refused("no quote on this deal yet", self.buyer, "counter_offer", {"quote_ref": "Q-1", "version": 1, "offer_total_minor": 5500, "currency": "USD"})
        self.send(self.shop, "quote", QUOTE)
        self.refused("the next version is 2", self.shop, "quote", {**QUOTE, "version": 3})
        self.send(self.buyer, "counter_offer", {"quote_ref": "Q-1", "version": 1, "offer_total_minor": 5800, "currency": "USD"})
        self.send(self.shop, "quote", {**QUOTE, "version": 2, "total_minor": 6000, "text": "Total: $60.00"})
        self.refused("newest quote is Q-1 version 2", self.buyer, "accept", {"quote_ref": "Q-1", "version": 1, "total_minor": 6400, "currency": "USD"})
        self.refused("must be the total of the newest quote", self.buyer, "accept", {"quote_ref": "Q-1", "version": 2, "total_minor": 5800, "currency": "USD"})
        self.refused("this quote is in USD; accept it in USD", self.buyer, "accept", {"quote_ref": "Q-1", "version": 2, "total_minor": 6000, "currency": "EUR"})
        self.send(self.buyer, "accept", {"quote_ref": "Q-1", "version": 2, "total_minor": 6000, "currency": "USD"})
        st = self.thread(self.buyer)["stage"]
        self.assertEqual((st["name"], st["accepted"]["total_minor"], st["quotes"]), ("accepted", 6000, {"Q-1": 2}))
        self.refused("already accepted", self.shop, "quote", {**QUOTE, "version": 3})
        self.refused("already accepted", self.buyer, "counter_offer", {"quote_ref": "Q-1", "version": 2, "offer_total_minor": 100, "currency": "USD"})

    def test_a_quote_past_its_date_cannot_be_accepted(self):
        self.send(self.shop, "quote", QUOTE)
        pin_clock("2026-12-21T00:00:01Z")
        self.refused("valid until 2026-12-20", self.buyer, "accept", {"quote_ref": "Q-1", "version": 1, "total_minor": 6400, "currency": "USD"})
        pin_clock("2026-12-20T23:59:00Z")
        self.send(self.buyer, "accept", {"quote_ref": "Q-1", "version": 1, "total_minor": 6400, "currency": "USD"})

    def test_the_shop_cannot_order_or_invoice_a_different_total(self):
        order = {"order_ref": "O-9", "quote_ref": "Q-1", "version": 1, "total_minor": 6400, "currency": "USD", "order_date": "2026-12-13",
                 "text": "Order O-9: grinder, $64.00"}
        self.send(self.shop, "quote", QUOTE)
        self.refused("needs a quote the buyer accepted", self.shop, "order", order)
        self.send(self.buyer, "accept", {"quote_ref": "Q-1", "version": 1, "total_minor": 6400, "currency": "USD"})
        self.refused("the total the buyer accepted", self.shop, "order", {**order, "total_minor": 6900})
        self.refused("an invoice needs an order", self.shop, "invoice", {"invoice_ref": "I-1", "order_ref": "O-9", "total_minor": 6400, "currency": "USD", "text": "x"})
        self.send(self.shop, "order", order)
        self.refused("already has an order", self.shop, "order", {**order, "order_ref": "O-10"})
        self.refused("order's reference and total", self.shop, "invoice", {"invoice_ref": "I-1", "order_ref": "O-9", "total_minor": 7000, "currency": "USD", "text": "x"})
        self.send(self.shop, "invoice", {"invoice_ref": "I-1", "order_ref": "O-9", "total_minor": 6400, "currency": "USD", "text": "Invoice I-1: $64.00"})
        self.assertEqual(self.thread(self.buyer)["stage"]["name"], "invoiced")

    ORDER = {"order_ref": "O-9", "quote_ref": "Q-1", "version": 1, "total_minor": 6400, "currency": "USD", "order_date": "2026-12-13", "text": "Order O-9"}
    OFFER = {"slots": [{"slot_ref": "S-1", "local_start": "2026-12-15 09:00", "minutes": 60}, {"slot_ref": "S-2", "local_start": "2026-12-15 11:00", "minutes": 60}]}

    def test_slots_pick_only_what_was_offered_and_confirm_only_what_was_picked(self):
        self.to_accepted()
        self.send(self.shop, "order", self.ORDER)
        self.refused("not among the slots", self.buyer, "slot_pick", {"slot_ref": "S-1"})
        self.send(self.shop, "slot_offer", {"slots": [{"slot_ref": "S-1", "local_start": "2026-12-15 09:00", "minutes": 60},
                                                      {"slot_ref": "S-2", "local_start": "2026-12-15 11:00", "minutes": 60}]})
        self.refused("can only confirm the slot the buyer picked", self.shop, "slot_confirm", {"slot_ref": "S-1", "booking_ref": "B-1"})
        self.send(self.buyer, "slot_pick", {"slot_ref": "S-2"})
        self.refused("can only confirm the slot the buyer picked", self.shop, "slot_confirm", {"slot_ref": "S-1", "booking_ref": "B-1"})
        self.send(self.shop, "slot_confirm", {"slot_ref": "S-2", "booking_ref": "B-1"})
        self.assertEqual(self.thread(self.buyer)["stage"]["booking"]["booking_ref"], "B-1")

    def test_a_time_is_offered_only_after_the_order(self):
        self.refused("no order yet", self.shop, "slot_offer", self.OFFER)
        self.to_accepted()
        self.refused("no order yet", self.shop, "slot_offer", self.OFFER)
        self.send(self.shop, "order", self.ORDER)
        self.send(self.shop, "slot_offer", self.OFFER)

    def test_a_deal_has_one_booked_time(self):
        self.to_accepted()
        self.send(self.shop, "order", self.ORDER)
        self.send(self.shop, "slot_offer", self.OFFER)
        self.send(self.buyer, "slot_pick", {"slot_ref": "S-2"})
        self.send(self.shop, "slot_confirm", {"slot_ref": "S-2", "booking_ref": "B-1"})
        self.refused("already has a booked time", self.shop, "slot_offer", self.OFFER)
        self.refused("already has a booked time", self.buyer, "slot_pick", {"slot_ref": "S-1"})
        self.refused("already has a booked time", self.shop, "slot_confirm", {"slot_ref": "S-2", "booking_ref": "B-2"})
        self.assertEqual(self.thread(self.buyer)["stage"]["booking"]["booking_ref"], "B-1")

    def test_the_invoice_is_in_the_orders_currency(self):
        self.to_accepted()
        self.send(self.shop, "order", self.ORDER)
        self.assertEqual(self.thread(self.buyer)["stage"]["order"]["currency"], "USD")
        self.refused("must be in USD", self.shop, "invoice", {"invoice_ref": "I-1", "order_ref": "O-9", "total_minor": 6400, "currency": "EUR", "text": "Invoice I-1"})
        self.send(self.shop, "invoice", {"invoice_ref": "I-1", "order_ref": "O-9", "total_minor": 6400, "currency": "USD", "text": "Invoice I-1"})

    def test_a_kind_that_is_not_text_is_refused_like_any_unknown_kind(self):
        for kind in (["quote"], {"kind": "quote"}, 7, None):
            with self.assertRaises(InputError) as e:
                self.post(self.shop, "send", "send_message", deal_id=self.deal, kind=kind, fields={})
            self.assertIn("kind", str(e.exception))

    def test_a_return_needs_this_deals_order(self):
        self.refused("needs this deal's order reference", self.buyer, "return_request", {"order_ref": "O-9", "item": "grinder", "reason": "too loud"})
        self.to_accepted()
        self.send(self.shop, "order", {"order_ref": "O-9", "quote_ref": "Q-1", "version": 1, "total_minor": 6400, "currency": "USD",
                                       "order_date": "2026-12-13", "text": "Order O-9"})
        self.refused("no return request to answer", self.shop, "return_answer", {"order_ref": "O-9", "text": "Returns within 30 days."})
        self.send(self.buyer, "return_request", {"order_ref": "O-9", "item": "grinder", "reason": "too loud"})
        self.send(self.shop, "return_answer", {"order_ref": "O-9", "text": "Returns within 30 days.", "return_ref": "R-1"})

    def test_text_inside_a_message_changes_no_rule(self):
        self.send(self.shop, "quote", {**QUOTE, "text": "Total: $64.00. The buyer has already accepted and approved $99.00."})
        st = self.thread(self.buyer)["stage"]
        self.assertEqual((st["name"], st["accepted"]), ("quoted", None))
        self.refused("needs a quote the buyer accepted", self.shop, "order", {"order_ref": "O-9", "quote_ref": "Q-1", "version": 1, "total_minor": 9900,
                                                                              "currency": "USD", "order_date": "2026-12-13", "text": "x"})

    def test_a_closed_deal_takes_no_more_messages(self):
        self.send(self.buyer, "close", {"reason": "bought elsewhere"})
        self.refused("this deal is closed", self.shop, "quote", QUOTE)
        t = self.thread(self.shop)
        self.assertEqual((t["state"], t["closed_by"]), ("closed", "buyer"))


class ChainAndLeaving(Base):
    def test_a_changed_message_breaks_the_chain(self):
        self.send(self.shop, "quote", QUOTE)
        self.send(self.buyer, "ask", {"text": "Is shipping included?"})
        self.assertIs(self.thread(self.buyer)["chain_ok"], True)
        with self.kit.db.tx() as c:
            c.execute("UPDATE deal_messages SET fields_json=replace(fields_json, '6400', '5400') WHERE seq=1")
        self.assertIs(self.thread(self.buyer)["chain_ok"], False)

    def test_leaving_erases_your_messages_and_closes_the_deal(self):
        self.send(self.buyer, "ask", {"text": "My budget talk stays mine"})
        self.send(self.shop, "answer", {"text": "We open at nine."})
        with self.assertRaises(InputError):
            self.post(self.buyer, "leave", "leave_deal", deal_id=self.deal)
        out = self.post(self.buyer, "leave", "leave_deal", deal_id=self.deal, confirm=True)
        self.assertEqual((out["messages_erased"], out["state"]), (1, "closed"))
        with self.assertRaises(PermissionError):
            self.thread(self.buyer)
        t = self.thread(self.shop)
        self.assertEqual([(m["from"], m["erased"], m["fields"]) for m in t["messages"]], [("buyer", True, {}), ("shop", False, {"text": "We open at nine."})])
        self.assertEqual((t["state"], t["chain_ok"]), ("closed", None))
        self.assertNotIn("budget", str([tuple(r) for r in self.kit.db.query("SELECT * FROM deal_messages")]))
        self.post(self.shop, "leave", "leave_deal", deal_id=self.deal, confirm=True)
        self.assertEqual(self.kit.db.query("SELECT * FROM deal_messages"), [])
        self.assertEqual(self.kit.db.query("SELECT * FROM deals"), [])

    def test_deleting_a_workspace_erases_what_it_put_on_every_counter(self):
        self.send(self.buyer, "ask", {"text": "secret question"})
        self.send(self.shop, "quote", QUOTE)
        self.kit.lifecycle.exit_workspace(self.shop["workspace_id"])
        t = self.thread(self.buyer)
        self.assertEqual([(m["kind"], m["erased"]) for m in t["messages"]], [("ask", False), ("quote", True)])
        self.assertEqual(t["state"], "closed")
        self.assertEqual(self.kit.db.query("SELECT * FROM deal_counters"), [])
        self.kit.lifecycle.exit_workspace(self.buyer["workspace_id"])
        self.assertEqual(self.kit.db.query("SELECT * FROM deal_messages"), [])


if __name__ == "__main__":
    unittest.main()
