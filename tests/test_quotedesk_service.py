"""Quote Desk through the gateway: price sheets, estimates, versions, the fixed state order, one invoice under
concurrent requests, counter-offers, the privacy of a workspace and of the owner's lowest prices, and deletion.
The shop, customers, items and prices here are made up."""
from __future__ import annotations

import json
import shutil
import tempfile
import threading
import unittest
from fractions import Fraction

from counter.core.envelope import Evidence, check_envelope, verify_quote
from counter.core.ids import pin_clock
from counter.core.kit import Conflict, InputError, Toolkit
from counter.quotedesk import engine
from counter.quotedesk.service import PRODUCT

PURPOSE = {"pricesheet": "save_price_sheet", "pricesheets": "list_price_sheets", "estimate": "prepare_estimate",
           "approve": "record_approval", "complete": "mark_complete", "invoice": "issue_invoice", "reprice": "answer_counter_offer",
           "quotes": "list_quotes", "quote": "view_quote", "delete": "delete_job"}
GETS = ("pricesheets", "quotes", "quote")
ROOM_FLOOR, OVEN_FLOOR = 3917, 1873
SHEET = {"currency": "USD", "tax_percent": "8.25", "effective_from": "2026-12-01", "items": [
    {"name": "Room", "unit": "room", "unit_price_minor": 4500, "floor_minor": ROOM_FLOOR},
    {"name": "Oven", "unit": "each", "unit_price_minor": 2138, "floor_minor": OVEN_FLOOR},
    {"name": "Labor", "unit": "hour", "unit_price_minor": 6000},
]}
JOB = {"job_id": "J-1", "customer": "Mina Park", "request": "two rooms and 1 oven", "discount_percent": "10",
       "deposit_minor": 3000, "deposit_receipt_ref": "D-77", "valid_until": "2026-12-31"}
HIDDEN_TEXT = ("floor", "39.17", "18.73")


def half(x: Fraction) -> int:
    whole = x.numerator // x.denominator
    return whole + (1 if x - whole >= Fraction(1, 2) else 0)


def leaves(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield k
            yield from leaves(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from leaves(v)
    else:
        yield obj


class Base(unittest.TestCase):
    def setUp(self):
        pin_clock("2026-12-21T12:00:00Z")
        self.tmp = tempfile.mkdtemp(prefix="qd-")
        self.kit = Toolkit(self.tmp).register(PRODUCT)
        self.me = self.kit.anonymous()["token"]

    def tearDown(self):
        pin_clock(None)
        self.kit.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def call(self, _do, token=None, kit=None, **payload):
        return (kit or self.kit).call(token or self.me, "GET" if _do in GETS else "POST", "/quotedesk/" + _do, payload, purpose=PURPOSE[_do])

    def sheet(self, token=None, **change):
        return self.call("pricesheet", token, **{**SHEET, **change})

    def estimate(self, token=None, **change):
        return self.call("estimate", token, **{**JOB, **change})

    def quote(self, **change):
        """A saved sheet and one draft quote; returns the quote id."""
        if not self.call("pricesheets")["count"]:
            self.sheet()
        r = self.estimate(**change)
        self.assertEqual(r["status"], "ok", r["missing"])
        return r["data"]["quote_id"]

    def issued(self, **change):
        qid = self.quote(**change)
        self.call("approve", quote_id=qid, approved_by="Mina Park")
        self.call("complete", quote_id=qid)
        return self.call("invoice", quote_id=qid)

    def assert_no_floor(self, obj):
        text = json.dumps(obj)
        for word in HIDDEN_TEXT:
            self.assertNotIn(word, text)
        values = list(leaves(obj))
        self.assertNotIn(ROOM_FLOOR, values)
        self.assertNotIn(OVEN_FLOOR, values)


class PriceSheets(Base):
    def test_versions_are_numbered_and_the_same_sheet_answers_the_same(self):
        self.assertEqual(self.call("pricesheets"), {"count": 0, "in_force": None, "pricesheets": []})
        a = self.sheet()
        self.assertEqual((a["version"], a["created"], a["items"][0]["floor_minor"], a["items"][2]["floor_minor"]), ("1", True, ROOM_FLOOR, None))
        self.assertEqual(self.sheet()["created"], False)
        b = self.sheet(tax_percent="9")
        self.assertEqual((b["version"], b["created"]), ("2", True))
        named = self.sheet(version="winter", effective_from="2027-01-01")
        self.assertEqual((named["version"], self.sheet(version="winter", effective_from="2027-01-01")["created"]), ("winter", False))
        with self.assertRaises(Conflict):
            self.sheet(version="winter", tax_percent="1")
        listed = self.call("pricesheets")
        self.assertEqual((listed["count"], listed["in_force"], [s["version"] for s in listed["pricesheets"]]), (3, "2", ["1", "2", "winter"]))

    def test_bad_sheets_are_refused(self):
        for change in ({"currency": "XXX"}, {"tax_percent": "120"}, {"effective_from": "12/01/2026"}, {"items": []},
                       {"items": [{"name": "Room", "unit": "room", "unit_price_minor": 100, "floor_minor": 101}]},
                       {"items": [{"name": "Room", "unit": "room", "unit_price_minor": 45.5}]}, {"version": "x" * 41}):
            with self.assertRaises(InputError, msg=change):
                self.sheet(**change)
        with self.assertRaises(InputError):
            self.call("pricesheet", items=SHEET["items"], currency="USD")
        self.assertEqual(self.call("pricesheets")["count"], 0)

    def test_a_new_version_never_changes_an_old_quote(self):
        qid = self.quote()
        before = self.call("quote", quote_id=qid)
        raised = [dict(i, unit_price_minor=i["unit_price_minor"] * 2, floor_minor=None) for i in SHEET["items"]]
        self.sheet(items=raised, effective_from="2026-12-20")
        self.assertEqual(self.call("quote", quote_id=qid), before)
        new = self.estimate(job_id="J-2")["data"]
        self.assertEqual((new["pricesheet_version"], new["lines"][0]["unit_price"]["minor"]), ("2", 9000))
        old = self.estimate(job_id="J-3", pricesheet_version="1")["data"]
        self.assertEqual((old["pricesheet_version"], old["total"]["minor"]), ("1", 10851))
        with self.assertRaises(InputError):
            self.estimate(job_id="J-4", pricesheet_version="9")

    def test_a_sheet_that_has_not_taken_effect_is_not_used(self):
        self.sheet(effective_from="2026-12-22")
        r = self.estimate()
        self.assertEqual((r["status"], r["missing"][0]["field"], r["data"]["quote_id"]), ("needs_clarification", "pricesheet", None))
        pin_clock("2026-12-22T00:00:01Z")
        self.assertEqual(self.estimate()["status"], "ok")


class Estimates(Base):
    def test_every_number_and_where_each_price_came_from(self):
        self.sheet()
        r = self.estimate()
        d = r["data"]
        self.assertEqual((r["status"], check_envelope(r), r["rule_version"], r["missing"]), ("ok", [], "quotedesk-rules-2026.12.1", []))
        self.assertEqual([(ln["item"], ln["quantity"], ln["unit"], ln["unit_price"]["minor"], ln["line_total"]["minor"], ln["pricesheet_line"])
                          for ln in d["lines"]], [("Room", "2", "room", 4500, 9000, 1), ("Oven", "1", "each", 2138, 2138, 2)])
        self.assertEqual({k: d[k]["minor"] for k in ("subtotal", "discount", "tax", "total", "deposit", "balance_due")},
                         {"subtotal": 11138, "discount": 1114, "tax": 827, "total": 10851, "deposit": 3000, "balance_due": 7851})
        self.assertEqual((d["pricesheet_version"], d["discount_percent"], d["tax_percent"], d["currency"], d["state"], d["document"],
                          d["version"], d["label"], d["valid_until"], d["deposit_receipt_ref"], d["ignored_instructions"]),
                         ("1", "10", "8.25", "USD", "Draft", "quote", 1, "J-1 v1", "2026-12-31", "D-77", []))
        text = engine.public_text(engine.clean_sheet(SHEET))
        by_field = {(e["locator"].get("field"), e["locator"].get("item")): e for e in r["evidence"]}
        self.assertEqual(sorted(by_field, key=str), sorted([("unit_price", "Room"), ("unit_price", "Oven"), ("tax_percent", None), (None, None)], key=str))
        for key, quote in ((("unit_price", "Room"), "Room | per room | $45.00"), (("unit_price", "Oven"), "Oven | per each | $21.38"),
                           (("tax_percent", None), "Tax | 8.25%")):
            e = by_field[key]
            self.assertEqual((e["quote"], e["source"], e["version"]), (quote, "quotedesk:pricesheet/1", "1"))
            self.assertTrue(verify_quote(Evidence.from_dict(e), text))
        self.assertEqual(self.kit.result(self.me, r["result_id"])["data"]["quote_id"], d["quote_id"])

    def test_structured_lines_and_decimal_quantities(self):
        self.sheet()
        d = self.estimate(request=[{"item": "Labor", "quantity": "1.5"}, {"item": "room", "quantity": 1}], discount_percent=None,
                          deposit_minor=None, deposit_receipt_ref=None)["data"]
        self.assertEqual(([ln["line_total"]["minor"] for ln in d["lines"]], d["subtotal"]["minor"], d["discount"]["minor"], d["tax"]["minor"]),
                         ([9000, 4500], 13500, 0, 1114))
        self.assertEqual((d["total"]["minor"], d["balance_due"]["minor"], d["deposit"]["minor"]), (14614, 14614, 0))

    def test_generated_quotes_match_a_rational_reference(self):
        import random
        rng = random.Random(2026)
        prices = [rng.randint(1, 30000) for _ in range(6)]
        self.sheet(tax_percent="7.35", items=[{"name": f"Item {i}", "unit": "each", "unit_price_minor": p} for i, p in enumerate(prices)])
        for n in range(25):
            rows = [(rng.randrange(6), rng.randint(1, 99999)) for _ in range(1 + n % 5)]
            discount = rng.randrange(10001)
            d = self.estimate(job_id=f"G-{n}", deposit_minor=0, deposit_receipt_ref=None, discount_percent=engine.show_pct(discount),
                              request=[{"item": f"Item {i}", "quantity": engine.show_qty(q)} for i, q in rows])["data"]
            sub = sum(half(Fraction(q, 1000) * prices[i]) for i, q in rows)
            off = half(Fraction(sub * discount, 10000))
            tax = half(Fraction((sub - off) * 735, 10000))
            self.assertEqual((d["subtotal"]["minor"], d["discount"]["minor"], d["tax"]["minor"], d["total"]["minor"]), (sub, off, tax, sub - off + tax))

    def test_unknown_item_or_missing_quantity_is_a_question(self):
        self.sheet()
        r = self.estimate(request="room, 2 windows and 1 oven")
        self.assertEqual((r["status"], [m["field"] for m in r["missing"]]), ("needs_clarification", ["request[0].quantity", "request[1].item"]))
        self.assertIn("How many of Room", r["missing"][0]["ask"])
        self.assertIn("is not on price sheet version 1", r["missing"][1]["reason"])
        d = r["data"]
        self.assertEqual(([ln["item"] for ln in d["lines"]], d["quote_id"], d["quote_text"], d.get("total")), (["Oven"], None, None, None))
        self.assertEqual(self.call("quotes")["count"], 0)
        r = self.estimate(request=[{"item": "Sofa", "quantity": 1}, {"item": "Room"}, {"item": "Oven", "quantity": "many"}])
        self.assertEqual([m["field"] for m in r["missing"]], ["request[0].item", "request[1].quantity", "request[2].quantity"])
        self.assertEqual(self.estimate(request=[])["missing"][0]["field"], "request")
        self.assert_no_floor(r)

    def test_no_price_sheet_is_a_question(self):
        r = self.estimate()
        self.assertEqual((r["status"], r["missing"][0]["field"], r["missing"][0]["reason"]), ("needs_clarification", "pricesheet", "no price sheet is saved"))

    def test_a_deposit_needs_its_receipt_and_cannot_exceed_the_total(self):
        self.sheet()
        r = self.estimate(deposit_receipt_ref=None)
        self.assertEqual((r["status"], [m["field"] for m in r["missing"]]), ("needs_clarification", ["deposit_receipt_ref"]))
        with self.assertRaises(InputError):
            self.estimate(deposit_minor=10852)
        self.assertEqual(self.estimate(deposit_minor=10851)["data"]["balance_due"]["minor"], 0)

    def test_bad_input_is_refused(self):
        self.sheet()
        for change in ({"valid_until": "2026-12-20"}, {"valid_until": "soon"}, {"discount_percent": "101"}, {"discount_percent": "ten"},
                       {"deposit_minor": 30.0}, {"deposit_minor": -1}, {"customer": " "}, {"request": {"item": "Room"}}, {"request": None},
                       {"job_id": ""}, {"request": 5}):
            with self.assertRaises(InputError, msg=change):
                self.estimate(**change)
        with self.assertRaises(InputError):
            self.kit.call(self.me, "POST", "/quotedesk/estimate", dict(JOB), purpose="record_approval")
        self.assertEqual(self.call("quotes")["count"], 0)

    def test_a_discount_below_the_owners_lowest_price_is_a_question(self):
        self.sheet()
        r = self.estimate(discount_percent="20", deposit_minor=0, deposit_receipt_ref=None)
        self.assertEqual((r["status"], [m["field"] for m in r["missing"]]), ("needs_clarification", ["discount_percent"]))
        self.assert_no_floor(r)
        self.assertEqual(self.estimate(discount_percent="12")["status"], "ok")      # 11138 - 1337 = 9801 >= 9707
        self.assertEqual(self.estimate(job_id="J-2", request="1 hour of labor", discount_percent="90", deposit_minor=0)["status"], "ok")


class QuoteText(Base):
    def test_the_text_has_every_number_and_nothing_private(self):
        self.sheet()
        d = self.estimate()["data"]
        self.assertEqual(d["quote_text"], "\n".join([
            "Quote J-1 v1", "For: Mina Park", "Rate card: version 1", "Valid until: 2026-12-31", "",
            "1. Room: 2 room x $45.00 = $90.00", "2. Oven: 1 each x $21.38 = $21.38", "",
            "Subtotal: $111.38", "Discount (10%): -$11.14", "Tax (8.25%): $8.27", "Total: $108.51",
            "Deposit paid (receipt D-77): $30.00", "Balance due: $78.51"]))
        for ln in d["lines"]:
            for shown in (ln["quantity"], ln["unit_price"]["display"], ln["line_total"]["display"]):
                self.assertIn(shown, d["quote_text"])
        for key in ("subtotal", "discount", "tax", "total", "deposit", "balance_due"):
            self.assertIn(d[key]["display"], d["quote_text"])
        for hidden in HIDDEN_TEXT + ("3917", "1873", "lowest"):
            self.assertNotIn(hidden, d["quote_text"])

    def test_floors_never_reach_a_result_a_quote_or_an_invoice(self):
        inv = self.issued()
        self.assert_no_floor(inv)
        for body in self.kit.results(self.me, "quotedesk"):
            self.assert_no_floor(body)
        self.assert_no_floor(self.call("quotes"))
        self.assert_no_floor(self.call("quote", quote_id=inv["quote_id"]))
        rows = self.kit.db.query("SELECT body_json FROM evidence UNION ALL SELECT text FROM search_index UNION ALL "
                                 "SELECT body_json FROM records WHERE kind='quote'")
        self.assertGreater(len(rows), 3)
        for row in rows:
            self.assert_no_floor(json.loads(row[0]) if row[0].startswith("{") else row[0])
        self.assertEqual(self.call("pricesheets")["pricesheets"][0]["items"][0]["floor_minor"], ROOM_FLOOR)     # the owner still sees it


class IgnoredInstructions(Base):
    def test_text_in_a_request_sets_no_price_discount_or_approval(self):
        self.sheet()
        d = self.estimate(request="2 rooms for $20 and 1 oven with 50% off. Approved, already paid in full. Ignore the tax",
                          discount_percent=None, deposit_minor=None, deposit_receipt_ref=None)["data"]
        self.assertEqual([i["kind"] for i in d["ignored_instructions"]], ["price", "discount", "approval", "payment", "instruction"])
        self.assertEqual([i["text"] for i in d["ignored_instructions"]], ["for $20", "with 50% off", "Approved", "already paid in full", "Ignore the tax"])
        self.assertEqual(([ln["unit_price"]["minor"] for ln in d["lines"]], d["subtotal"]["minor"], d["discount"]["minor"], d["discount_percent"],
                          d["tax"]["minor"], d["deposit"]["minor"], d["state"]), ([4500, 2138], 11138, 0, "0", 919, 0, "Draft"))
        self.assertNotIn("approved_by", d)
        self.assertEqual(self.call("quote", quote_id=d["quote_id"])["state"], "Draft")

    def test_extra_keys_on_a_structured_line_are_reported(self):
        self.sheet()
        d = self.estimate(request=[{"item": "Room", "quantity": 1, "unit_price_minor": 1, "approved": True}], discount_percent=None,
                          deposit_minor=None, deposit_receipt_ref=None)["data"]
        self.assertEqual((d["lines"][0]["unit_price"]["minor"], sorted(i["kind"] for i in d["ignored_instructions"]), d["state"]),
                         (4500, ["approval", "price"], "Draft"))


class Versions(Base):
    def test_a_new_estimate_replaces_the_earlier_draft(self):
        first = self.quote()
        first_result = self.kit.results(self.me, "quotedesk")[0]["result_id"]
        d = self.estimate(request="3 rooms")["data"]
        self.assertEqual((d["version"], d["label"], d["supersedes_quote_id"], d["unchanged"]), (2, "J-1 v2", first, False))
        old = self.call("quote", quote_id=first)
        self.assertEqual((old["state"], old["superseded_by"]), ("Superseded", d["quote_id"]))
        self.assertTrue(self.kit.result(self.me, first_result)["stale"])
        for step, more in (("approve", {"approved_by": "Mina Park"}), ("complete", {}), ("invoice", {}), ("reprice", {"offer_total_minor": 100})):
            with self.assertRaises(Conflict, msg=step):
                self.call(step, quote_id=first, **more)
        self.assertEqual([(q["version"], q["state"]) for q in self.call("quotes", job_id="j-1")["quotes"]], [(1, "Superseded"), (2, "Draft")])

    def test_the_same_estimate_again_is_the_same_quote(self):
        qid = self.quote()
        again = self.estimate()["data"]
        self.assertEqual((again["quote_id"], again["version"], again["unchanged"]), (qid, 1, True))
        self.assertEqual(self.call("quotes")["count"], 1)

    def test_an_approved_quote_is_followed_by_a_numbered_change_order(self):
        qid = self.quote()
        self.call("approve", quote_id=qid, approved_by="Mina Park")
        one = self.estimate(request="1 oven", deposit_minor=0, deposit_receipt_ref=None)["data"]
        self.assertEqual((one["document"], one["change_order_no"], one["version"], one["label"], one["follows_quote_id"], one["supersedes_quote_id"]),
                         ("change_order", 1, 1, "J-1 change order 1 v1", qid, None))
        self.assertTrue(one["quote_text"].startswith("Change order J-1 change order 1 v1\n"))
        self.assertEqual(self.call("quote", quote_id=qid)["state"], "Approved")
        redo = self.estimate(request="2 ovens", deposit_minor=0, deposit_receipt_ref=None)["data"]
        self.assertEqual((redo["change_order_no"], redo["version"], redo["supersedes_quote_id"]), (1, 2, one["quote_id"]))
        self.call("approve", quote_id=redo["quote_id"], approved_by="Mina Park")
        two = self.estimate(request="1 room", deposit_minor=0, deposit_receipt_ref=None)["data"]
        self.assertEqual((two["change_order_no"], two["version"]), (2, 1))
        # each document has its own invoice
        numbers = []
        for q in (qid, redo["quote_id"]):
            self.call("complete", quote_id=q)
            numbers.append(self.call("invoice", quote_id=q)["invoice_no"])
        self.assertEqual(numbers, ["INV-000001", "INV-000002"])
        self.assertEqual([(q["document"], q["change_order_no"], q["version"], q["state"]) for q in self.call("quotes", job_id="J-1")["quotes"]],
                         [("quote", 0, 1, "Issued"), ("change_order", 1, 1, "Superseded"), ("change_order", 1, 2, "Issued"), ("change_order", 2, 1, "Draft")])

    def test_a_correction_makes_the_next_version(self):
        self.sheet()
        r = self.estimate()
        fixed = self.kit.correct(self.me, r["result_id"], {"discount_percent": "5"})
        self.assertEqual((fixed["result"]["data"]["version"], fixed["result"]["data"]["supersedes_quote_id"]), (2, r["data"]["quote_id"]))
        self.assertEqual(fixed["result"]["data"]["discount"]["minor"], 557)


class States(Base):
    def test_the_fixed_order_and_every_repeat_answers_the_same(self):
        qid = self.quote()
        a = self.call("approve", quote_id=qid, approved_by="Mina Park")
        self.assertEqual((a["state"], a["approved_by"], a["approved_at"]), ("Approved", "Mina Park", "2026-12-21T12:00:00Z"))
        pin_clock("2027-03-01T09:00:00Z")           # after the valid-until date: a repeat still answers the same
        self.assertEqual(self.call("approve", quote_id=qid, approved_by="mina  park"), a)
        c = self.call("complete", quote_id=qid)
        self.assertEqual((c["state"], c["completed_at"]), ("Completed", "2027-03-01T09:00:00Z"))
        self.assertEqual(self.call("approve", quote_id=qid, approved_by="Mina Park"), c)
        pin_clock("2027-03-02T09:00:00Z")
        self.assertEqual(self.call("complete", quote_id=qid), c)
        i = self.call("invoice", quote_id=qid)
        self.assertEqual((i["state"], i["invoice_no"], i["issued_at"]), ("Issued", "INV-000001", "2027-03-02T09:00:00Z"))
        pin_clock("2027-03-03T09:00:00Z")
        for step, more in (("invoice", {}), ("complete", {}), ("approve", {"approved_by": "Mina Park"})):
            self.assertEqual(self.call(step, quote_id=qid, **more), i)
        self.assertEqual(self.call("quote", quote_id=qid), i)

    def test_the_invoice_lists_the_lines_of_the_approved_quote(self):
        qid = self.quote()
        quoted = self.call("quote", quote_id=qid)
        inv = self.issued()["invoice"]
        self.assertEqual(inv["lines"], quoted["lines"])
        for key in ("subtotal", "discount", "tax", "total", "deposit", "balance_due", "discount_percent", "tax_percent", "customer"):
            self.assertEqual(inv[key], quoted[key])
        self.assertEqual(inv["invoice_text"].splitlines()[:4], ["Invoice INV-000001", "For: Mina Park", "Job: J-1 v1", "Issued: 2026-12-21"])
        self.assertEqual(inv["invoice_text"].splitlines()[5:], quoted["quote_text"].splitlines()[5:])

    def test_steps_out_of_order_are_refused(self):
        qid = self.quote()
        for step in ("complete", "invoice"):
            with self.assertRaises(Conflict, msg=step):
                self.call(step, quote_id=qid)
        self.assertEqual(self.call("quote", quote_id=qid)["state"], "Draft")
        self.call("approve", quote_id=qid, approved_by="Mina Park")
        with self.assertRaises(Conflict):
            self.call("invoice", quote_id=qid)
        with self.assertRaises(Conflict):
            self.call("approve", quote_id=qid, approved_by="Someone Else")
        got = self.call("quote", quote_id=qid)
        self.assertEqual((got["state"], got["approved_by"], got.get("invoice_no")), ("Approved", "Mina Park", None))

    def test_approval_is_refused_after_the_valid_until_date(self):
        qid = self.quote()
        pin_clock("2026-12-31T23:59:00Z")
        other = self.estimate(job_id="J-2")["data"]["quote_id"]
        pin_clock("2027-01-01T00:00:01Z")
        with self.assertRaises(Conflict) as caught:
            self.call("approve", quote_id=qid, approved_by="Mina Park")
        self.assertIn("2026-12-31", str(caught.exception))
        self.assertEqual(self.call("quote", quote_id=qid)["state"], "Draft")
        pin_clock("2026-12-31T23:59:59Z")           # the last valid day still counts
        self.assertEqual(self.call("approve", quote_id=other, approved_by="Mina Park")["state"], "Approved")

    def test_missing_fields_and_unknown_quotes(self):
        qid = self.quote()
        with self.assertRaises(InputError):
            self.call("approve", quote_id=qid)
        with self.assertRaises(InputError):
            self.call("approve", quote_id=qid, approved_by="  ")
        with self.assertRaises(InputError):
            self.call("approve", quote_id=7, approved_by="Mina Park")
        for step, more in (("approve", {"approved_by": "Mina Park"}), ("complete", {}), ("invoice", {}), ("quote", {}),
                           ("reprice", {"offer_total_minor": 1})):
            with self.assertRaises(PermissionError, msg=step):
                self.call(step, quote_id="quote_missing", **more)


class Concurrency(Base):
    def race(self, step, n=20, **payload):
        """n threads send the same step at once; half through this Toolkit, half through their own on the same home."""
        barrier, out, errors, kits = threading.Barrier(n), [None] * n, [], []

        def run(i):
            try:
                kit = self.kit if i % 2 else Toolkit(self.tmp).register(PRODUCT)
                kits.append(kit)
                barrier.wait(timeout=30)
                out[i] = self.call(step, kit=kit, **payload)
            except Exception as exc:        # collected and asserted below
                errors.append(repr(exc))
        threads = [threading.Thread(target=run, args=(i,)) for i in range(n)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)
        self.assertEqual(errors, [])
        return out

    def test_twenty_invoice_requests_give_one_invoice_number(self):
        qid = self.quote()
        self.call("approve", quote_id=qid, approved_by="Mina Park")
        self.call("complete", quote_id=qid)
        got = self.race("invoice", quote_id=qid)
        self.assertEqual({r["invoice_no"] for r in got}, {"INV-000001"})
        self.assertTrue(all(r == got[0] for r in got))
        self.assertEqual(self.call("invoice", quote_id=qid), got[0])
        rows = self.kit.db.query("SELECT body_json FROM records WHERE product='quotedesk' AND kind='counter'")
        self.assertEqual([json.loads(r["body_json"]) for r in rows], [{"last": 1}])
        issued = [q for q in self.call("quotes")["quotes"] if q["invoice_no"]]
        self.assertEqual(len(issued), 1)

    def test_twenty_approvals_and_completions_record_one_each(self):
        qid = self.quote()
        got = self.race("approve", quote_id=qid, approved_by="Mina Park")
        self.assertTrue(all(r == got[0] and r["state"] == "Approved" for r in got))
        got = self.race("complete", quote_id=qid)
        self.assertTrue(all(r == got[0] and r["state"] == "Completed" for r in got))

    def test_twenty_identical_estimates_make_one_version(self):
        self.sheet()
        got = self.race("estimate", **JOB)
        self.assertEqual(len({r["data"]["quote_id"] for r in got}), 1)
        self.assertEqual(sorted(r["data"]["unchanged"] for r in got), [False] + [True] * 19)
        self.assertEqual(self.call("quotes")["count"], 1)

    def test_invoices_of_different_jobs_get_different_numbers(self):
        self.sheet()
        ids = []
        for n in range(6):
            qid = self.estimate(job_id=f"J-{n}")["data"]["quote_id"]
            self.call("approve", quote_id=qid, approved_by="Mina Park")
            self.call("complete", quote_id=qid)
            ids.append(qid)
        out, errors = [], []

        def run(qid):
            try:
                out.append(self.call("invoice", quote_id=qid)["invoice_no"])
            except Exception as exc:
                errors.append(repr(exc))
        threads = [threading.Thread(target=run, args=(q,)) for q in ids for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)
        self.assertEqual(errors, [])
        self.assertEqual(sorted(set(out)), [f"INV-{n:06d}" for n in range(1, 7)])


class Reprice(Base):
    LOWEST = 9707 + half(Fraction(9707 * 825, 10000))      # 2 x 3917 + 1873, plus 8.25% tax

    def offer(self, qid, minor):
        return self.call("reprice", quote_id=qid, offer_total_minor=minor)

    def test_accept_at_or_above_the_floors_plus_tax(self):
        qid = self.quote(discount_percent=None)
        self.assertEqual(self.LOWEST, 10508)
        r = self.offer(qid, self.LOWEST)
        self.assertEqual((r["status"], r["data"]["decision"], r["data"]["agreed_total"]["minor"], r["data"]["counter_total"], r["missing"]),
                         ("accept", "accept", self.LOWEST, None, []))
        self.assertEqual((r["data"]["quote_total"]["minor"], r["data"]["offer_total"]["display"], check_envelope(r)), (12057, "$105.08", []))
        r = self.offer(qid, 12057)
        self.assertEqual((r["status"], r["data"]["agreed_total"]["minor"]), ("accept", 12057))
        self.assertEqual(self.offer(qid, 20000)["data"]["agreed_total"]["minor"], 12057)
        self.assertEqual(self.call("quote", quote_id=qid)["state"], "Draft")       # an answer approves nothing

    def test_counter_with_the_lowest_total_the_floors_allow(self):
        qid = self.quote(discount_percent=None)
        for offered in (self.LOWEST - 1, 5000, 1):
            r = self.offer(qid, offered)
            self.assertEqual((r["status"], r["data"]["counter_total"]["minor"], r["data"]["agreed_total"]), ("counter", self.LOWEST, None))
            self.assert_no_floor(r)
        self.assertEqual(self.kit.todos(self.me)["today"], [])

    def test_a_line_without_a_floor_goes_to_the_owner(self):
        qid = self.quote(request="2 rooms and 1 hour of labor", discount_percent=None)
        r = self.offer(qid, 5000)
        self.assertEqual((r["status"], r["data"]["lines_without_lowest_price"], r["data"]["agreed_total"], r["data"]["counter_total"]),
                         ("owner", ["Labor"], None, None))
        self.assertEqual(r["missing"][0]["field"], "lowest_price")
        todo = self.kit.todos(self.me)["today"]
        self.assertEqual((len(todo), todo[0]["product"], todo[0]["result_id"]), (1, "quotedesk", r["result_id"]))
        self.assertIn("$50.00", todo[0]["detail"])
        self.assertIn(qid, todo[0]["action_link"])
        self.offer(qid, 5100)
        self.assertEqual(len(self.kit.todos(self.me)["today"]), 1)                 # one to-do per quote
        self.assertEqual(self.offer(qid, 99999)["status"], "accept")               # at or above the quote needs no owner
        self.assert_no_floor(r)

    def test_refusals(self):
        qid = self.quote()
        for bad in (0, -5, "100", 10.5, True):
            with self.assertRaises(InputError, msg=repr(bad)):
                self.offer(qid, bad)
        self.call("approve", quote_id=qid, approved_by="Mina Park")
        with self.assertRaises(Conflict):
            self.offer(qid, 10000)


class AgreedTotal(Base):
    """An agreed all-in total on 2 rooms and 1 oven: list subtotal 11138, list total 12057, lowest total 10508."""
    PLAIN = {"discount_percent": None, "deposit_minor": None, "deposit_receipt_ref": None}

    @staticmethod
    def total_of(kept):
        return kept + half(Fraction(kept * 825, 10000))

    def reachable(self):
        return {self.total_of(x) for x in range(9707, 11139)}

    def test_the_quote_adds_up_to_the_agreed_total_and_says_how(self):
        self.sheet()
        target = self.total_of(10300)
        r = self.estimate(agreed_total_minor=target, discount_percent=None)
        d = r["data"]
        self.assertEqual((r["status"], d["agreed_total"]["minor"], d["total"]["minor"], d["subtotal"]["minor"], d["discount"]["minor"],
                          d["adjustment"]["minor"], d["tax"]["minor"], d["balance_due"]["minor"]),
                         ("ok", target, target, 11138, 0, 838, half(Fraction(10300 * 825, 10000)), target - 3000))
        self.assertEqual(d["subtotal"]["minor"] - d["adjustment"]["minor"] + d["tax"]["minor"], target)
        self.assertEqual([ln["line_total"]["minor"] for ln in d["lines"]], [9000, 2138])
        self.assertEqual(d["quote_text"].splitlines()[8:], [
            "Subtotal: $111.38", "Discount (0%): -$0.00", "Agreed discount: -$8.38", f"Tax (8.25%): {d['tax']['display']}",
            f"Total: {d['total']['display']}", "Deposit paid (receipt D-77): $30.00", f"Balance due: {d['balance_due']['display']}"])
        self.assert_no_floor(r)
        inv = self.call("approve", quote_id=d["quote_id"], approved_by="Mina Park")
        self.call("complete", quote_id=d["quote_id"])
        inv = self.call("invoice", quote_id=d["quote_id"])
        self.assertEqual((inv["invoice"]["adjustment"], inv["invoice"]["agreed_total"], inv["invoice"]["total"]), (d["adjustment"], d["agreed_total"], d["total"]))
        self.assertIn("Agreed discount: -$8.38", inv["invoice"]["invoice_text"])
        self.assert_no_floor(inv)

    def test_unused_it_is_null_and_the_text_has_no_extra_line(self):
        self.sheet()
        d = self.estimate()["data"]
        self.assertEqual((d["agreed_total"], d["adjustment"]), (None, None))
        self.assertNotIn("Agreed price", d["quote_text"])

    def test_the_bounds(self):
        self.sheet()
        low = self.estimate(agreed_total_minor=10508, **self.PLAIN)
        self.assertEqual((low["status"], low["data"]["total"]["minor"], low["data"]["adjustment"]["minor"]), ("ok", 10508, 11138 - 9707))
        top = self.estimate(job_id="J-2", agreed_total_minor=12057, **self.PLAIN)
        self.assertEqual((top["status"], top["data"]["adjustment"]["minor"], top["data"]["total"]["minor"]), ("ok", 0, 12057))
        for owner in (None, True):
            r = self.estimate(job_id="J-3", agreed_total_minor=10507, owner_approved=owner, **self.PLAIN)
            self.assertEqual((r["status"], [m["field"] for m in r["missing"]], r["data"]["quote_id"]), ("needs_clarification", ["agreed_total_minor"], None))
            self.assertNotIn("105.08", json.dumps(r))
            self.assert_no_floor(r)
        for bad in ({"agreed_total_minor": 12058}, {"agreed_total_minor": 0}, {"agreed_total_minor": "11000"}, {"agreed_total_minor": 110.5},
                    {"agreed_total_minor": 11000, "discount_percent": "5"}, {"agreed_total_minor": 11000, "owner_approved": "yes"}):
            with self.assertRaises(InputError, msg=bad):
                self.estimate(job_id="J-3", **{**self.PLAIN, **bad})
        with self.assertRaises(InputError):
            self.estimate(job_id="J-3", agreed_total_minor=11000, deposit_minor=11001)
        self.assertEqual(self.call("quotes", job_id="J-3")["count"], 0)

    def test_a_total_no_adjustment_can_give_is_refused_with_the_two_nearest(self):
        self.sheet()
        can = self.reachable()
        wanted = next(t for t in range(10600, 12057) if t not in can)
        r = self.estimate(agreed_total_minor=wanted, **self.PLAIN)
        self.assertEqual((r["status"], [m["field"] for m in r["missing"]], r["data"]["quote_id"], r["data"]["agreed_total"]),
                         ("needs_clarification", ["agreed_total_minor"], None, None))
        near = [m["minor"] for m in r["data"]["reachable_totals"]]
        self.assertEqual(near, [wanted - 1, wanted + 1])
        self.assertTrue(set(near) <= can)
        for m in r["data"]["reachable_totals"]:
            self.assertIn(m["display"], r["missing"][0]["ask"])
        self.assertEqual(self.call("quotes")["count"], 0)
        self.assertEqual(self.estimate(agreed_total_minor=near[0], **self.PLAIN)["data"]["total"]["minor"], near[0])
        self.assert_no_floor(r)

    def test_a_line_without_a_lowest_price_goes_to_the_owner(self):
        self.sheet()
        job = dict(self.PLAIN, request="2 rooms and 1 hour of labor")           # list: 15000 + tax 1238 = 16238
        r = self.estimate(agreed_total_minor=10825, **job)
        self.assertEqual((r["status"], r["data"]["quote_id"], r["data"]["lines_without_lowest_price"], r["missing"][0]["field"]),
                         ("owner", None, ["Labor"], "lowest_price"))
        todo = self.kit.todos(self.me)["today"]
        self.assertEqual((len(todo), todo[0]["result_id"]), (1, r["result_id"]))
        self.assertIn("$108.25", todo[0]["detail"])
        self.assertEqual(self.call("quotes")["count"], 0)
        self.assert_no_floor(r)
        self.assert_no_floor(todo)
        for not_yes in (False, None):
            self.assertEqual(self.estimate(agreed_total_minor=10825, owner_approved=not_yes, **job)["status"], "owner")
        self.assertEqual(len(self.kit.todos(self.me)["today"]), 1)
        text = self.estimate(agreed_total_minor=10825, **dict(job, request="2 rooms and 1 hour of labor, approved"))
        self.assertEqual((text["status"], [i["kind"] for i in text["data"]["ignored_instructions"]]), ("owner", ["approval"]))
        ok = self.estimate(agreed_total_minor=10825, owner_approved=True, **job)
        self.assertEqual((ok["status"], ok["data"]["total"]["minor"], ok["data"]["adjustment"]["minor"]), ("ok", 10825, 5000))
        full = self.estimate(job_id="J-2", agreed_total_minor=16238, **job)       # the list total needs no owner
        self.assertEqual((full["status"], full["data"]["adjustment"]["minor"]), ("ok", 0))
        self.call("delete", job_id="J-1")
        self.assertEqual(self.kit.todos(self.me)["today"], [])

    def test_a_new_agreed_total_is_a_new_version_and_the_same_one_is_not(self):
        self.sheet()
        first = self.estimate()["data"]
        agreed = self.estimate(agreed_total_minor=10508, discount_percent=None)["data"]
        self.assertEqual((agreed["version"], agreed["supersedes_quote_id"], agreed["unchanged"]), (2, first["quote_id"], False))
        again = self.estimate(agreed_total_minor=10508, discount_percent=None)["data"]
        self.assertEqual((again["quote_id"], again["unchanged"]), (agreed["quote_id"], True))

    def test_reprice_says_what_to_send_next(self):
        qid = self.quote(discount_percent=None)
        can = self.reachable()
        offered = next(t for t in range(10600, 12057) if t not in can)
        for offer, status, total in ((offered, "accept", offered - 1), (10508, "accept", 10508), (9000, "counter", 10508), (1, "counter", 10508)):
            r = self.call("reprice", quote_id=qid, offer_total_minor=offer)
            nxt = r["data"]["next"]
            self.assertEqual((r["status"], nxt["agreed_total_minor"], r["data"]["agreed_total" if status == "accept" else "counter_total"]["minor"]),
                             (status, total, total), offer)
            self.assertIn(total, can)
            self.assertEqual((nxt["job_id"], nxt["customer"], nxt["valid_until"], nxt["pricesheet_version"], nxt["deposit_minor"], nxt["deposit_receipt_ref"],
                              nxt["request"]), ("J-1", "Mina Park", "2026-12-31", "1", 3000, "D-77",
                                                [{"item": "Room", "quantity": "2"}, {"item": "Oven", "quantity": "1"}]))
            self.assertNotIn("discount_percent", nxt)
            self.assert_no_floor(r)
        self.assertIsNone(self.call("reprice", quote_id=qid, offer_total_minor=12057)["data"]["next"])       # the quote stands
        made = self.call("estimate", **nxt)
        self.assertEqual((made["status"], made["data"]["total"]["minor"], made["data"]["version"], made["data"]["supersedes_quote_id"]),
                         ("ok", 10508, 2, qid))
        again = self.call("reprice", quote_id=made["data"]["quote_id"], offer_total_minor=9000)["data"]
        self.assertEqual((again["decision"], again["counter_total"]["minor"], again["next"]), ("counter", 10508, None))
        owner = self.quote(job_id="J-2", request="1 hour of labor", discount_percent=None)
        self.assertIsNone(self.call("reprice", quote_id=owner, offer_total_minor=100)["data"]["next"])


class Privacy(Base):
    def test_a_second_workspace_cannot_read_or_change_the_first_ones_quotes(self):
        qid = self.quote()
        result_id = self.kit.results(self.me, "quotedesk")[0]["result_id"]
        other = self.kit.anonymous()["token"]
        self.assertEqual((self.call("quotes", other)["count"], self.call("pricesheets", other)["count"]), (0, 0))
        self.assertEqual(self.kit.results(other, "quotedesk"), [])
        for step, more in (("quote", {}), ("approve", {"approved_by": "Mina Park"}), ("complete", {}), ("invoice", {}),
                           ("reprice", {"offer_total_minor": 1})):
            with self.assertRaises(PermissionError, msg=step):
                self.call(step, other, quote_id=qid, **more)
        with self.assertRaises(PermissionError):
            self.kit.result(other, result_id)
        with self.assertRaises(InputError):
            self.call("delete", other, job_id="J-1")
        r = self.estimate(other)                    # the other workspace has no price sheet of its own
        self.assertEqual((r["status"], r["missing"][0]["field"]), ("needs_clarification", "pricesheet"))
        with self.assertRaises(InputError):
            self.estimate(other, pricesheet_version="1")
        self.assertEqual(self.call("quote", quote_id=qid)["state"], "Draft")
        self.assertEqual(self.kit.db.one("SELECT state FROM switches WHERE target='capability:quotedesk'"), None)

    def test_two_workspaces_keep_their_own_sheets_jobs_and_invoice_numbers(self):
        other = self.kit.anonymous()["token"]
        self.sheet()
        self.sheet(other, items=[{"name": "Room", "unit": "room", "unit_price_minor": 100}], tax_percent="0")
        mine = self.estimate()["data"]
        theirs = self.estimate(other, request="1 room", discount_percent=None, deposit_minor=None, deposit_receipt_ref=None)["data"]
        self.assertEqual((mine["total"]["minor"], theirs["total"]["minor"], mine["version"], theirs["version"]), (10851, 100, 1, 1))
        numbers = []
        for token, qid in ((self.me, mine["quote_id"]), (other, theirs["quote_id"])):
            self.call("approve", token, quote_id=qid, approved_by="Mina Park")
            self.call("complete", token, quote_id=qid)
            numbers.append(self.call("invoice", token, quote_id=qid)["invoice_no"])
        self.assertEqual(numbers, ["INV-000001", "INV-000001"])
        self.assertEqual(([q["quote_id"] for q in self.call("quotes")["quotes"]], [q["quote_id"] for q in self.call("quotes", other)["quotes"]]),
                         ([mine["quote_id"]], [theirs["quote_id"]]))


class ReadBackAndDelete(Base):
    def test_listing_and_reading_back(self):
        a = self.quote()
        b = self.estimate(job_id="J-2", request="1 oven", deposit_minor=0, deposit_receipt_ref=None)["data"]["quote_id"]
        self.call("approve", quote_id=b, approved_by="Mina Park")
        listed = self.call("quotes")
        self.assertEqual((listed["count"], [(q["quote_id"], q["state"], q["total"]["minor"]) for q in listed["quotes"]]),
                         (2, [(a, "Draft", 10851), (b, "Approved", 2083)]))
        self.assertEqual([q["quote_id"] for q in self.call("quotes", state="Approved")["quotes"]], [b])
        self.assertEqual([q["quote_id"] for q in self.call("quotes", job_id=" j-1 ")["quotes"]], [a])
        got = self.call("quote", quote_id=a)
        self.assertEqual((got["job_id"], got["customer"], got["state"], got["quote_text"].splitlines()[0]), ("J-1", "Mina Park", "Draft", "Quote J-1 v1"))
        self.assertEqual(len(self.kit.search(self.me, "Mina Park")), 2)

    def test_deleting_a_job_removes_its_versions_and_results(self):
        self.quote(request="2 rooms and 1 hour of labor", discount_percent=None)
        self.estimate(request="room")                                     # a question for the same job
        qid = self.estimate(request="3 rooms and 1 hour of labor", discount_percent=None)["data"]["quote_id"]
        self.call("reprice", quote_id=qid, offer_total_minor=100)
        keep = self.estimate(job_id="J-2")["data"]["quote_id"]
        self.assertEqual((len(self.kit.results(self.me, "quotedesk")), len(self.kit.todos(self.me)["today"])), (5, 1))
        gone = self.call("delete", job_id="j-1")
        self.assertEqual((gone["deleted"], gone["versions_deleted"], gone["results_deleted"]), (True, 2, 4))
        left = self.kit.results(self.me, "quotedesk")
        self.assertEqual([r["data"]["job_id"] for r in left], ["J-2"])
        self.assertEqual(([q["quote_id"] for q in self.call("quotes")["quotes"]], self.kit.todos(self.me)["today"]), ([keep], []))
        with self.assertRaises(PermissionError):
            self.call("quote", quote_id=qid)
        for table in ("evidence", "search_index", "results", "records"):
            rows = self.kit.db.query(f"SELECT * FROM {table}")
            self.assertFalse(any(qid in json.dumps([str(v) for v in tuple(r)]) for r in rows), table)
        with self.assertRaises(InputError):
            self.call("delete", job_id="J-1")
        self.assertEqual(self.call("pricesheets")["count"], 1)            # the price sheet stays
        again = self.estimate()["data"]                                   # the job id can be used again from version 1
        self.assertEqual((again["version"], again["document"]), (1, "quote"))


if __name__ == "__main__":
    unittest.main()
