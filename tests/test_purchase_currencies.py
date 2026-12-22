"""A whole purchase is refused early in a currency the buyer's check of a quote cannot handle. The shop's tools take
yen when used by themselves; the deal, the buyer's agent and the shop's agent say no before a quote in yen could
reach the buyer, each with one plain sentence that names the four currencies a purchase can use."""
from __future__ import annotations

import json
import unittest

from counter.core.kit import InputError
from counter.core.money import MINOR_DIGITS, PURCHASE_CURRENCIES, PURCHASE_CURRENCY_RULE, not_for_a_purchase
from counter.deal import thread
from counter.haggle import engine as haggle

from test_agents_http import Base as HttpBase
from test_whole_purchase import SHEET, WANT, Base, po

YEN_SHEET = {"items": [{"name": "room clean", "unit": "room", "unit_price": "¥4,000", "floor_minor": 3500},
                       {"name": "oven clean", "unit": "oven", "unit_price": "¥3,000", "floor_minor": 2500}],
             "currency": "JPY", "tax_percent": "10", "effective_from": "2026-12-02"}
YEN_QUOTE = {"quote_ref": "Q-1", "version": 1, "text": "Room clean x 2: ¥8,000\nTotal: ¥8,000", "currency": "JPY", "total_minor": 8000,
             "valid_until": "2026-12-20"}
SAYS = "JPY cannot be used for a purchase at the counter. A purchase at the counter can be made in CAD, EUR, GBP or USD."


class OneList(unittest.TestCase):
    def test_the_purchase_currencies_are_exactly_the_ones_the_buyers_check_handles(self):
        self.assertEqual(set(PURCHASE_CURRENCIES), set(haggle.SUPPORTED))
        self.assertEqual(thread.CURRENCIES, PURCHASE_CURRENCIES)
        self.assertLess(set(PURCHASE_CURRENCIES), set(MINOR_DIGITS))        # the tools by themselves keep more
        for cur in PURCHASE_CURRENCIES:
            self.assertIn(cur, PURCHASE_CURRENCY_RULE)
            self.assertIsNone(not_for_a_purchase(cur))

    def test_the_sentence_names_the_currency_and_the_four_that_work(self):
        self.assertEqual(not_for_a_purchase("JPY"), SAYS)
        for nothing in (None, "", "  ", 5, ["USD"]):
            self.assertEqual(not_for_a_purchase(nothing), "A purchase needs a currency. " + PURCHASE_CURRENCY_RULE)


class TheDealRefusesIt(Base):
    def shop_sends(self, kind, fields):
        return self.as_shop("POST", "/deal/send", {"deal_id": self.deal, "kind": kind, "fields": fields}, "send_message")

    def test_a_quote_in_yen_is_refused_when_it_is_posted_and_leaves_no_message(self):
        with self.assertRaises(InputError) as e:
            self.shop_sends("quote", YEN_QUOTE)
        self.assertEqual(str(e.exception), "currency: " + SAYS)
        self.assertEqual(self.thread()["messages"], [])
        self.shop_sends("quote", {**YEN_QUOTE, "currency": "GBP"})
        self.assertEqual(self.thread()["stage"]["latest_quote"]["currency"], "GBP")

    def test_every_kind_of_message_that_carries_money_is_refused_in_yen(self):
        carries = sorted(k for k, v in thread.KINDS.items() if "currency" in v["fields"])
        self.assertEqual(carries, ["accept", "counter_offer", "invoice", "order", "quote"])
        for kind in carries:
            fields = {name: "JPY" if name == "currency" else None for name in thread.KINDS[kind]["required"]}
            with self.assertRaises(thread.DealError) as e:
                thread._currency(fields["currency"])
            self.assertEqual(str(e.exception), SAYS, kind)
            self.assertIs(thread.KINDS[kind]["fields"]["currency"], thread._currency, kind)

    def test_a_counter_offer_in_yen_is_refused_with_the_same_sentence(self):
        self.shop_sends("quote", {**YEN_QUOTE, "currency": "USD"})
        with self.assertRaises(InputError) as e:
            self.buyer_sends("counter_offer", {"quote_ref": "Q-1", "version": 1, "offer_total_minor": 7000, "currency": "JPY"})
        self.assertEqual(str(e.exception), "currency: " + SAYS)

    def test_a_dollar_purchase_is_quoted_as_before(self):
        self.buyer_step(), self.shop_step()
        q = self.thread()["stage"]["latest_quote"]
        self.assertEqual((q["currency"], q["version"]), ("USD", 1))


class TheBuyersAgentRefusesIt(Base):
    def test_a_budget_in_yen_is_refused_before_anything_is_asked_or_checked(self):
        with self.assertRaises(InputError) as e:
            self.b.step(self.deal, {**po("¥10,500"), "currency": "JPY"}, "questions_and_counter_offers", want=WANT)
        self.assertEqual(str(e.exception), "purchase_order.currency: " + SAYS)
        self.assertEqual(self.thread()["messages"], [])
        self.assertEqual(self.thread()["checks"], [])

    def test_a_purchase_order_with_no_currency_is_not_refused_by_this_rule(self):
        self.buyer_step(), self.shop_step()
        order = {k: v for k, v in po().items() if k != "currency"}
        out = self.b.step(self.deal, order, "questions_and_counter_offers", want=WANT)
        self.assertEqual([n["what"] for n in out["needs_you"]], ["decide"])


class TheShopsAgentRefusesIt(Base):
    def setUp(self):
        super().setUp()
        self.as_shop("POST", "/quotedesk/pricesheet", YEN_SHEET, "save_price_sheet")       # Quote Desk by itself takes yen

    def quotes(self):
        return self.as_shop("GET", "/quotedesk/quotes", {"job_id": self.deal}, "list_quotes")["quotes"]

    def test_quote_desk_alone_still_quotes_in_yen(self):
        est = self.as_shop("POST", "/quotedesk/estimate", {"job_id": "a walk-in job", "customer": "A walk-in customer", "valid_until": "2026-12-20",
                                                           "request": WANT}, "prepare_estimate")
        self.assertEqual((est["status"], est["data"]["currency"], est["data"]["total"]["minor"]), ("ok", "JPY", 12100))

    def test_a_request_on_a_deal_gets_no_quote_and_the_owner_is_told_why(self):
        self.buyer_step()
        out = self.shop_step()
        self.assertEqual([d["kind"] for d in out["did"]], ["answer"])
        self.assertEqual(len(out["needs_owner"]), 1)
        why = out["needs_owner"][0]["why"]
        self.assertIn("your price sheet is in JPY", why)
        self.assertIn(SAYS, why)
        self.assertEqual(self.thread()["stage"]["latest_quote"], None)
        self.assertEqual(self.quotes(), [])                                # nothing was priced or saved for the deal
        again = self.shop_step()
        self.assertEqual((again["did"], again["needs_owner"]), ([], []))

    def test_with_a_dollar_sheet_in_force_again_the_same_shop_quotes(self):
        self.as_shop("POST", "/quotedesk/pricesheet", {**SHEET, "effective_from": "2026-12-03"}, "save_price_sheet")
        self.buyer_step()
        self.assertEqual([d["kind"] for d in self.shop_step()["did"]], ["quote"])
        self.assertEqual(self.thread()["stage"]["latest_quote"]["currency"], "USD")


class OverHttp(HttpBase):
    """The same refusals as a caller of the server sees them: status 400 and the plain sentence."""

    def test_a_yen_quote_and_a_yen_budget_answer_400_with_the_sentence(self):
        code, body = self.post("/deal/send", self.shop, {"deal_id": self.deal, "kind": "quote", "fields": YEN_QUOTE}, "send_message")
        self.assertEqual(code, 400, body)
        self.assertIn(SAYS, json.dumps(body, ensure_ascii=False))
        code, body = self.post("/agents/buyer/step", self.buyer, {"deal_id": self.deal, "purchase_order": {**po(), "currency": "JPY"}, "want": WANT})
        self.assertEqual(code, 400, body)
        self.assertIn(SAYS, json.dumps(body, ensure_ascii=False))


if __name__ == "__main__":
    unittest.main()
