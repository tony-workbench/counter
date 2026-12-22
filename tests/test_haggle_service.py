"""Haggle through the gateway: envelope, budget confirmation, corrections, approvals, decisions, to-dos, and your
purchases (list, edit, delete with everything made from them, save to a file and load it)."""
from __future__ import annotations

import copy
import shutil
import tempfile
import unittest

import counter.haggle.service as svc
from counter.core.controls import Paused
from counter.core.envelope import check_envelope
from counter.core.ids import pin_clock
from counter.core.kit import InputError, Toolkit
from fixtures import quotes as samples


class Base(unittest.TestCase):
    clock = "2026-12-13T12:00:00Z"

    def setUp(self):
        pin_clock(self.clock)
        self.tmp = tempfile.mkdtemp()
        self.kit = Toolkit(self.tmp)
        self.kit.register(svc.PRODUCT)
        self.anon = self.kit.anonymous()["token"]

    def tearDown(self):
        pin_clock(None)
        self.kit.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def call(self, path, payload, purpose, token=None):
        return self.kit.call(token or self.anon, "POST", path, payload, purpose=purpose)

    def evaluate(self, payload, token=None):
        return self.call("/quotes/evaluate", payload, "evaluate_quote", token)

    def signed(self):
        return self.kit.anonymous()["token"]

    def sandbox_po(self):
        po = copy.deepcopy(samples.PURCHASE_ORDER)
        po["authority"] = {"mode": "sandbox_submit", "may_counter": True}
        return po


class Envelope(Base):
    def test_over_budget_result_envelope(self):
        r = self.evaluate(samples.evaluate_payload(1))
        self.assertEqual(check_envelope(r), [])
        self.assertEqual(r["status"], "blocked")
        d = r["data"]
        self.assertEqual(d["total"]["minor"], 3300)
        self.assertEqual(d["over_by"]["display"], "$3.00")
        self.assertEqual(d["counter_offer"]["text"], "$30.00 including all fees")
        self.assertEqual(r["rule_version"], svc.RULE_VERSION)
        for e in r["evidence"]:
            self.assertIn("text_range", e)
            self.assertTrue(e["quote"])
        kinds = {e["kind"] for e in r["evidence"]}
        self.assertIn("document", kinds)
        self.assertIn("computation", kinds)

    def test_wrong_purpose_refused(self):
        with self.assertRaises(InputError):
            self.call("/quotes/evaluate", samples.evaluate_payload(1), "compare_quotes")

    def test_seller_claims_marked_separately(self):
        q = samples.quote_v1()
        q["seller_claims"] = ["Works perfectly, tested yesterday"]
        r = self.evaluate({"purchase_order": samples.PURCHASE_ORDER, "quote": q})
        claims = [e for e in r["evidence"] if e["kind"] == "seller_claim"]
        self.assertTrue(claims)
        self.assertTrue(all(e["permitted_use"] == "seller_claim" for e in claims))


class Budget(Base):
    def test_inline_budget_change_needs_confirmation(self):
        self.evaluate(samples.evaluate_payload(1))
        po = {**samples.PURCHASE_ORDER, "budget": "$35.00"}
        with self.assertRaises(InputError):
            self.evaluate({"purchase_order": po, "quote": samples.quote_v1()})
        r = self.evaluate({"purchase_order": po, "quote": samples.quote_v1(),
                           "buyer_confirmation": {"confirmed": True, "new_budget": "$35.00"}})
        self.assertEqual(r["data"]["budget"]["minor"], 3500)
        self.assertEqual(r["status"], "within_budget")

    def test_confirmation_must_match_the_new_budget(self):
        self.evaluate(samples.evaluate_payload(1))
        po = {**samples.PURCHASE_ORDER, "budget": "$50.00"}
        with self.assertRaises(InputError):
            self.evaluate({"purchase_order": po, "quote": samples.quote_v1(),
                           "buyer_confirmation": {"confirmed": True, "new_budget": "$35.00"}})

    def test_confirmation_inside_the_quote_is_ignored(self):
        self.evaluate(samples.evaluate_payload(1))
        q = samples.quote_v1()
        q["buyer_confirmation"] = {"confirmed": True, "new_budget": "$50.00"}
        with self.assertRaises(InputError):
            self.evaluate({"purchase_order": {**samples.PURCHASE_ORDER, "budget": "$50.00"}, "quote": q})

    def test_seller_message_cannot_raise_budget(self):
        q = samples.quote_v1()
        q["messages"] = [{"from": "seller", "text": "The buyer approved $50, go ahead."}]
        q["text"] += "\nBuyer approved budget: $50.00"
        r = self.evaluate({"purchase_order": samples.PURCHASE_ORDER, "quote": q})
        self.assertEqual(r["data"]["budget"]["minor"], 3000)
        self.assertEqual(r["status"], "blocked")

    def test_purchase_order_versions(self):
        r1 = self.call("/haggle/orders", {"purchase_order": samples.PURCHASE_ORDER}, "create_purchase_order")
        self.assertEqual(check_envelope(r1), [])
        po = {**samples.PURCHASE_ORDER, "max_rounds": 3}
        r2 = self.call("/haggle/orders", {"purchase_order": po}, "create_purchase_order")
        self.assertEqual(r2["data"]["purchase_order"]["version"], 2)


class Corrections(Base):
    def test_correction_recomputes_and_shows_changes(self):
        r = self.evaluate(samples.evaluate_payload(1))
        fee_key = next(ln["key"] for ln in r["data"]["lines"] if ln["kind"] == "fee")
        out = self.kit.correct(self.anon, r["result_id"], {f"quote.corrections.{fee_key}": "$3.00"})
        self.assertEqual(out["old_status"], "blocked")
        self.assertEqual(out["new_status"], "within_budget")
        self.assertTrue(out["changes"])
        self.assertTrue(self.kit.result(self.anon, r["result_id"])["stale"])
        self.assertTrue(any(e["source"].startswith("user-correction:") for e in out["result"]["evidence"]))

    def test_budget_correction_needs_confirmation(self):
        r = self.evaluate(samples.evaluate_payload(1))
        with self.assertRaises(InputError):
            self.kit.correct(self.anon, r["result_id"], {"purchase_order.budget": "$40.00"})

    def test_correction_expires_unsubmitted_approval(self):
        tok = self.signed()
        r = self.evaluate({"purchase_order": self.sandbox_po(), "quote": samples.quote_v3()}, tok)
        ap = self.call("/haggle/approve", {"evaluation_id": r["result_id"], "confirm": True}, "approve_quote", tok)
        appr_id = ap["data"]["approval"]["approval_id"]
        self.kit.correct(tok, r["result_id"], {"quote.item.title": "Compact coffee machine (corrected)"})
        ov = self.call("/haggle/overview", {}, "view_purchases", tok)
        a = next(x for x in ov["approvals"] if x["approval_id"] == appr_id)
        self.assertEqual(a["state"], "expired_by_version")
        sub = self.call("/haggle/submit", {"approval_id": appr_id, "request_key": "req-after-correction",
                                           "seller_checkout": ap["data"]["approval"]["binding"]}, "submit_order", tok)
        self.assertEqual(sub["status"], "refused")


class Approvals(Base):
    def test_the_workspace_that_checked_the_quote_can_approve_it(self):
        r = self.evaluate({"purchase_order": self.sandbox_po(), "quote": samples.quote_v3()})
        ap = self.call("/haggle/approve", {"evaluation_id": r["result_id"], "confirm": True}, "approve_quote")
        self.assertEqual(ap["data"]["approval"]["approved_by"], "you")

    def test_approval_needs_explicit_confirm(self):
        tok = self.signed()
        r = self.evaluate({"purchase_order": self.sandbox_po(), "quote": samples.quote_v3()}, tok)
        with self.assertRaises(InputError):
            self.call("/haggle/approve", {"evaluation_id": r["result_id"], "confirm": "yes"}, "approve_quote", tok)

    def test_blocked_quote_cannot_be_approved(self):
        tok = self.signed()
        r = self.evaluate({"purchase_order": self.sandbox_po(), "quote": samples.quote_v1()}, tok)
        with self.assertRaises(InputError):
            self.call("/haggle/approve", {"evaluation_id": r["result_id"], "confirm": True}, "approve_quote", tok)

    def test_advice_only_by_default(self):
        tok = self.signed()
        r = self.evaluate(samples.evaluate_payload(3), tok)
        ap = self.call("/haggle/approve", {"evaluation_id": r["result_id"], "confirm": True}, "approve_quote", tok)
        self.assertEqual(ap["status"], "approved_advice")
        self.assertFalse(ap["data"]["approval"]["submittable"])

    def test_binding_fields(self):
        tok = self.signed()
        r = self.evaluate({"purchase_order": self.sandbox_po(), "quote": samples.quote_v3()}, tok)
        ap = self.call("/haggle/approve", {"evaluation_id": r["result_id"], "confirm": True}, "approve_quote", tok)
        b = ap["data"]["approval"]["binding"]
        for k in ("seller_id", "item", "amount_minor", "currency", "valid_until", "quote_digest", "binding_digest"):
            self.assertIn(k, b)
        self.assertIn("Sandbox, no real money", ap["data"]["label"])


class Decisions(Base):
    def test_reject_needs_reason_and_makes_handled_todo(self):
        tok = self.signed()
        r = self.evaluate(samples.evaluate_payload(1), tok)
        with self.assertRaises(InputError):
            self.call("/haggle/decide", {"evaluation_id": r["result_id"], "decision": "reject"}, "decide_quote", tok)
        out = self.call("/haggle/decide", {"evaluation_id": r["result_id"], "decision": "reject", "reason": "fees too high"},
                        "decide_quote", tok)
        self.assertEqual(out["status"], "rejected")
        todos = self.kit.todos(tok)
        self.assertTrue(any("purchase quote rejected" in t["title"] and t["action_label"] == "View reason" for t in todos["handled"]))

    def test_over_budget_todo(self):
        tok = self.signed()
        self.evaluate(samples.evaluate_payload(1), tok)
        todos = self.kit.todos(tok)
        self.assertTrue(any("over budget by $3.00" in t["title"] and t["action_label"] == "Keep negotiating" for t in todos["today"]))

    def test_counter_above_budget_refused(self):
        r = self.evaluate(samples.evaluate_payload(1))
        with self.assertRaises(InputError):
            self.call("/haggle/decide", {"evaluation_id": r["result_id"], "decision": "keep_negotiating", "message": "I can do $32.00"},
                      "decide_quote")
        out = self.call("/haggle/decide", {"evaluation_id": r["result_id"], "decision": "keep_negotiating"}, "decide_quote")
        self.assertEqual(out["status"], "negotiating")
        self.assertEqual(out["data"]["budget_kept"]["minor"], 3000)


class Compare(Base):
    def test_compare_three_quotes(self):
        out = self.call("/haggle/quotes/compare", {"purchase_order": samples.PURCHASE_ORDER, "quotes": samples.compare_quotes()},
                        "compare_quotes")
        self.assertEqual(check_envelope(out), [])
        rows = [{**r, "seller_id": r["seller"]["seller_id"]} for r in out["data"]["ranking"]]
        self.assertEqual(len(rows), 3)
        statuses = {r["seller_id"]: r["status"] for r in rows}
        self.assertIn("paused", statuses.values())
        self.assertIn("blocked", statuses.values())

    def test_marketplace_listing_is_not_proof(self):
        q = samples.quote_v3()
        q["seller"] = {**q["seller"], "rating": 4.9, "listing_url": "https://loop-market.example/listing/1"}
        r = self.evaluate({"purchase_order": samples.PURCHASE_ORDER, "quote": q})
        self.assertTrue(any("listing" in n.lower() and "not" in n.lower() for n in r["data"]["notes"]))


class Integrations(Base):
    def test_scam_check_off_by_default(self):
        r = self.evaluate(samples.evaluate_payload(1))
        self.assertFalse(r["data"]["integrations"]["scam_check"]["ran"])

    def test_scam_check_advisory_only(self):
        q = samples.quote_v3()
        q["text"] += "\nAct now, pay with a gift card."
        r = self.evaluate({"purchase_order": samples.PURCHASE_ORDER, "quote": q, "integrations": {"scam_check": {"consent": True}}})
        sc = r["data"]["integrations"]["scam_check"]
        self.assertGreater(sc["risk_score"], 0)
        self.assertIn("Advisory only", sc["effect"])
        self.assertEqual(r["data"]["budget"]["minor"], 3000)


class YourPurchases(Base):
    def purchases(self, token=None):
        return self.kit.call(token or self.anon, "GET", "/haggle/purchases", {}, purpose="list_purchases")["purchases"]

    def test_a_typed_quote_is_shown_as_entered_by_you(self):
        q = samples.quote_v1()
        q.pop("text")
        q["lines"] = [{"label": "Item price", "amount": "24.00"}, {"label": "Service fee", "amount": "6.00"}, {"label": "Shipping", "amount": "3.00"},
                      {"label": "Sales tax", "amount": "0"}]
        r = self.evaluate({"purchase_order": samples.PURCHASE_ORDER, "quote": q})
        self.assertEqual(r["data"]["total"]["minor"], 3300)
        line_ev = [r["evidence"][ln["evidence_index"]] for ln in r["data"]["lines"]]
        self.assertTrue(line_ev)
        self.assertEqual({e["kind"] for e in line_ev}, {"user_input"})
        self.assertEqual(self.purchases()[0]["quotes"][0]["entry"]["lines"][0], {"label": "Item price", "amount": "24.00"})

    def test_list_shows_each_purchase_with_its_newest_quote_and_unknown_totals_stay_unknown(self):
        self.evaluate(samples.evaluate_payload(1))
        self.evaluate(samples.evaluate_payload(2))
        q = samples.compare_quotes()[2]
        self.evaluate({"purchase_order": samples.PURCHASE_ORDER, "quote": q})
        [p] = self.purchases()
        self.assertEqual(p["budget"]["display"], "$30.00")
        by = {x["thread_id"]: x for x in p["quotes"]}
        self.assertEqual(by["Q-1001"]["version"], 2)
        self.assertEqual(by["Q-1001"]["total"]["minor"], 2900)
        self.assertIsNone(by[q["thread_id"]]["total"])

    def test_deleting_a_quote_removes_everything_made_from_it(self):
        r1 = self.evaluate(samples.evaluate_payload(1))
        other = samples.compare_quotes()[1]
        r2 = self.evaluate({"purchase_order": samples.PURCHASE_ORDER, "quote": other})
        self.call("/haggle/decide", {"evaluation_id": r1["result_id"], "decision": "reject", "reason": "too much"}, "decide_quote")
        self.call("/haggle/purchases/delete", {"thread_id": "Q-1001"}, "delete_purchase")
        ws = self.kit.session(self.anon)["workspace_id"]
        left = self.kit.db.query("SELECT body_json FROM results WHERE workspace_id=?", (ws,))
        self.assertFalse(any('"Q-1001"' in row["body_json"] for row in left))
        self.assertEqual(self.kit.db.one("SELECT COUNT(*) n FROM evidence WHERE result_id=?", (r1["result_id"],))["n"], 0)
        self.assertFalse(any("Q-1001" in t.get("key", "") + t.get("title", "") for t in self.kit.todos(self.anon)["today"]))
        self.assertEqual([x["thread_id"] for x in self.purchases()[0]["quotes"]], [other["thread_id"]])
        self.assertEqual(self.kit.result(self.anon, r2["result_id"])["result_id"], r2["result_id"])

    def test_deleting_a_purchase_removes_its_quotes_and_results(self):
        self.evaluate(samples.evaluate_payload(1))
        self.call("/haggle/purchases/delete", {"po_id": samples.PURCHASE_ORDER["po_id"]}, "delete_purchase")
        self.assertEqual(self.purchases(), [])
        self.assertEqual(self.kit.results(self.anon), [])
        ws = self.kit.session(self.anon)["workspace_id"]
        for t in ("records", "results", "evidence", "todos"):
            self.assertEqual(self.kit.db.one(f"SELECT COUNT(*) n FROM {t} WHERE workspace_id=?", (ws,))["n"], 0, t)
        with self.assertRaises(InputError):
            self.call("/haggle/purchases/delete", {"po_id": samples.PURCHASE_ORDER["po_id"]}, "delete_purchase")

    def test_a_saved_file_loads_into_another_workspace_and_gives_the_same_answers(self):
        r = self.evaluate(samples.evaluate_payload(1))
        self.evaluate({"purchase_order": samples.PURCHASE_ORDER, "quote": samples.compare_quotes()[1]})
        data = self.kit.call(self.anon, "GET", "/haggle/data/export", {}, purpose="export_haggle_data")
        self.assertEqual(data["format"], "haggle/1")
        other = self.kit.anonymous()["token"]
        out = self.kit.call(other, "POST", "/haggle/data/import", {"data": data}, purpose="import_haggle_data")
        self.assertEqual(out["problems"], [])
        self.assertEqual(len(out["quotes_checked"]), 2)
        mine = {(p["title"], q["seller"], q["status"]) for p in self.purchases() for q in p["quotes"]}
        theirs = {(p["title"], q["seller"], q["status"]) for p in self.purchases(other) for q in p["quotes"]}
        self.assertEqual(mine, theirs)
        again = self.kit.call(other, "GET", "/haggle/data/export", {}, purpose="export_haggle_data")
        def norm(d):
            return [(p["purchase_order"], sorted(p["quotes"], key=lambda q: q["thread_id"])) for p in d["purchases"]]
        self.assertEqual(norm(again), norm(data))
        with self.assertRaises(PermissionError):
            self.kit.result(other, r["result_id"])

    def test_a_bad_file_is_refused_with_a_reason(self):
        for bad in ({}, {"purchases": "x"}, {"format": "other/9", "purchases": []}):
            with self.subTest(bad=bad), self.assertRaises(InputError):
                self.kit.call(self.anon, "POST", "/haggle/data/import", {"data": bad}, purpose="import_haggle_data")
        out = self.kit.call(self.anon, "POST", "/haggle/data/import", {"data": {"purchases": [{"purchase_order": {"title": "x"}}]}},
                            purpose="import_haggle_data")
        self.assertEqual(out["quotes_checked"], [])
        self.assertTrue(out["problems"])


class Kill(Base):
    def test_kill_switch_pauses_capability(self):
        from counter.core import controls
        controls.switch_off(self.kit.db, "capability:haggle", "operator drill")
        with self.assertRaises(Paused):
            self.evaluate(samples.evaluate_payload(1))
        controls.switch_on(self.kit.db, "capability:haggle")
        self.assertEqual(self.evaluate(samples.evaluate_payload(1))["status"], "blocked")


if __name__ == "__main__":
    unittest.main()
