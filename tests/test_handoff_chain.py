"""One purchase carried across the tools by hand-offs, starting from an empty workspace.

Every value is typed in here the way a buyer fills in the empty forms: a budget and a pasted quote in Haggle, a pasted
contract in Fine Print, a store's return rule and an order in Return By, a recall notice and a label value in Recall
Check. A field confirmed in one tool reaches the next only through a hand-off the buyer accepted; a hand-off that was
only proposed or declined carries nothing.
"""
from __future__ import annotations

import shutil
import tempfile
import unittest

from counter.sdk import Client

QUOTE = ("Quote 7 from Corner Mill\nItem: burr coffee grinder, model BG-20\nTotal including shipping: $64.00\n"
         "Sales tax: included\nValid until: 2099-01-31")
TERMS = ("Service plan terms. Section 1. This plan renews automatically every year unless you cancel at least 30 days "
         "before the renewal date. Section 2. Cancel by written notice to the address on your invoice.")
NOTICE = {"category": "consumer_product", "number": "R-1", "title": "Burr grinders", "brand": "Corner Mill",
          "product_name": "coffee grinder", "models": "BG-20", "affected": "Units with lot codes 100 through 200.",
          "remedy": "Stop using it and ask for a refund.", "link": "https://www.cpsc.gov/Recalls"}


class _QuoteInAPurchase(unittest.TestCase):
    """An empty workspace with one checked quote in one purchase record."""

    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="dk-chain-")
        self.c = Client(home=self.home)
        self.assertEqual(self.c.results(), [], "a new workspace starts empty")
        self.quote = self.c.evaluate_quote({
            "purchase_order": {"title": "Coffee grinder", "currency": "USD", "quantity": 1, "budget": "$80.00",
                               "acceptance": {"method": "inspection_on_delivery", "detail": "grind a test batch"}},
            "quote": {"text": QUOTE, "seller": {"seller_id": "corner-mill", "display_name": "Corner Mill"}}})
        self.dossier = self.c.kit.new_dossier(self.c.token, "Coffee grinder")
        self.c.kit.attach(self.c.token, self.dossier, self.quote["result_id"], None)

    def tearDown(self):
        self.c.kit.db.close()
        shutil.rmtree(self.home, ignore_errors=True)

    def link(self, result_id, to, values, accept=True):
        h = self.c.propose_link(result_id, to, values, self.dossier)
        if accept is not None:
            self.c.decide_link(h["handoff_id"], accept)
        return h


class HandoffChain(_QuoteInAPurchase):
    def test_quote_to_contract_order_and_label(self):
        self.assertEqual(self.quote["status"], "within_budget")
        # Haggle -> Fine Print: the contract the seller sent joins the same purchase record
        h = self.link(self.quote["result_id"], "fineprint", {"seller_id": "corner-mill", "item_title": "burr coffee grinder",
                                                              "quote_version": "1", "contract_ref": "grinder-plan"})
        terms = self.c.review_clauses({"text": TERMS, "title": "Grinder service plan", "handoff_id": h["handoff_id"]})
        # Haggle -> Return By: the store and the order date confirmed in Haggle fill the order
        store = self.c.add_store("Corner Mill", days=30, start_event="delivery")["saved"]
        h = self.link(self.quote["result_id"], "returnby", {"seller_name": "Corner Mill", "item_title": "burr coffee grinder",
                                                             "order_date": "2026-11-20", "channel": "online",
                                                             "merchant_id": store["merchant_id"]})
        order = self.c.resolve_returns({"order": {"items": [{"title": "Burr coffee grinder", "delivered_on": "2026-11-24"}]},
                                        "handoff_id": h["handoff_id"]})
        used = order["data"]["handoff"]
        self.assertTrue(used["used"])
        self.assertEqual(used["fields"], {"merchant_id": store["merchant_id"], "order_date": "2026-11-20"})
        self.assertEqual(order["data"]["order"]["merchant_how"], "from a hand-off you accepted")
        self.assertEqual(order["data"]["items"][0]["last_date"], "2026-12-23")
        # Return By -> Recall Check: brand, model and product name count as confirmed label values
        h = self.link(order["result_id"], "recallcheck", {"item_title": "Burr coffee grinder", "brand": "Corner Mill",
                                                          "model": "BG-20", "product_name": "coffee grinder"})
        self.c.add_notices(form=NOTICE)
        label = self.c.check_recalls({"category": "consumer_product", "identifiers": {"lot": "150"}, "handoff_id": h["handoff_id"]})
        self.assertEqual(label["status"], "matches")
        self.assertEqual(sorted(label["data"]["handoff"]["used_as_confirmed"]), ["brand", "model", "product_name"])
        # one purchase record holds all four results and both accepted links
        view = self.c.dossier(self.dossier)
        self.assertEqual(sorted((i["product"], i["result_id"]) for i in view["items"]),
                         sorted([("haggle", self.quote["result_id"]), ("fineprint", terms["result_id"]),
                                 ("returnby", order["result_id"]), ("recallcheck", label["result_id"])]))
        self.assertEqual(sorted((x["to_product"], x["state"]) for x in view["handoffs"]),
                         [("fineprint", "accepted"), ("recallcheck", "accepted"), ("returnby", "accepted")])

    def test_a_link_not_accepted_carries_nothing(self):
        store = self.c.add_store("Corner Mill", days=30, start_event="delivery")["saved"]
        for accept in (None, False):
            h = self.link(self.quote["result_id"], "returnby", {"order_date": "2026-11-20", "merchant_id": store["merchant_id"]}, accept)
            order = self.c.resolve_returns({"order": {"items": [{"title": "Burr coffee grinder", "delivered_on": "2026-11-24"}]},
                                            "handoff_id": h["handoff_id"]})
            self.assertFalse(order["data"]["handoff"]["used"], accept)
            self.assertIsNone(order["data"]["order"]["order_date"], accept)
        self.c.add_notices(form=NOTICE)
        h = self.link(order["result_id"], "recallcheck", {"brand": "Corner Mill", "model": "BG-20", "product_name": "coffee grinder"}, None)
        label = self.c.check_recalls({"category": "consumer_product", "identifiers": {"lot": "150"}, "handoff_id": h["handoff_id"]})
        self.assertFalse(label["data"]["handoff"]["accepted"])
        self.assertEqual(label["data"]["handoff"]["used_as_confirmed"], [])
        self.assertNotEqual(label["status"], "matches")

    def test_only_the_listed_fields_cross(self):
        h = self.link(self.quote["result_id"], "fineprint", {"seller_id": "corner-mill", "item_title": "burr coffee grinder",
                                                              "budget": "$80.00", "card_number": "4111"})
        self.assertEqual(sorted(h["fields"]), ["item_title", "seller_id"])
        self.assertEqual(sorted(h["not_carried"]), ["budget", "card_number"])


class LinkInputChecks(_QuoteInAPurchase):
    """Wrong-type and empty input to the joining layer is refused with a plain message, never a crash."""

    def test_link_values_must_be_plain_fields(self):
        from counter.core.dossier import HandoffError
        with self.assertRaises(HandoffError):
            self.c.propose_link(self.quote["result_id"], "fineprint", "item_title")
        with self.assertRaises(HandoffError):
            self.c.propose_link(self.quote["result_id"], "returnby", {"merchant_id": ["a"], "order_date": {"y": 2026}})
        with self.assertRaises(HandoffError):
            self.c.propose_link(self.quote["result_id"], "haggle", {})

    def test_a_link_cannot_name_another_workspaces_purchase(self):
        other = Client(home=self.home)
        theirs = other.kit.new_dossier(other.token, "Their purchase")
        with self.assertRaises(PermissionError):
            self.c.propose_link(self.quote["result_id"], "fineprint", {"item_title": "grinder"}, theirs)
        self.assertEqual(other.dossier(theirs)["handoffs"], [])
        other.kit.db.close()

    def test_purchase_record_needs_a_name(self):
        from counter.core.dossier import HandoffError
        for title in (5, "   ", ["x"]):
            with self.assertRaises(HandoffError, msg=repr(title)):
                self.c.kit.new_dossier(self.c.token, title)

    def test_wrong_types_over_http_are_input_errors(self):
        from counter import chat
        from counter.core.kit import InputError
        with self.assertRaises(InputError):
            self.c.kit.call(self.c.token, "POST", "/returns/resolve", "order", purpose="resolve_returns")
        with self.assertRaises(InputError):
            self.c.kit.correct(self.c.token, self.quote["result_id"], "budget")
        r = chat.handle(self.c.kit, self.c.token, {"type": "request", "call": "nospace"})
        self.assertEqual((r["type"], r["status"]), ("error", 400))
        r = chat.handle(self.c.kit, self.c.token, {"type": "route", "text": 5})
        self.assertEqual(r["type"], "route")


if __name__ == "__main__":
    unittest.main()
