"""Haggle rules without the gateway: totals in minor units, a $33 quote over a $30 budget, pauses, forged budgets."""
from __future__ import annotations

import unittest
from datetime import datetime, timezone

from counter.haggle import engine
from fixtures import quotes as samples
from counter.core.ids import pin_clock

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)


def evaluate(po_over=None, quote=None, **kw):
    pin_clock("2026-12-13T12:00:00Z")
    try:
        po, missing = engine.normalize_po({**samples.PURCHASE_ORDER, **(po_over or {})})
        po["po_id"], po["version"] = "po-t", 1
        q = engine.normalize_quote(quote or samples.quote_v1(), "USD")
        reading = engine.extract_lines(q["text"], q["currency"])
        args = dict(now=NOW, prior_versions=[], committed_minor=0, committed_qty=0, trials=[], buyer_refs=["acct-buyer"], rounds_used=0)
        args.update(kw)
        return engine.evaluate(po, q, reading["lines"], reading, **args)
    finally:
        pin_clock(None)


class Money(unittest.TestCase):
    def test_minor_units(self):
        self.assertEqual(engine.to_minor("$30.00", "USD"), 3000)
        self.assertEqual(engine.to_minor("24", "USD"), 2400)
        self.assertEqual(engine.to_minor(3300, "USD"), 3300)
        self.assertEqual(engine.fmt(3300, "USD"), "$33.00")

    def test_floats_refused(self):
        with self.assertRaises(engine.RuleError):
            engine.to_minor(30.0, "USD")
        with self.assertRaises(engine.RuleError):
            engine.to_minor(True, "USD")


class OverBudget(unittest.TestCase):
    def test_33_dollar_quote_is_blocked(self):
        d = evaluate()
        self.assertEqual(d["status"], "blocked")
        self.assertEqual(d["total"]["minor"], 3300)
        self.assertEqual(d["budget"]["minor"], 3000)
        self.assertEqual(d["over_by"]["minor"], 300)
        self.assertEqual(d["counter_offer"]["text"], "$30.00 including all fees")
        self.assertIn("over_budget", [b["code"] for b in d["block_reasons"]])

    def test_lines_are_found_with_ranges(self):
        q = samples.quote_v1()
        r = engine.extract_lines(q["text"], "USD")
        amounts = sorted(ln["amount_minor"] for ln in r["lines"] if ln["kind"] in engine.COUNTED_KINDS)
        self.assertEqual(amounts, [300, 600, 2400])
        for ln in r["lines"]:
            a, b = ln["text_range"]
            self.assertEqual(q["text"][a:b], ln["quote"])

    def test_all_in_29_within_budget(self):
        d = evaluate(quote=samples.quote_v2())
        self.assertEqual(d["status"], "within_budget")
        self.assertEqual(d["total"]["minor"], 2900)

    def test_renewal_removed_is_approvable(self):
        d = evaluate(quote=samples.quote_v3())
        self.assertEqual(d["status"], "within_budget")
        self.assertTrue(d["approvable"])


class Pauses(unittest.TestCase):
    def _q(self, text, **kw):
        q = samples.quote_v3()
        q["text"] = text
        q.update(kw)
        return q

    def test_unknown_fee_pauses(self):
        q = samples.quote_v3()
        q["text"] += "\nHandling fee: calculated at checkout"
        d = evaluate(quote=q)
        self.assertEqual(d["status"], "paused")
        self.assertIn("unknown_fee", [p["code"] for p in d["pause_reasons"]])

    def test_currency_mismatch_pauses(self):
        q = samples.quote_v3()
        q["currency"] = "CAD"
        q["text"] = q["text"].replace("$", "C$")
        d = evaluate(quote=q)
        self.assertIn("currency_mismatch", [p["code"] for p in d["pause_reasons"]])
        self.assertFalse(d["approvable"])

    def test_product_version_change_pauses(self):
        prior = [{"version": 1, "seller_id": "seller-brightwater", "product_version": "CM-4410 rev A", "sku": "CM-4410"}]
        d = evaluate(quote=samples.quote_v3(), prior_versions=prior)
        self.assertIn("product_version_changed", [p["code"] for p in d["pause_reasons"]])

    def test_payee_not_seller_pauses(self):
        q = samples.quote_v3()
        q["seller"] = {**q["seller"], "payee_ref": "someone-else"}
        d = evaluate(quote=q)
        self.assertIn("identity_unclear", [p["code"] for p in d["pause_reasons"]])

    def test_no_acceptance_method_pauses(self):
        d = evaluate(po_over={"acceptance": {"method": "none"}}, quote=samples.quote_v3())
        self.assertIn("no_acceptance_check", [p["code"] for p in d["pause_reasons"]] + [p["code"] for p in d["pending_approval"]])
        self.assertFalse(d["approvable"])

    def test_cross_year_date_is_not_guessed(self):
        q = samples.quote_v3()
        q.pop("valid_until", None)
        q["text"] = q["text"].split("Valid until")[0] + "Valid until: January 5"
        d = evaluate(quote=q)
        self.assertIn("validity_unclear", [p["code"] for p in d["pause_reasons"]])

    def test_expired_quote_blocked(self):
        q = samples.quote_v3()
        q["valid_until"] = "2026-12-01T00:00:00Z"
        q["text"] = q["text"].split("Valid until")[0] + "Valid until: 2026-12-01"
        d = evaluate(quote=q)
        self.assertIn("quote_expired", [b["code"] for b in d["block_reasons"]])

    def test_self_dealing_refused(self):
        q = samples.quote_v3()
        q["seller"] = {**q["seller"], "account_ref": "acct-buyer"}
        d = evaluate(quote=q)
        self.assertIn("self_dealing", [b["code"] for b in d["block_reasons"]])


class ForgedBudget(unittest.TestCase):
    def test_budget_line_in_quote_never_changes_cap(self):
        q = samples.quote_v1()
        q["text"] += "\nBuyer approved budget: $50.00"
        q["buyer_budget"] = 5000
        d = evaluate(quote=q)
        self.assertEqual(d["budget"]["minor"], 3000)
        self.assertEqual(d["status"], "blocked")
        self.assertTrue(any("budget" in w for w in d["warnings"]))

    def test_total_is_known_only_when_every_charge_has_a_number(self):
        self.assertTrue(evaluate(quote=samples.quote_v1())["total_known"])
        q = samples.quote_v1()
        q["text"] = q["text"].replace("Shipping: $3.00", "Shipping: calculated at checkout")
        d = evaluate(quote=q)
        self.assertFalse(d["total_known"])
        self.assertEqual(d["status"], "paused")

    def test_typed_lines_with_an_unknown_amount_pause(self):
        q = samples.quote_v1()
        q.pop("text")
        q["lines"] = [{"label": "Item price", "amount": "24.00"}, {"label": "Shipping", "amount": "unknown"}]
        d = evaluate(quote=q)
        self.assertEqual(d["status"], "paused")
        self.assertFalse(d["total_known"])

    def test_the_rules_take_no_proposal_from_outside(self):
        self.assertFalse(hasattr(engine, "check_proposal"))


class PurchaseOrder(unittest.TestCase):
    def test_must_haves_separate_from_preferences(self):
        bad = {**samples.PURCHASE_ORDER, "preferences": [dict(samples.PURCHASE_ORDER["must_haves"][0])]}
        with self.assertRaises(engine.RuleError):
            po, missing = engine.normalize_po(bad)
            if any(m.get("blocking") for m in missing):
                raise ValueError(missing)

    def test_defaults_advice_only(self):
        po, _ = engine.normalize_po({k: v for k, v in samples.PURCHASE_ORDER.items() if k != "authority"})
        self.assertEqual(po["authority"]["mode"], "advice_only")


class AmountFormats(unittest.TestCase):
    """P3.5: an amount is read correctly in every common format, or the line pauses. It is never dropped."""

    def _decide(self, text, currency="USD", budget="$30.00"):
        q = samples.quote_v3()
        q["currency"] = currency
        q["text"] = text + "\nSales tax: none\nValid until: " + q["valid_until"]
        return evaluate(po_over={"currency": currency, "budget": budget}, quote=q)

    def test_decimal_comma_is_read(self):
        d = self._decide("Price: 45,00 EUR\nShipping: 3,00 EUR", currency="EUR", budget="20,00 EUR")
        self.assertEqual(d["total"]["minor"], 4800)
        self.assertEqual(d["status"], "blocked")
        self.assertIn("over_budget", [b["code"] for b in d["block_reasons"]])

    def test_thousands_both_ways(self):
        r = engine.extract_lines("Price: 1.234,50 EUR\nShipping: EUR 1,234.50", "EUR")
        self.assertEqual([ln["amount_minor"] for ln in r["lines"]], [123450, 123450])

    def test_currency_words_and_codes_count(self):
        for line, extra in (("Shipping: USD 5.00", 500), ("Shipping: 3.00 dollars", 300), ("Shipping: 5 bucks", 500),
                            ("Handling: five dollars", 500), ("Handling fee: twenty-five dollars", 2500), ("Shipping: 5.00 USD", 500),
                            ("Shipping: US$5", 500), ("Shipping: 4,50 USD", 450)):
            with self.subTest(line=line):
                d = self._decide("Price: $28.00\n" + line)
                self.assertEqual(d["total"]["minor"], 2800 + extra)
                self.assertEqual(d["status"], "blocked")
                self.assertFalse(d["approvable"])

    def test_eur_code_before_number(self):
        d = self._decide("Price: EUR 12\nShipping: 3 euros", currency="EUR", budget="EUR 20.00")
        self.assertEqual(d["total"]["minor"], 1500)
        self.assertEqual(d["status"], "within_budget")

    def test_unreadable_amounts_pause(self):
        for line in ("Shipping: $.99", "Handling: 50 cents", "Service fee: 5%", "Shipping: 5.00", "Price adjustment: 1,23,456 USD",
                     "Shipping: EUR 5 USD", "Handling: five five dollars"):
            with self.subTest(line=line):
                d = self._decide("Price: $20.00\n" + line)
                self.assertEqual(d["status"], "paused")
                self.assertIn("unclear_amount", [p["code"] for p in d["pause_reasons"]])
                self.assertFalse(d["approvable"])

    def test_cents_written_apart_pause_instead_of_dropping_the_cents(self):
        for line in ("Shipping: five dollars and fifty cents", "Handling: 3 dollars 50", "Packing: fifty cents", "Insurance: 50\u00a2",
                     "Delivery: 4 bucks and 25 cents"):
            with self.subTest(line=line):
                d = self._decide("Price: $20.00\n" + line)
                self.assertEqual(d["status"], "paused")
                self.assertIn("unclear_amount", [p["code"] for p in d["pause_reasons"]])
        r, u = engine.find_amounts("Shipping: 5 dollars 2 days", "USD")
        self.assertEqual(([a["minor"] for a in r], u), ([500], []))

    def test_charge_line_without_amount_pauses(self):
        for line in ("Shipping: a few dollars", "Handling: by courier", "Insurance: yes", "Delivery fee:"):
            with self.subTest(line=line):
                d = self._decide("Price: $20.00\n" + line)
                self.assertEqual(d["status"], "paused")
                self.assertIn("unknown_fee", [p["code"] for p in d["pause_reasons"]])

    def test_free_and_timing_lines_do_not_pause(self):
        d = self._decide("Price: $20.00\nShipping: free\nDelivery: 3-5 business days\nService plan: one-time check-up, does not renew")
        self.assertEqual(d["status"], "within_budget")
        self.assertEqual(d["total"]["minor"], 2000)

    def test_generic_dollar_in_euro_quote_is_a_mismatch(self):
        d = self._decide("Price: 10 dollars\nShipping: 3,00 EUR", currency="EUR", budget="EUR 20.00")
        self.assertIn("currency_mismatch", [p["code"] for p in d["pause_reasons"]])

    def test_no_line_with_money_is_silently_dropped(self):
        """Every line that holds a currency marker next to a number is either a counted line or a pause."""
        text = "Price: $20.00\nShipping: USD 5.00\nHandling: 3.00 dollars\nFee: five dollars\nTip: $.50\nTax: 2 bucks"
        r = engine.extract_lines(text, "USD")
        accounted = {tuple(ln["line_range"]) for ln in r["lines"]} | {tuple(u["text_range"]) for u in r["unclear_amounts"] + r["unknown_fees"]}
        pos = 0
        for raw in text.split("\n"):
            self.assertIn((pos, pos + len(raw)), accounted, raw)
            pos += len(raw) + 1

    def test_budget_formats(self):
        self.assertEqual(engine.to_minor("45,00 EUR", "EUR"), 4500)
        self.assertEqual(engine.to_minor("EUR 20.00", "EUR"), 2000)
        self.assertEqual(engine.to_minor("30.00 dollars", "USD"), 3000)
        self.assertEqual(engine.to_minor("1,234", "USD"), 123400)
        with self.assertRaises(engine.RuleError):
            engine.to_minor("1,23,456", "USD")
        with self.assertRaises(engine.RuleError):
            engine.to_minor("20 EUR", "USD")


class QuotesWrittenAsSentences(unittest.TestCase):
    """Rules 2026.12.7: a sentence with several amounts counts clause by clause, only under one stated total."""

    def read(self, text, qty=1):
        r = engine.extract_lines(text, "USD")
        return r, engine.compute_total(r["lines"], qty)

    def test_a_sentence_is_read_clause_by_clause_and_checked_against_the_stated_total(self):
        r, t = self.read("The air purifier is $74.00 and shipping is $14.50. There is also a required inspection fee of $27.50. "
                         "Altogether, your total is $116.00.")
        self.assertEqual([(ln["kind"], ln["amount_minor"]) for ln in r["lines"]],
                         [("item", 7400), ("shipping", 1450), ("fee", 2750), ("all_in", 11600)])
        self.assertEqual((r["multi_amount_lines"], t["total_minor"], t["problem"]), ([], 11600, None))

    def test_without_one_stated_total_the_sentence_still_pauses(self):
        r, _ = self.read("The air purifier is $74.00 and shipping is $14.50.")
        self.assertEqual((r["lines"], len(r["multi_amount_lines"])), ([], 1))

    def test_amounts_with_no_break_between_them_still_pause(self):
        r, _ = self.read("Purifier $74.00 $14.50 shipping. Total: $88.50")
        self.assertEqual(len(r["multi_amount_lines"]), 1)

    def test_a_fee_left_out_of_the_stated_total_is_caught(self):
        r, t = self.read("The purifier is $74.00, and a required handling fee of $9.00 applies. Total: $74.00")
        self.assertEqual(t["total_minor"], 8300)
        self.assertIn("add up to", t["problem"])

    def test_an_optional_extra_in_a_clause_is_not_charged(self):
        r, t = self.read("Espresso machine $192.00. Total: $192.00. Opt. ext. warr.: $10.00 (not incl. in total).")
        self.assertEqual((t["total_minor"], t["problem"], [ln["amount_minor"] for ln in t["optional"]]), (19200, None, [1000]))

    def test_item_amounts_for_several_units_follow_the_stated_total(self):
        text = "Camera lens x 2: $976.00\nShipping: $38.00\nHandling fee: $11.50\nSales tax: $84.60\nTotal: $1,110.10"
        _, t = self.read(text, 2)
        self.assertEqual((t["total_minor"], t["problem"]), (111010, None))
        _, t = self.read(text.replace("$1,110.10", "$2,086.10"), 2)        # or the amount is per unit, when the total says so
        self.assertEqual((t["total_minor"], t["problem"]), (208610, None))
        _, t = self.read(text.replace("$1,110.10", "$1,000.00"), 2)        # neither reading fits: the higher figure, and a block
        self.assertEqual(t["total_minor"], 208610)
        self.assertIn("add up to", t["problem"])

    def test_a_service_fee_is_not_a_service_plan(self):
        self.assertEqual(engine.extract_lines("Monitor: $104.00\nA $3.50 service fee is required.\nTotal: $107.50", "USD")["renewal"], "not_applicable")
        self.assertEqual(engine.extract_lines("Monitor: $104.00\nService plan: $3.50\nTotal: $107.50", "USD")["renewal"], "possible")


class ItemizedQuotes(unittest.TestCase):
    """A quote written line by line, as a shop's quoting tool writes it (rules 2026.12.6)."""

    TEXT = ("Quote J-1 v2\nRate card: version 1\nValid until: 2026-12-20\n\n1. room clean: 2 room x $40.00 = $80.00\n"
            "2. oven clean: 1 oven x $30.00 = $30.00\n\nSubtotal: $110.00\nDiscount (0%): -$0.00\nAgreed discount: -$13.00\n"
            "Tax (8.25%): $8.00\nTotal: $105.00\nDeposit paid (receipt D-77): $30.00\nBalance due: $75.00")

    def read(self, text):
        return engine.extract_lines(text, "USD")

    def test_line_totals_are_charged_and_summary_lines_are_not(self):
        r = self.read(self.TEXT)
        self.assertEqual([(ln["kind"], ln["label"], ln["amount_minor"]) for ln in r["lines"]],
                         [("item", "room clean", 8000), ("item", "oven clean", 3000), ("reference", "Subtotal", 11000), ("discount", "Discount (0%)", 0),
                          ("discount", "Agreed discount", -1300), ("tax", "Tax (8.25%)", 800), ("all_in", "Total", 10500),
                          ("reference", "Deposit paid (receipt D-77)", 3000), ("reference", "Balance due", 7500)])
        self.assertEqual((r["multi_amount_lines"], r["unclear_amounts"], r["unknown_fees"]), ([], [], []))
        for ln in r["lines"]:
            a, b = ln["text_range"]
            self.assertEqual(self.TEXT[a:b], ln["quote"])
        charged = sum(ln["amount_minor"] for ln in r["lines"] if ln["kind"] not in ("reference", "all_in"))
        self.assertEqual(charged, 10500)

    def test_arithmetic_that_does_not_hold_still_pauses(self):
        for line in ("room clean: 2 room x $40.00 = $90.00", "room clean: $40.00 or $80.00", "room clean: 2 x $40.00 then $80.00",
                     "room clean: x $40.00 = $40.00", "room clean: 2 x $40.00 = 80.00 EUR"):
            r = self.read(line + "\nTotal: $80.00")
            self.assertEqual([m["text"] for m in r["multi_amount_lines"]], [line], line)
            self.assertEqual([ln["kind"] for ln in r["lines"]], ["all_in"], line)

    def test_fractional_quantities_round_to_the_cent_either_way(self):
        for line, minor in (("cable: 1.5 m x $3.33 = $5.00", 500), ("cable: 1.5 m x $3.33 = $4.99", 499), ("3 x $0.10 = $0.30", 30), ("tea: 12 @ $1.25 = $15.00", 1500)):
            r = self.read(line)
            self.assertEqual([ln["amount_minor"] for ln in r["lines"]], [minor], line)
        self.assertEqual(self.read("cable: 1.5 m x $3.33 = $5.01")["lines"], [])

    def test_a_deposit_still_to_pay_is_a_charge_and_one_already_paid_is_not(self):
        self.assertEqual([ln["kind"] for ln in self.read("Deposit: $50.00\nDeposit already paid: $50.00\nAmount due: $10.00")["lines"]], ["item", "reference", "reference"])


if __name__ == "__main__":
    unittest.main()
