"""Return By through the gateway: envelope, reminders, split packages, corrections, refunds, sharing."""
from __future__ import annotations

import os
import shutil
import tempfile
import unittest

import counter.returnby.service as svc
from counter.core import reminders
from counter.core.envelope import check_envelope
from counter.core.ids import pin_clock
from counter.core.kit import InputError, Toolkit
from sample_returnby import add_rules
from fixtures import orders as fx


class Base(unittest.TestCase):
    clock = "2026-12-02T18:00:00Z"

    def setUp(self):
        pin_clock(self.clock)
        self.tmp = tempfile.mkdtemp()
        self.kit = Toolkit(self.tmp)
        self.kit.register(svc.PRODUCT)
        self.anon = add_rules(self.kit, self.kit.anonymous()["token"])

    def tearDown(self):
        pin_clock(None)
        self.kit.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def call(self, path, payload, purpose, token=None):
        return self.kit.call(token or self.anon, "POST", path, payload, purpose=purpose)

    def resolve(self, payload, token=None):
        return self.call("/returns/resolve", payload, "resolve_returns", token)

    def workspace(self):
        """The token of a new workspace with the fixture stores' rules."""
        return add_rules(self.kit, self.kit.anonymous()["token"])

    def live(self, token):
        ws = self.kit.session(token)["workspace_id"]
        return [r for r in reminders.live(self.kit.db, ws) if r["product"] == "returnby"]


class Envelope(Base):
    def test_result_envelope_and_quotes(self):
        r = self.resolve({"source": fx.source("can-i-return")})
        self.assertEqual(check_envelope(r), [])
        self.assertEqual(r["rule_version"], svc.RULE_VERSION)
        for e in r["evidence"]:
            self.assertTrue(e["quote"])
            self.assertEqual(len(e["text_range"]), 2)
        items = {i["title"]: i for i in r["data"]["items"]}
        self.assertEqual(items["Studio wireless headphones"]["last_date"], "2026-12-16")
        self.assertEqual(items["Trail running shoes"]["last_date"], "2026-12-31")
        self.assertEqual(items["Wool coat"]["status"], "non_returnable")
        self.assertEqual(items["Studio wireless headphones"]["policy_url"], "https://harbor-and-pine.example/help/returns")
        self.assertFalse(r["data"]["submitted_for_user"])

    def test_purpose_is_checked(self):
        with self.assertRaises(InputError):
            self.kit.call(self.anon, "POST", "/returns/resolve", {"source": fx.source("can-i-return")}, purpose="wrong")

    def test_structured_interface(self):
        r = self.resolve({"order": {"merchant_id": "harbor-and-pine", "order_date": "2026-11-20",
                                    "items": [{"title": "Studio wireless headphones", "category": "electronics"},
                                              {"title": "Trail running shoes", "category": "shoes"}],
                                    "events": {"delivered_on": "2026-12-02T07:40:00Z"}}, "policy_version": "2026-11-15"})
        self.assertEqual([i["last_date"] for i in r["data"]["items"]], ["2026-12-16", "2026-12-31"])
        self.assertEqual(check_envelope(r), [])

    def test_pinned_version_mismatch_uses_version_in_force(self):
        r = self.resolve({"source": fx.source("can-i-return"), "policy_version": "2026-01-10"})
        self.assertEqual(r["data"]["items"][0]["policy_version"], "2026-11-15")
        self.assertTrue(any(m["field"].endswith("policy_version") for m in r["missing"]))

    def test_older_version_applies_to_earlier_purchase(self):
        r = self.resolve({"source": fx.source("older-version")})
        i = r["data"]["items"][0]
        self.assertEqual(i["policy_version"], "2026-01-10")
        self.assertEqual(i["certainty"], "conservative")
        self.assertEqual(i["certainty_label"], "Conservative reminder, not a confirmed deadline")

    def test_import_endpoint_recognition(self):
        r = self.call("/returns/import", {"source": fx.source("receipt")}, "import_order")
        self.assertEqual(r["data"]["items"][0]["title"], "Over-ear headphones")
        self.assertEqual(check_envelope(r), [])


class Reminders(Base):
    def test_no_reminder_until_it_is_asked_for(self):
        tok = self.workspace()
        r = self.resolve({"source": fx.source("can-i-return")}, tok)
        self.assertEqual((r["data"]["reminders"], self.live(tok)), ([], []))

    def test_reminders_default_three_days_and_no_duplicates(self):
        tok = self.workspace()
        r = self.resolve({"source": fx.source("can-i-return"), "remind": True}, tok)
        self.assertTrue(r["data"]["saved"])
        live = self.live(tok)
        self.assertEqual(len(live), 2)    # the coat is non-returnable
        by = {x["title"]: x for x in live}
        self.assertEqual(by["Studio wireless headphones: ship by 2026-12-16"]["remind_on"], "2026-12-13")
        self.resolve({"source": fx.source("can-i-return"), "remind": True}, tok)
        self.assertEqual(len(self.live(tok)), 2)
        # change days ahead
        out = self.call("/returns/reminders", {"order_key": r["data"]["order_key"], "on": True, "days_before": 5}, "set_return_reminders", tok)
        live = {x["title"]: x for x in self.live(tok)}
        self.assertEqual(len(live), 2)
        self.assertEqual(live["Studio wireless headphones: ship by 2026-12-16"]["remind_on"], "2026-12-11")
        self.assertEqual(out["data"]["settings"]["days_before"], 5)
        # turn off
        self.call("/returns/reminders", {"order_key": r["data"]["order_key"], "on": False}, "set_return_reminders", tok)
        self.assertEqual(self.live(tok), [])

    def test_conservative_reminder_labeled(self):
        tok = self.workspace()
        self.resolve({"source": fx.source("older-version"), "remind": True}, tok)
        live = self.live(tok)
        self.assertEqual(live[0]["certainty"], "conservative")
        self.assertIn("Conservative reminder, not a confirmed deadline", live[0]["note"])

    def test_split_packages_linked_without_duplicate_reminders(self):
        tok = self.workspace()
        a = self.resolve({"source": fx.source("split-1"), "remind": True}, tok)
        self.assertEqual(len(a["data"]["items"]), 2)
        b = self.resolve({"source": fx.source("split-2")}, tok)
        items = {i["title"]: i for i in b["data"]["items"]}
        self.assertEqual(len(items), 2)
        self.assertEqual(items["Bluetooth speaker"]["delivered_on"], "2026-12-09")
        self.assertEqual(items["Bluetooth speaker"]["last_date"], "2026-12-24")
        self.assertTrue(b["data"]["linked_packages"])
        live = self.live(tok)
        self.assertEqual(len(live), 2)
        self.assertEqual(len({x["dedup_key"] for x in live}), 2)
        self.resolve({"source": fx.source("split-2")}, tok)
        self.assertEqual(len(self.live(tok)), 2)

    def test_next_use_metric_on_second_order(self):
        tok = self.workspace()
        self.resolve({"source": fx.source("can-i-return")}, tok)
        self.resolve({"source": fx.source("can-i-return")}, tok)        # same order again: not a second order
        n = self.kit.db.one("SELECT COUNT(*) n FROM metrics WHERE name='next_use'")["n"]
        self.assertEqual(n, 0)
        self.resolve({"source": fx.source("forwarded")}, tok)
        row = self.kit.db.one("SELECT value_json FROM metrics WHERE name='next_use'")
        self.assertIn('"prompted": false', row["value_json"])


class Corrections(Base):
    def test_corrected_delivery_date_revokes_and_shows_difference(self):
        tok = self.workspace()
        r = self.resolve({"source": fx.source("can-i-return"), "remind": True}, tok)
        old_ids = {x["reminder_id"] for x in self.live(tok)}
        out = self.kit.correct(tok, r["result_id"], {"overrides.delivered_on": "2026-12-03"})
        new = {i["title"]: i for i in out["result"]["data"]["items"]}
        self.assertEqual(new["Studio wireless headphones"]["last_date"], "2026-12-18")
        self.assertEqual(new["Trail running shoes"]["last_date"], "2027-01-02")
        fields = {c["field"] for c in out["changes"]}
        self.assertIn("items.0.last_date", fields)
        live = self.live(tok)
        self.assertEqual(len(live), 2)
        self.assertFalse(old_ids & {x["reminder_id"] for x in live})
        wc = out["result"]["data"]["what_changed"]
        self.assertEqual(len(wc["revoked_reminders"]), 2)
        self.assertTrue(self.kit.result(tok, r["result_id"])["stale"])
        self.assertTrue(any(e["kind"] == "user_input" for e in out["result"]["evidence"]))

    def test_correct_per_item(self):
        r = self.resolve({"source": fx.source("split-1")})
        out = self.kit.correct(self.anon, r["result_id"], {"overrides.items.bluetooth-speaker.delivered_on": "2026-12-08"})
        spk = [i for i in out["result"]["data"]["items"] if i["title"] == "Bluetooth speaker"][0]
        self.assertEqual(spk["last_date"], "2026-12-23")


class Refunds(Base):
    def test_refund_tracking_and_metric_only_when_confirmed(self):
        tok = self.workspace()
        r = self.resolve({"source": fx.source("can-i-return"), "remind": True}, tok)
        k = r["data"]["order_key"]
        self.call("/returns/refund", {"order_key": k, "line_key": "studio-wireless-headphones", "stage": "requested", "return_code": "RMA-55"},
                  "track_refund", tok)
        self.assertEqual(len(self.live(tok)), 2)       # headphones must be shipped, a request does not close it
        out = self.call("/returns/refund", {"order_key": k, "line_key": "studio-wireless-headphones", "stage": "shipped_back",
                                            "tracking_number": "1Z999AA10123456784", "carrier": "Ground"}, "track_refund", tok)
        self.assertEqual(out["data"]["refund"]["proof"]["tracking_number"], "1Z999AA10123456784")
        self.assertEqual(len(self.live(tok)), 1)
        todos = self.kit.todos(tok)
        self.assertTrue(any("waiting for refund" in t["title"] and t["action_label"] == "View proof" for t in todos["handled"]))
        self.call("/returns/refund", {"order_key": k, "line_key": "studio-wireless-headphones", "stage": "received"}, "track_refund", tok)
        rep = self.call("/returns/refund", {"order_key": k, "line_key": "studio-wireless-headphones", "stage": "refunded_partial",
                                            "refund_amount": "$80.00"}, "track_refund", tok)
        self.assertEqual(self.kit.db.one("SELECT COUNT(*) n FROM metrics WHERE name='refund'")["n"], 0)
        self.assertTrue(rep["data"]["follow_up"])
        part = self.call("/returns/refund", {"order_key": k, "line_key": "studio-wireless-headphones", "stage": "refunded_partial",
                                             "refund_amount": "$80.00", "fees": [{"label": "return label", "amount": "$5.00"}],
                                             "user_confirmed": True}, "track_refund", tok)
        self.assertEqual(part["data"]["refund"]["unexplained_difference"]["display"], "$4.00")
        self.assertEqual(self.kit.db.one("SELECT COUNT(*) n FROM metrics WHERE name='refund'")["n"], 1)
        self.assertTrue(any("follow-up" in t["title"] for t in self.kit.todos(tok)["today"]))

    def test_failed_notification_stays_in_app(self):
        tok = self.workspace()
        self.resolve({"source": fx.source("can-i-return"), "remind": True}, tok)
        os.environ["COUNTER_NOTIFY_FAIL"] = "1"
        try:
            out = reminders.deliver_due(self.kit.db, "2026-12-31")
        finally:
            os.environ.pop("COUNTER_NOTIFY_FAIL", None)
        self.assertEqual(out["kept_in_app"], 2)
        states = {x["state"] for x in self.live(tok)}
        self.assertEqual(states, {"in_app"})
        self.assertTrue(any("could not be sent" in t["detail"] for t in self.kit.todos(tok)["today"]))


class Sharing(Base):
    def test_redacted_share_of_your_own_result_only(self):
        r = self.resolve({"source": fx.source("can-i-return")})
        self.assertEqual(len(r["data"]["answers"]), 3)
        sh = self.kit.call(self.anon, "POST", "/returns/share", {"result_id": r["result_id"]}, purpose="share_return_list")
        self.assertNotIn("HP-20461", sh["text"])
        self.assertNotIn("94607", sh["text"])
        self.assertNotIn("$", sh["text"])
        self.assertIn("2026-12-16", sh["text"])
        other = self.kit.anonymous()["token"]
        with self.assertRaises(PermissionError):
            self.kit.call(other, "POST", "/returns/share", {"result_id": r["result_id"]}, purpose="share_return_list")


class BatchImport(Base):
    def test_batch_import_saves_each_order_once(self):
        tok = self.workspace()
        srcs = [fx.source("can-i-return"), fx.source("holiday"), {"kind": "paste", "text": "  "}]
        r = self.kit.call(tok, "POST", "/returns/batch", {"sources": srcs, "remind": True}, purpose="import_orders_batch")
        self.assertEqual((r["imported"], r["failed"]), (2, 1))
        again = self.kit.call(tok, "POST", "/returns/batch", {"sources": srcs[:1], "remind": True}, purpose="import_orders_batch")
        self.assertEqual(again["imported"], 1)
        keys = [x["title"] for x in self.live(tok)]
        self.assertEqual(len(keys), len(set(keys)))          # a repeated import adds no duplicate reminder


class DisplayGuard(Base):
    def test_unknown_rule_shown_as_deadline_pauses_the_capability(self):
        from counter.core import controls
        from counter.core.controls import Paused
        from counter.returnby import engine
        real = engine.decide_item

        def broken(item, order, policy, terms, today, settings=None):
            d = real(item, order, policy, terms, today, settings)
            d.update(status="open", certainty="confirmed", final_action="request", last_date="2027-01-31", readings=[], refs=[])
            return d
        engine.decide_item = broken
        try:
            r = self.resolve({"source": fx.source("third-party")})
        finally:
            engine.decide_item = real
        item = r["data"]["items"][0]
        self.assertNotEqual(item["certainty"], "confirmed")
        self.assertEqual(controls.state(self.kit.db, "capability:returnby")["state"], "paused")
        with self.assertRaises(Paused):
            self.resolve({"source": fx.source("can-i-return")})
        controls.resume(self.kit.db, "capability:returnby", {"impact_review": "test", "fix": "test", "independent_retest": "test",
                                                             "user_correction": "not_needed: test"})
        self.assertEqual(self.resolve({"source": fx.source("can-i-return")})["status"], "ok")


class HolidayAndMembership(Base):
    clock = "2026-12-22T18:00:00Z"

    def test_extensions_that_may_stack_stay_conservative(self):
        r = self.resolve({"source": fx.source("holiday")})
        sweater = next(i for i in r["data"]["items"] if "sweater" in i["title"].lower())
        self.assertEqual(sweater["certainty"], "conservative")
        self.assertEqual(sweater["last_date"], "2027-01-31")
        self.assertGreater(len({x["date"] for x in sweater["readings"]}), 1)
        self.assertTrue(any("stack" in x["label"] for x in sweater["readings"]))
        self.assertEqual(sweater["certainty_label"], "Conservative reminder, not a confirmed deadline")


if __name__ == "__main__":
    unittest.main()
