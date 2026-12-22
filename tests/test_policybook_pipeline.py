"""Reading a policy text, the checks on every proposal, values typed by hand, date rules, the record validator and schema.org."""
from __future__ import annotations

import copy
import unittest

import fixture_store as fx
from counter.core.policy_schema import FIELD_GROUPS
from counter.policybook import engine, extract, pipeline, values


def record(entry=None, **more):
    return pipeline.make_record({**(entry or fx.ENTRY), **more}, "corner", "2026-12-13T12:00:00Z")


def dated(**rw):
    """A minimal record with a return window, for the date rules."""
    v = {"days": 45, "start_event": "purchase", "first_day_counts": None, "day_type": "calendar", "final_action": "request", **rw}
    r = record({"name": "x", "effective_date": "2026-01-01"}, fields={"return_window": {"status": "stated", "value": v}})
    return r


class Reading(unittest.TestCase):
    def test_unfamiliar_sentence_is_handed_over_not_dropped(self):
        f = extract.read_page("## Returns\nWe accept returns of unworn goods up to six weeks after you buy them, receipt in hand.\n")["fields"]
        self.assertEqual(f["return_window"]["status"], "needs_reading")

    def test_ordinary_wordings_are_never_reported_as_not_found(self):
        """The reader knows few sentences. One it does not know must still reach the buyer under the right value."""
        for group, sents in {
            "return_window": ["You have 30 days from the date you received your order to send unworn items back for a full refund.",
                              "Our return period is two weeks.", "Bring it back within sixty days with the receipt."],
            "category_exceptions": ["Electronics have a 14-day return period.", "Unopened software may be exchanged.", "Mattresses come with a 100-night trial."],
            "holiday_extension": ["Purchases made between November 1 and December 31 may be returned through January 31."],
            "membership_extension": ["Gold members get an additional 30 days.", "Rewards customers have longer."],
            "non_returnable": ["Sale items are final sale.", "Swimwear is non-refundable.", "All clearance sales are final."],
            "price_adjustment": ["If the price drops within 7 days, contact us for a one-time adjustment.", "We'll match competitors' advertised prices."],
            "refund_method": ["Refunds are issued to your card in 5-7 business days.", "You will be credited to the original form of payment."],
            "return_fees": ["Shipping costs for returns are deducted from your refund ($7.95).", "Use the prepaid label in the box.", "Returns are free."],
            "warranty": ["All products include the manufacturer's one-year limited warranty."],
        }.items():
            for sent in sents:
                with self.subTest(group=group, sentence=sent):
                    f = pipeline.propose(sent)["fields"][group]
                    self.assertEqual((f["status"], f["value"]), ("needs_reading", None))
                    self.assertIn(sent, [e["quote"] for e in f["evidence"]])

    def test_not_stated_is_not_not_offered(self):
        self.assertEqual(pipeline.propose(fx.ENTRY["text"])["fields"]["holiday_extension"]["status"], "not_stated")
        self.assertEqual(pipeline.propose("")["fields"]["holiday_extension"]["status"], "not_entered")

    def test_wrong_number_invented_quote_and_dropped_conflict_do_not_pass(self):
        text = fx.ENTRY["text"]
        for spoil in (lambda f: f["return_window"]["value"].update(days=37), lambda f: f["return_window"].update(quotes=["Returns are always fine."]),
                      lambda f: f.update(holiday_extension={"status": "explicitly_not_offered", "value": None, "quotes": []})):
            prop = copy.deepcopy(extract.read_page(text))
            spoil(prop["fields"])
            fields, _ = pipeline.checked_fields(prop, text)
            bad = [g for g in FIELD_GROUPS if fields[g]["status"] == "needs_reading" and g != "category_exceptions"]
            self.assertEqual(len(bad), 1)
            self.assertIsNone(fields[bad[0]]["value"])
            self.assertTrue(fields[bad[0]]["reasons"])

    def test_two_passages_that_disagree_give_no_value(self):
        f = pipeline.propose(fx.ENTRY["text"] + "\nPrice adjustments are not available.\n")["fields"]["price_adjustment"]
        self.assertEqual((f["status"], f["value"], len(f["evidence"])), ("conflicting", None, 2))

    def test_a_made_up_effective_date_is_refused(self):
        eff = extract.verify_effective({"effective_from": "2026-12-01", "basis": "page_text", "quote": None}, "Most items can be returned.")["effective"]
        self.assertEqual((eff["effective_from"], eff["basis"]), (None, "unknown"))

    def test_exclusions_final_action_and_categories(self):
        f = extract.read_page("Electronics must be shipped back within 15 days of delivery, excluding gaming consoles and drones.\n"
                              "Final sale items include swimwear and earrings.\nFinal sale items cannot be returned.\n")["fields"]
        e = f["category_exceptions"]["value"][0]
        self.assertEqual((e["category"], e["days"], e["exclusions"], e["final_action"]), ("electronics", 15, ["gaming consoles", "drones"], "ship"))
        self.assertEqual(f["non_returnable"]["value"][0]["categories"], ["swimwear", "earrings"])


class TypedValues(unittest.TestCase):
    GOOD = {
        "return_window": {"days": 30}, "category_exceptions": fx.EXCEPTION["value"],
        "holiday_extension": {"purchase_from": "11-20", "purchase_to": "01-02", "fixed_deadline": "01-31"},
        "membership_extension": [{"tier": "Plus", "extra_days": 15}], "non_returnable": [{"label": "Gift cards", "exceptions": ["defective"]}],
        "price_adjustment": {"window_days": 14, "compared_against": "own_price_same_item"}, "refund_method": {"methods": ["store_credit"]},
        "return_fees": {"mail_fee": {"minor": 695, "currency": "USD"}}, "warranty": {"responsible": "manufacturer"},
    }
    BAD = {
        "return_window": [{"days": -1}, {"days": True}, {"days": 30, "start_event": "birthday"}, {"days": 30, "extra": 1}, {}, 30],
        "category_exceptions": [[], [{"category": ""}], [{"category": "x"}]], "holiday_extension": [{"purchase_from": "13-40", "purchase_to": "01-02", "fixed_deadline": "01-31"}],
        "membership_extension": [[{"tier": "Plus"}], [{"tier": "Plus", "extra_days": 1, "total_days": 2}]], "non_returnable": [[{"label": " "}]],
        "price_adjustment": [{"window_days": 14}], "refund_method": [{}, {"methods": ["cash under the table"]}],
        "return_fees": [{}, {"mail_shipping": "free", "mail_fee": {"minor": 5, "currency": "USD"}}, {"mail_fee": {"minor": 1.5, "currency": "USD"}}],
        "warranty": [{}, {"responsible": "nobody"}],
    }

    def test_every_group_accepts_a_plain_value_and_a_record_with_them_is_valid(self):
        self.assertEqual(set(self.GOOD), set(pipeline.ENTRIES))
        r = record({"name": "x", "effective_date": "2026-01-01"}, fields={g: {"status": "stated", "value": v} for g, v in self.GOOD.items()})
        self.assertEqual(engine.validate_record(r), [])
        for g in pipeline.ENTRIES:
            f = engine.field_view(r, g)
            self.assertEqual(f["source_text"], "entered by you")
            self.assertNotIn("None", f["summary"], g)
            self.assertEqual(values.check_value(g, f["value"]), f["value"], "a saved value can be edited and saved again")

    def test_wrong_details_are_named(self):
        for g, bads in self.BAD.items():
            for bad in bads:
                with self.subTest(group=g, value=bad), self.assertRaises(ValueError) as cm:
                    values.check_value(g, bad)
                self.assertIn(g, str(cm.exception))

    def test_typing_what_the_text_says_keeps_the_quote(self):
        reading = record()["fields"]["return_window"]
        self.assertEqual(record(fields={"return_window": {"status": "stated", "value": reading["value"]}})["fields"]["return_window"]["source"], "text")


class Dates(unittest.TestCase):
    def test_unknown_day_one_gives_the_earlier_deadline(self):
        w = engine.window_end(dated(), {"purchase_date": "2026-12-06"})
        self.assertEqual((w["date"], w["certainty"]), ("2027-01-19", "conservative"))
        self.assertEqual(engine.window_end(dated(first_day_counts=True), {"purchase_date": "2026-12-06"})["date"], "2027-01-19")
        self.assertEqual(engine.window_end(dated(first_day_counts=False), {"purchase_date": "2026-12-06"})["date"], "2027-01-20")

    def test_holiday_across_new_year(self):
        r = dated(days=30, first_day_counts=True)
        r["fields"]["holiday_extension"] = {"status": "stated", "evidence": [], "value": {
            "purchase_from": "11-20", "purchase_to": "01-02", "fixed_deadline": "01-31", "combine": "later_of"}}
        got = {d: engine.window_end(r, {"purchase_date": d})["date"] for d in ("2026-12-28", "2027-01-01", "2027-01-10", "2026-01-01")}
        self.assertEqual(got, {"2026-12-28": "2027-01-31", "2027-01-01": "2027-01-31", "2027-01-10": "2027-02-08", "2026-01-01": "2026-01-31"})

    def test_exclusions_and_non_returnable_categories(self):
        r = dated(days=30, first_day_counts=True)
        r["fields"]["category_exceptions"] = {"status": "stated", "evidence": [], "value": [
            {"category": "electronics", "days": 15, "start_event": "purchase", "exclusions": ["drones"], "final_action": None}]}
        r["fields"]["non_returnable"] = {"status": "stated", "evidence": [], "value": [
            {"label": "final sale", "categories": ["swimwear"], "condition": None, "exceptions": []}]}
        order = {"purchase_date": "2026-12-01", "category": "electronics"}
        self.assertEqual(engine.window_end(r, order)["date"], "2026-12-15")
        self.assertEqual(engine.window_end(r, dict(order, tags=["drones"]))["date"], "2026-12-30")
        self.assertFalse(engine.window_end(r, {"purchase_date": "2026-12-01", "category": "swimwear"})["returnable"])

    def test_an_unread_exception_gives_no_date_for_a_named_item(self):
        r = record()
        self.assertEqual(r["fields"]["category_exceptions"]["status"], "needs_reading")
        order = {"delivery_date": "2026-12-01"}
        self.assertIsNone(engine.window_end(r, dict(order, category="electronics"))["date"])
        self.assertEqual(engine.window_end(r, order)["certainty"], "conservative")

    def test_no_window_gives_no_date(self):
        r = record({"name": "x"}, fields={"warranty": {"status": "stated", "value": {"responsible": "manufacturer"}}})
        self.assertIsNone(engine.window_end(r, {"purchase_date": "2026-12-01"})["date"])

    def test_an_order_without_a_known_window_is_not_called_unaffected(self):
        a = record({"name": "x", "effective_date": "2026-01-01"}, fields={"warranty": {"status": "stated", "value": {"responsible": "manufacturer"}}})
        b = {**dated(), "effective_from": "2026-06-01", "version": "2026-06-01"}
        out = engine.affected(a, b, [{"order_id": "o", "purchase_date": "2026-07-01"}])["orders"][0]
        self.assertIsNone(out["affected"])


class Validator(unittest.TestCase):
    def test_a_saved_record_passes_and_altered_ones_do_not(self):
        good = record(fields={"category_exceptions": fx.EXCEPTION})
        self.assertEqual(engine.validate_record(good), [])
        rw = lambda r: r["fields"]["return_window"]  # noqa: E731
        changes = {"no quote": lambda r: rw(r).update(evidence=[]), "another number": lambda r: rw(r)["value"].update(days=999),
                   "another quote": lambda r: rw(r)["evidence"][0].update(quote="Returns accepted forever."),
                   "another date": lambda r: r.update(effective_from="2026-12-13"), "another text": lambda r: r.update(snapshot_text=r["snapshot_text"] + " "),
                   "warranty among the return fields": lambda r: r["fields"].update(warranty=r["warranty"]),
                   "a typed value called quoted": lambda r: r["fields"]["category_exceptions"].update(source="text")}
        for name, change in changes.items():
            bad = copy.deepcopy(good)
            change(bad)
            with self.subTest(change=name):
                self.assertTrue(engine.validate_record(bad))


class SchemaOrg(unittest.TestCase):
    def test_categories_and_every_season(self):
        r = record({"name": "x", "effective_date": "2026-01-01", "url": "https://x.example/r"}, fields={
            "return_window": {"status": "stated", "value": {"days": 30, "start_event": "delivery"}}, "category_exceptions": fx.EXCEPTION,
            "non_returnable": {"status": "stated", "value": [{"label": "gift cards"}]},
            "holiday_extension": {"status": "stated", "value": {"purchase_from": "11-20", "purchase_to": "01-02", "fixed_deadline": "01-31", "combine": "later_of"}}})
        r["effective_to"] = "2027-12-31"
        doc = engine.to_schema_org(r)
        kinds = {n["additionalProperty"][0]["value"]: n["returnPolicyCategory"].rsplit("/", 1)[1] for n in doc["x-policybook-category-policies"]}
        self.assertEqual(kinds, {"opened items": "MerchantReturnFiniteReturnWindow", "gift cards": "MerchantReturnNotPermitted"})
        self.assertEqual([o["startDate"] for o in doc["returnPolicySeasonalOverride"]], ["2025-11-20", "2026-11-20", "2027-11-20"])


if __name__ == "__main__":
    unittest.main()
