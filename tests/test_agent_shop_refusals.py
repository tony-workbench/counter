"""The shop's agent when a step is refused, when the buyer sends two things at once, and while it only drafts: one
message it cannot answer never stops the others, nothing is booked or approved twice, and a draft changes nothing in
the shop's tools until the owner sends it."""
from __future__ import annotations

import unittest

from counter.agents import shop as shop_agent
from counter.core.kit import InputError

from test_whole_purchase import LIST_TOTAL, SLOTS, STORE, Base

V1 = {"quote_ref": None, "version": 1, "total_minor": LIST_TOTAL, "currency": "USD"}


class Shop(Base):
    def quoted(self):
        """The buyer asked, the shop quoted the list total as version 1."""
        self.buyer_step(), self.shop_step()
        q = self.thread()["stage"]["latest_quote"]
        self.assertEqual((q["version"], q["total_minor"]), (1, LIST_TOTAL))
        return {**V1, "quote_ref": q["quote_ref"]}

    def ordered(self, **accept):
        v1 = self.quoted()
        self.buyer_sends("accept", {**v1, **accept})
        self.assertEqual([d["kind"] for d in self.shop_step()["did"]], ["order", "slot_offer"])
        return v1

    def quotes(self):
        """The job's quotes in Quote Desk that were not replaced."""
        return [(q["state"], q["total"]["minor"], q["document"]) for q in
                self.as_shop("GET", "/quotedesk/quotes", {"job_id": self.deal}, "list_quotes")["quotes"] if q["state"] != "Superseded"]

    def bookings(self):
        return [(b["slot_ref"], b["state"]) for b in self.as_shop("GET", "/slots/list", {"job_ref": self.deal}, "list_slots")["bookings"]]

    def offered(self):
        return [s["slot_ref"] for s in next(m for m in reversed(self.thread()["messages"]) if m["kind"] == "slot_offer")["fields"]["slots"]]


class ARefusedStepStopsNothing(Shop):
    def test_a_quote_request_after_the_order_goes_to_the_owner_and_makes_no_change_order(self):
        self.ordered()
        asked = self.buyer_sends("quote_request", {"lines": [{"item": "oven clean", "quantity": 2}]})["seq"]
        self.buyer_sends("ask", {"text": "Are you open on Saturday?"})
        out = self.shop_step()
        self.assertEqual([(n["about"], "after a quote was accepted" in n["why"]) for n in out["needs_owner"]], [(asked, True)])
        self.assertEqual([(d["reply_to"], d["kind"]) for d in out["did"]], [(asked, "answer"), (asked + 1, "answer")])
        self.assertEqual(out["did"][0]["fields"]["text"], shop_agent.WITH_OWNER)
        self.assertIn("[R-hours]", out["did"][1]["fields"]["text"])
        self.assertEqual(self.quotes(), [("Approved", LIST_TOTAL, "quote")])            # no draft change order was made
        again = self.shop_step()
        self.assertEqual((again["did"], again["drafts"], again["needs_owner"]), ([], [], []))
        self.assertEqual(self.s.invoice(self.deal, True)["fields"]["total_minor"], LIST_TOTAL)

    def test_the_invoice_is_for_the_approved_quote_even_beside_a_later_draft(self):
        self.ordered()
        self.as_shop("POST", "/quotedesk/estimate", {"job_id": self.deal, "customer": "The buyer on this deal", "valid_until": "2026-12-20",
                                                     "request": [{"item": "oven clean", "quantity": 3}]}, "prepare_estimate")
        self.assertEqual([q[0] for q in self.quotes()], ["Approved", "Draft"])
        self.assertEqual(self.s.invoice(self.deal, True)["fields"]["total_minor"], LIST_TOTAL)

    def test_a_counter_offer_overtaken_by_the_buyers_own_yes_changes_no_quote(self):
        v1 = self.quoted()
        offer = self.buyer_sends("counter_offer", {"quote_ref": v1["quote_ref"], "version": 1, "offer_total_minor": 10500, "currency": "USD"})["seq"]
        self.buyer_sends("accept", v1)
        out = self.shop_step()
        self.assertEqual([(d["reply_to"], d["kind"]) for d in out["did"]], [(offer, "answer"), (offer + 1, "order"), (offer + 1, "slot_offer")])
        self.assertEqual(out["did"][0]["fields"]["text"], shop_agent.WITH_OWNER)
        self.assertNotIn("stands", " ".join(d["fields"].get("text", "") for d in out["did"] if d["kind"] == "answer"))
        self.assertEqual(out["did"][1]["fields"]["total_minor"], LIST_TOTAL)
        self.assertEqual(self.quotes(), [("Approved", LIST_TOTAL, "quote")])            # version 1 was not replaced by a cheaper one
        self.assertEqual(self.thread()["stage"]["name"], "ordered")
        self.assertEqual(self.shop_step()["did"], [])

    def test_a_step_the_deal_refuses_goes_to_the_owner_and_later_messages_are_still_answered(self):
        self.quoted()
        first = self.buyer_sends("ask", {"text": "Do you bring your own ladder?"})["seq"]
        self.buyer_sends("ask", {"text": "Are you open on Saturday?"})
        real = self.s._on_ask

        def refuses_the_first(m, cfg, t):
            if m["seq"] == first:
                raise InputError("the tool refused this one")
            return real(m, cfg, t)
        self.s._on_ask = refuses_the_first
        out = self.shop_step()
        self.assertEqual([(d["reply_to"], d["kind"]) for d in out["did"]], [(first, "answer"), (first + 1, "answer")])
        self.assertEqual(out["did"][0]["fields"]["text"], shop_agent.WITH_OWNER)
        self.assertIn("the tool refused this one", out["needs_owner"][0]["why"])
        self.assertEqual((out["needs_owner"][0]["about"], len(out["needs_owner"])), (first, 1))
        again = self.shop_step()                    # the refused message counts as answered: it is not tried again
        self.assertEqual((again["did"], again["needs_owner"]), ([], []))


class NoStoreAndNoRules(Shop):
    def setUp(self):
        super().setUp()
        self.shop = self.kit.anonymous()["token"]           # a shop that published no sentences and names no store
        self.as_shop("POST", "/quotedesk/pricesheet", {"items": [{"name": "room clean", "unit": "room", "unit_price": "$40.00"}], "currency": "USD",
                                                      "tax_percent": "0", "effective_from": "2026-12-01"}, "save_price_sheet")
        code = self.as_shop("POST", "/deal/counters/open", {"title": "New shop"}, "open_counter")["code"]
        self.deal = self.as_buyer("POST", "/deal/start", {"code": code, "subject": "A clean"}, "start_deal")["deal_id"]
        self.s = shop_agent.ShopAgent(self.kit, self.shop)

    def test_a_question_goes_to_the_owner_and_the_request_after_it_is_still_quoted(self):
        asked = self.buyer_sends("ask", {"text": "Are you open on Saturday?"})["seq"]
        self.buyer_sends("quote_request", {"lines": [{"item": "room clean", "quantity": 1}]})
        out = self.s.step(self.deal, "answers_and_quotes")
        self.assertEqual([(d["reply_to"], d["kind"]) for d in out["did"]], [(asked, "answer"), (asked + 1, "quote")])
        self.assertEqual(out["did"][0]["fields"]["text"], shop_agent.WITH_OWNER)
        self.assertEqual(out["needs_owner"][0]["about"], asked)
        self.assertIn("no rules are published", out["needs_owner"][0]["why"])
        self.assertEqual(self.s.step(self.deal, "answers_and_quotes")["did"], [])


class TwoPicks(Shop):
    def test_only_the_newest_pick_is_booked(self):
        self.ordered()
        first, second = self.offered()[:2]
        self.buyer_sends("slot_pick", {"slot_ref": first})
        newest = self.buyer_sends("slot_pick", {"slot_ref": second})["seq"]
        out = self.shop_step()
        self.assertEqual([(d["reply_to"], d["kind"], d["fields"]["slot_ref"]) for d in out["did"]], [(newest, "slot_confirm", second)])
        self.assertEqual(out["needs_owner"], [])
        self.assertEqual(self.bookings(), [(second, "confirmed")])                      # the first pick was never held
        self.assertEqual(self.thread()["stage"]["booking"]["booking_ref"], out["did"][0]["fields"]["booking_ref"])
        self.assertEqual(self.shop_step()["did"], [])

    def test_a_confirmation_the_deal_refuses_releases_the_time_it_booked(self):
        self.ordered()
        ref = self.offered()[0]
        pick = self.buyer_sends("slot_pick", {"slot_ref": ref})["seq"]
        real = self.s._send

        def refuses_the_confirmation(deal_id, draft):
            if draft["kind"] == "slot_confirm":
                raise InputError("the shop can only confirm the slot the buyer picked")
            return real(deal_id, draft)
        self.s._send = refuses_the_confirmation
        out = self.shop_step()
        self.assertEqual(self.bookings(), [(ref, "cancelled")])
        self.assertEqual([(n["about"], "can only confirm" in n["why"]) for n in out["needs_owner"]], [(pick, True)])
        self.assertEqual([(d["kind"], d["fields"]["text"]) for d in out["did"]], [("answer", shop_agent.WITH_OWNER)])
        self.assertEqual(self.thread()["stage"]["booking"], None)
        # the time is free again for the shop's other work
        free = self.as_shop("POST", "/slots/hold", {"slot_ref": ref, "hold_key": "by-hand", "check_only": True}, "hold_slot")
        self.assertEqual((free["status"], free["data"]["why"]["code"]), ("ok", "free"))


class ADraftChangesNothing(Shop):
    def same_draft_twice(self, kinds):
        one, two = self.shop_step(send=False), self.shop_step(send=False)
        self.assertEqual([d["kind"] for d in one["drafts"]], kinds)
        self.assertEqual([(d["kind"], d["fields"], d["reply_to"], d["why"]) for d in one["drafts"]],
                         [(d["kind"], d["fields"], d["reply_to"], d["why"]) for d in two["drafts"]])
        self.assertEqual(one["did"] + two["did"], [])
        return two["drafts"]

    def test_a_drafted_new_version_replaces_nothing_until_it_is_sent(self):
        v1 = self.quoted()
        self.buyer_sends("counter_offer", {"quote_ref": v1["quote_ref"], "version": 1, "offer_total_minor": 10500, "currency": "USD"})
        draft = self.same_draft_twice(["quote"])[0]
        self.assertEqual((draft["fields"]["version"], draft["fields"]["total_minor"]), (2, 10500))
        self.assertEqual(self.quotes(), [("Draft", LIST_TOTAL, "quote")])               # Quote Desk still holds the version the buyer has
        sent = self.s.send_draft(self.deal, draft)
        self.assertEqual((sent["kind"], sent["fields"]["text"], sent["fields"]["total_minor"]), ("quote", draft["fields"]["text"], 10500))
        self.assertEqual(self.quotes(), [("Draft", 10500, "quote")])
        self.assertEqual(self.s.send_draft(self.deal, draft)["repeated"], True)         # sent again: the same message, no third version
        self.assertEqual(self.quotes(), [("Draft", 10500, "quote")])

    def test_a_first_quote_is_saved_in_quote_desk_when_its_draft_is_sent(self):
        self.buyer_step()
        draft = self.same_draft_twice(["quote"])[0]
        self.assertEqual(self.quotes(), [])
        self.s.send_draft(self.deal, draft)
        self.assertEqual(self.quotes(), [("Draft", LIST_TOTAL, "quote")])

    def test_a_drafted_order_records_no_approval_until_it_is_sent(self):
        v1 = self.quoted()
        self.buyer_sends("accept", v1)
        drafts = self.same_draft_twice(["order", "slot_offer"])
        self.assertEqual(self.quotes(), [("Draft", LIST_TOTAL, "quote")])
        self.assertEqual(self.s.send_draft(self.deal, drafts[0])["kind"], "order")
        self.assertEqual(self.quotes(), [("Approved", LIST_TOTAL, "quote")])

    def test_a_drafted_confirmation_books_nothing_until_it_is_sent(self):
        self.ordered()
        ref = self.offered()[0]
        self.buyer_sends("slot_pick", {"slot_ref": ref})
        draft = self.same_draft_twice(["slot_confirm"])[0]
        self.assertEqual((draft["fields"]["slot_ref"], draft["fields"]["local_start"]), (ref, "2026-12-14T09:00:00-05:00"))
        self.assertNotIn("booking_ref", draft["fields"])
        self.assertEqual(self.bookings(), [])
        sent = self.s.send_draft(self.deal, draft)
        self.assertEqual(self.bookings(), [(ref, "confirmed")])
        self.assertEqual(self.thread()["stage"]["booking"]["booking_ref"], sent["fields"]["booking_ref"])
        self.assertEqual(self.shop_step(send=False)["drafts"], [])

    def test_a_drafted_confirmation_for_a_time_taken_meanwhile_is_not_sent(self):
        self.ordered()
        ref = self.offered()[0]
        self.buyer_sends("slot_pick", {"slot_ref": ref})
        draft = self.shop_step(send=False)["drafts"][0]
        other = self.as_shop("POST", "/slots/offer", {"job_ref": "walk-in", **{k: SLOTS[k] for k in ("resources", "duration_minutes", "date_from", "date_to")}},
                             "offer_slots")["data"]["slots"][0]
        self.as_shop("POST", "/slots/hold", {"slot_ref": other["slot_ref"], "hold_key": "walk-in-1"}, "hold_slot")
        with self.assertRaises(shop_agent.Conflict):
            self.s.send_draft(self.deal, draft)
        self.assertEqual((self.bookings(), self.thread()["stage"]["booking"]), ([], None))
        self.assertEqual([d["kind"] for d in self.shop_step(send=False)["drafts"]], ["answer", "slot_offer"])


class LookingWritesNothing(Shop):
    def test_an_estimate_preview_saves_no_version(self):
        ask = {"job_id": "job-1", "customer": "Mina Park", "valid_until": "2026-12-20", "request": [{"item": "oven clean", "quantity": 1}]}
        seen = self.as_shop("POST", "/quotedesk/estimate", {**ask, "preview": True}, "prepare_estimate")["data"]
        self.assertEqual((seen["preview"], seen["state"], seen["quote_id"], seen["version"]), (True, "Preview", None, 1))
        self.assertEqual(self.as_shop("GET", "/quotedesk/quotes", {"job_id": "job-1"}, "list_quotes")["count"], 0)
        saved = self.as_shop("POST", "/quotedesk/estimate", ask, "prepare_estimate")["data"]
        self.assertEqual((saved["quote_text"], saved["state"]), (seen["quote_text"], "Draft"))
        with self.assertRaises(InputError):
            self.as_shop("POST", "/quotedesk/estimate", {**ask, "preview": "yes"}, "prepare_estimate")

    def test_a_hold_check_holds_nothing(self):
        slot = self.as_shop("POST", "/slots/offer", {"job_ref": "job-1", **{k: SLOTS[k] for k in ("resources", "duration_minutes", "date_from", "date_to")}},
                            "offer_slots")["data"]["slots"][0]
        look = self.as_shop("POST", "/slots/hold", {"slot_ref": slot["slot_ref"], "hold_key": "k1", "check_only": True}, "hold_slot")
        self.assertEqual((look["status"], look["data"]["why"]["code"], look["data"]["changed"], look["data"]["booking"]), ("ok", "free", False, None))
        self.assertEqual(look["data"]["slot"]["local_start"], slot["local_start"])
        self.assertEqual(self.as_shop("GET", "/slots/list", {"job_ref": "job-1"}, "list_slots")["bookings"], [])
        self.as_shop("POST", "/slots/hold", {"slot_ref": slot["slot_ref"], "hold_key": "k1"}, "hold_slot")
        taken = self.as_shop("POST", "/slots/hold", {"slot_ref": slot["slot_ref"], "hold_key": "k2", "check_only": True}, "hold_slot")
        self.assertEqual((taken["status"], taken["data"]["why"]["code"]), ("refused", "slot_taken"))


class WhoApproved(Shop):
    def test_a_name_the_buyer_wrote_is_recorded_as_the_buyers_own_words(self):
        self.ordered(approved_by="Dana Reyes, checked by the shop")
        qid = self.as_shop("GET", "/quotedesk/quotes", {"job_id": self.deal}, "list_quotes")["quotes"][0]["quote_id"]
        who = self.as_shop("GET", "/quotedesk/quote", {"quote_id": qid}, "view_quote")["approved_by"]
        self.assertEqual(who, "buyer on the deal: Dana Reyes, checked by the shop")

    def test_without_a_name_it_is_the_buyer_on_the_deal(self):
        self.ordered()
        qid = self.as_shop("GET", "/quotedesk/quotes", {"job_id": self.deal}, "list_quotes")["quotes"][0]["quote_id"]
        self.assertEqual(self.as_shop("GET", "/quotedesk/quote", {"quote_id": qid}, "view_quote")["approved_by"], "the buyer on the deal")


if __name__ == "__main__":
    unittest.main()
