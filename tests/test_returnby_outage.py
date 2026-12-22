"""P8.3 interruption and P5.7 re-evaluation after a policy version change."""
from __future__ import annotations

import shutil
import tempfile
import unittest

import counter.returnby.service as svc
from counter.core import controls, outbox, reminders
from counter.core.ids import pin_clock
from counter.core.kit import Toolkit
from counter.returnby import policies
from fixtures import orders as fx
from counter.shared.policies import PolicyIndex
from sample_returnby import add_rules


class Base(unittest.TestCase):
    clock = "2026-12-06T18:00:00Z"

    def setUp(self):
        pin_clock(self.clock)
        self.tmp = tempfile.mkdtemp()
        self.kit = Toolkit(self.tmp)
        self.kit.register(svc.PRODUCT)
        self.tok = add_rules(self.kit, self.kit.anonymous()["token"])
        self.ws = self.kit.session(self.tok)["workspace_id"]

    def tearDown(self):
        pin_clock(None)
        policies.set_down(self.kit, False)
        self.kit.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def live(self):
        return [r for r in reminders.live(self.kit.db, self.ws) if r["product"] == "returnby"]


class Interruption(Base):
    def test_switch_off_source_save_add_evidence_then_one_reminder(self):
        controls.switch_off(self.kit.db, "source:store_rules", "drill: policy data service down")
        r = self.kit.call(self.tok, "POST", "/returns/resolve", {"source": {"kind": "paste", "text": fx.LOOP_THIRD_PARTY}, "remind": True},
                          purpose="resolve_returns")
        self.assertEqual(r["status"], "incomplete")
        self.assertTrue(r["data"]["saved"])
        self.assertTrue(any(m["field"] == "policy" for m in r["missing"]))
        self.assertEqual(self.live(), [])                      # no guessed reminder during the outage
        k = r["data"]["order_key"]
        ev = self.kit.call(self.tok, "POST", "/returns/evidence", {"order_key": k, "kind": "seller_note", "text": fx.CASE_A_SELLER_NOTE},
                           purpose="add_return_evidence")
        self.assertEqual(ev["status"], "ok")
        self.assertEqual(svc.rematch(self.kit, self.ws)["rematched"], [])   # still down: nothing rematched
        controls.switch_on(self.kit.db, "source:store_rules")
        first = svc.rematch(self.kit, self.ws)
        self.assertEqual(len(first["rematched"]), 1)
        self.assertEqual(first["rematched"][0]["status"], "ok")
        svc.rematch(self.kit, self.ws)
        svc.rematch(self.kit, self.ws, only_incomplete=False)
        live = self.live()
        self.assertEqual(len(live), 1)
        self.assertEqual(live[0]["due_date"], "2026-12-19")
        self.assertTrue(self.kit.result(self.tok, r["result_id"])["stale"])

    def test_restored_event_rematches_once(self):
        policies.set_down(self.kit, True)
        r = self.kit.call(self.tok, "POST", "/returns/resolve", {"source": fx.source("third-party-note"), "remind": True}, purpose="resolve_returns")
        self.assertEqual(r["status"], "incomplete")
        policies.set_down(self.kit, False)
        with self.kit.db.tx() as c:
            outbox.emit(c, None, "source.restored", {"source": "store_rules"}, event_id="evt_restore_1")
            outbox.emit(c, None, "source.restored", {"source": "store_rules"}, event_id="evt_restore_1")
        self.kit.run_queue()
        self.kit.run_queue()
        self.assertEqual(len(self.live()), 1)

    def test_return_and_recall_stay_independent(self):
        policies.set_down(self.kit, True)
        r = self.kit.call(self.tok, "POST", "/returns/resolve", {"source": fx.source("third-party-note"), "remind": True}, purpose="resolve_returns")
        self.assertEqual((r["status"], r["data"]["saved"]), ("incomplete", True))
        policies.set_down(self.kit, False)
        self.assertEqual(len(svc.rematch(self.kit, self.ws)["rematched"]), 1)
        self.assertEqual(len(self.live()), 1)
        okey = r["data"]["order_key"]
        # a recall remedy to-do from Recall Check, for the same coffee machine
        with self.kit.db.tx() as c:
            reminders.upsert_todo(c, self.ws, "recallcheck", "recall:coffee-machine", "Coffee machine: follow the official remedy",
                                  "Model verified", "View notice", "/recallcheck/", "today")
        # finishing the normal return does not close the recall to-do
        lk = "brewlane-cm-4410-coffee-machine-with-2-year-service-plan"
        for stage, extra in (("requested", {}), ("shipped_back", {"tracking_number": "TRK123456789"}), ("received", {}),
                             ("refunded_full", {"refund_amount": "$29.00", "user_confirmed": True})):
            self.kit.call(self.tok, "POST", "/returns/refund", {"order_key": okey, "line_key": lk, "stage": stage, **extra}, purpose="track_refund")
        todos = self.kit.todos(self.tok)
        self.assertTrue(any(t["dedup_key"] == "recall:coffee-machine" for t in todos["today"]))
        # finishing the recall never closes a return reminder of another order
        r2 = self.kit.call(self.tok, "POST", "/returns/resolve", {"source": fx.source("can-i-return"), "remind": True}, purpose="resolve_returns")
        before = len(self.live())
        with self.kit.db.tx() as c:
            reminders.upsert_todo(c, self.ws, "recallcheck", "recall:coffee-machine", "Coffee machine: remedy done", "", "View notice",
                                  "/recallcheck/", "handled")
        self.assertEqual(len(self.live()), before)
        self.assertGreater(before, 0)
        self.assertTrue(r2["data"]["saved"])

    def test_lookup_exception_counts_as_outage(self):
        def broken(*a, **k):
            raise RuntimeError("timeout")
        real, PolicyIndex.lookup = PolicyIndex.lookup, broken
        self.addCleanup(setattr, PolicyIndex, "lookup", real)
        r = self.kit.call(self.tok, "POST", "/returns/resolve", {"source": fx.source("can-i-return"), "remind": True}, purpose="resolve_returns")
        self.assertEqual(r["status"], "incomplete")
        self.assertTrue(r["data"]["saved"])
        self.assertEqual(self.live(), [])


class RuleChange(Base):
    clock = "2026-12-02T18:00:00Z"

    def test_rules_added_later_reevaluate_with_reason(self):
        early = self.kit.call(self.tok, "POST", "/returns/resolve", {"source": fx.source("older-version"), "remind": True}, purpose="resolve_returns")
        late = self.kit.call(self.tok, "POST", "/returns/resolve", {"source": fx.source("can-i-return"), "remind": True}, purpose="resolve_returns")
        # the buyer enters the store's newer rules, in force from Nov 18: everything 20 days
        self.kit.call(self.tok, "POST", "/returns/stores", {"store": "Harbor & Pine Home Goods", "effective_from": "2026-11-18", "days": 20,
                                                            "start_event": "delivery", "first_day_counts": False, "day_type": "calendar",
                                                            "final_action": "request"}, purpose="save_store_rules")
        changed = [r for r in self.kit.results(self.tok, "returnby") if r["data"].get("policy_change")]
        new = [r for r in changed if r["data"]["order_key"] == late["data"]["order_key"]]
        self.assertEqual(len(new), 1)
        shoes = [c for c in new[0]["data"]["policy_change"]["items"] if c["line_key"] == "trail-running-shoes"][0]
        self.assertEqual(shoes["fields"]["last_date"], {"before": "2026-12-31", "after": "2026-12-21"})
        self.assertTrue(self.kit.result(self.tok, late["result_id"])["stale"])
        self.assertFalse(self.kit.result(self.tok, early["result_id"])["stale"])
        orders = self.kit.call(self.tok, "GET", "/returns/orders", {}, purpose="list_return_orders")
        rev = [o for o in orders["orders"] if o["order_key"].endswith("HP-19877")][0]["reviews"]
        self.assertIn("before your rules from 2026-11-18", rev[-1]["reason"])
        due = {r["title"]: r["due_date"] for r in self.live()}
        self.assertEqual(due["Trail running shoes: request by 2026-12-21"], "2026-12-21")
        self.assertEqual(len([t for t in due if t.startswith("Trail running shoes")]), 1)

    def test_an_item_that_loses_its_date_loses_its_reminder(self):
        row = self.kit.call(self.tok, "POST", "/returns/stores", {"store": "Corner Shop", "days": 30, "start_event": "delivery"},
                            purpose="save_store_rules")["saved"]
        self.kit.call(self.tok, "POST", "/returns/resolve", {"remind": True, "order": {
            "store": "Corner Shop", "order_date": "2026-12-01", "items": [{"title": "Desk lamp", "delivered_on": "2026-12-02"}]}}, purpose="resolve_returns")
        self.assertEqual(len(self.live()), 1)
        self.kit.call(self.tok, "POST", "/returns/stores", {"rule_id": row["rule_id"], "store": "Corner Shop", "not_returnable": ["desk lamp"],
                                                            "days": 30}, purpose="save_store_rules")
        self.assertEqual(self.live(), [])

    def test_correction_after_turning_reminders_on_still_applies(self):
        r = self.kit.call(self.tok, "POST", "/returns/resolve", {"source": fx.source("can-i-return")}, purpose="resolve_returns")
        on = self.kit.call(self.tok, "POST", "/returns/reminders", {"order_key": r["data"]["order_key"], "on": True}, purpose="set_return_reminders")
        out = self.kit.correct(self.tok, on["result_id"], {"overrides.delivered_on": "2026-12-03"})["result"]
        self.assertEqual({i["title"]: i["last_date"] for i in out["data"]["items"]}["Trail running shoes"], "2027-01-02")
        self.assertEqual(len(self.live()), 2)


if __name__ == "__main__":
    unittest.main()
