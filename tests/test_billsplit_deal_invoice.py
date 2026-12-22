"""Bill Split on a deal's invoice: the shares add up to the invoice total the deal carries, whatever tip this
workspace usually adds to a restaurant bill."""
from __future__ import annotations

import unittest

from test_agent_buyer_tools import TOTAL, Base


class ADealsInvoice(Base):
    def setUp(self):
        super().setUp()
        self.to_invoice()
        self.kit.call(self.buyer, "POST", "/billsplit/remember", {"usual_tip": "20%"}, purpose="remember_split_habits")

    def split(self, **more):
        return self.kit.call(self.buyer, "POST", "/billsplit/split", {"deal_id": self.deal, "people": ["Ana", "Ben"], "rest": True, **more},
                             purpose="split_bill")

    def test_the_usual_tip_is_never_added_to_a_deals_invoice(self):
        d = self.data(self.agent.split_invoice(self.deal, people=["Ana", "Ben"]))
        self.assertEqual((sum(s["share_minor"] for s in d["shares"]), d["total"]["minor"], d["tip_added"]["minor"]), (TOTAL, TOTAL, 0))
        self.assertEqual((d["tip_note"], d["used"]["usual_tip"]), ("", None))

    def test_the_usual_tip_still_goes_on_a_typed_bill(self):
        bill = {"currency": "USD", "lines": [{"item": "Pizza", "price": "20.00"}], "total": "20.00"}
        r = self.kit.call(self.buyer, "POST", "/billsplit/split", {"bill": bill, "people": ["Ana", "Ben"], "rest": True}, purpose="split_bill")
        self.assertEqual((r["data"]["tip_note"], r["data"]["total"]["minor"]), ("your usual tip 20%", 2400))

    def test_a_tip_asked_for_on_a_deals_invoice_is_not_split_past_the_invoice_total(self):
        r = self.split(add_tip={"percent": "10"})
        self.assertEqual((r["status"], r["data"]["reason"]), ("does_not_add_up", "deal_total"))
        self.assertNotIn("shares", r["data"])
        self.assertIn("the deal's invoice is $59.54", r["data"]["summary"])
        self.assertEqual(self.split()["status"], "split")


if __name__ == "__main__":
    unittest.main()
