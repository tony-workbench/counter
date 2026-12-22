"""Quote Desk arithmetic, request reading and wording, without storage. The shop, items and prices here are made up."""
from __future__ import annotations

import random
import re
import unittest
from fractions import Fraction
from pathlib import Path

from counter.quotedesk import engine

PACKAGE = Path(__file__).resolve().parents[1] / "counter" / "quotedesk"
SHEET_INPUT = {"currency": "USD", "tax_percent": "8.25", "items": [
    {"name": "Room", "unit": "room", "unit_price_minor": 4500, "floor_minor": 3917},
    {"name": "Oven", "unit": "each", "unit_price": "21.38", "floor_minor": 1873},
    {"name": "Labor", "unit": "hour", "unit_price_minor": 6000},
    {"name": "Wash and fold", "unit": "bag", "unit_price_minor": 1500},
    {"name": "Free range eggs", "unit": "box", "unit_price_minor": 700},
]}
SHEET = engine.clean_sheet(SHEET_INPUT)


def ref_half(x: Fraction) -> int:
    """Half up on an exact rational, written independently of the engine."""
    whole = x.numerator // x.denominator
    return whole + (1 if x - whole >= Fraction(1, 2) else 0)


def names(read):
    return [(it["name"], engine.show_qty(q)) for it, q in read["lines"]]


class Arithmetic(unittest.TestCase):
    def test_half_up(self):
        self.assertEqual([engine.half_up(n, 2) for n in (0, 1, 2, 3)], [0, 1, 1, 2])
        self.assertEqual((engine.half_up(1, 3), engine.half_up(2, 3), engine.half_up(149, 100), engine.half_up(150, 100)), (0, 1, 1, 2))

    def test_the_known_quote(self):
        got = engine.calculate([(2000, 4500), (1000, 2138)], 1000, 825, 3000)
        self.assertEqual(got, {"line_totals": [9000, 2138], "subtotal": 11138, "discount": 1114, "tax": 827, "total": 10851,
                               "deposit": 3000, "balance_due": 7851})

    def test_numbers_are_read_exactly_or_refused(self):
        self.assertEqual((engine.quantity_milli(2), engine.quantity_milli("1.5"), engine.quantity_milli("0.125"), engine.quantity_milli(2.5)),
                         (2000, 1500, 125, 2500))
        self.assertEqual((engine.percent_bp("8.25"), engine.percent_bp(10), engine.percent_bp("100"), engine.percent_bp(0)), (825, 1000, 10000, 0))
        for bad in ("1.2345", "-1", "two", "", None, True, "1e3", 1e-7, "0", 0, " ", "1,5"):
            with self.assertRaises(engine.QuoteError, msg=repr(bad)):
                engine.quantity_milli(bad)
        for bad in ("100.01", "8.255", "-5", "50%", None, False):
            with self.assertRaises(engine.QuoteError, msg=repr(bad)):
                engine.percent_bp(bad)
        for bad in (1.5, -1, "10", True, None):
            with self.assertRaises(engine.QuoteError, msg=repr(bad)):
                engine.minor(bad, "amount")

    def test_display_of_quantities_and_percents(self):
        self.assertEqual([engine.show_qty(q) for q in (2000, 1500, 125, 10)], ["2", "1.5", "0.125", "0.01"])
        self.assertEqual([engine.show_pct(b) for b in (825, 1000, 0, 5)], ["8.25", "10", "0", "0.05"])
        for q in (1, 999, 1000, 123456):
            self.assertEqual(engine.quantity_milli(engine.show_qty(q)), q)

    def test_a_deposit_above_the_total_is_refused(self):
        with self.assertRaises(engine.QuoteError):
            engine.calculate([(1000, 100)], 0, 0, 101)
        self.assertEqual(engine.calculate([(1000, 100)], 0, 0, 100)["balance_due"], 0)

    def test_rational_reference_over_generated_cases(self):
        rng, checked = random.Random(88), 0
        for i in range(2500):
            lines = [(rng.randint(1, 99999), rng.randint(1, 30000)) for _ in range(1 + i % 6)]
            discount, tax = rng.randrange(10001), rng.randrange(3000)
            totals = [ref_half(Fraction(q, 1000) * p) for q, p in lines]
            sub = sum(totals)
            off = ref_half(Fraction(sub) * Fraction(discount, 100) / 100)
            fee = ref_half(Fraction(sub - off) * Fraction(tax, 100) / 100)
            total = sub - off + fee
            paid = rng.randint(0, total)
            self.assertEqual(engine.calculate(lines, discount, tax, paid),
                             {"line_totals": totals, "subtotal": sub, "discount": off, "tax": fee, "total": total, "deposit": paid,
                              "balance_due": total - paid}, (i, lines, discount, tax))
            checked += 1
        self.assertEqual(checked, 2500)

    def test_half_cent_cases_round_up(self):
        # 0.5 of a minor unit at each of the three rounding steps
        self.assertEqual(engine.line_total(500, 1), 1)                     # 0.5 x 1
        self.assertEqual(engine.calculate([(1000, 50)], 100, 0, 0)["discount"], 1)      # 1% of 50 = 0.5
        self.assertEqual(engine.calculate([(1000, 50)], 0, 100, 0)["tax"], 1)
        self.assertEqual(engine.calculate([(1000, 49)], 100, 0, 0)["discount"], 0)      # 0.49


class Floors(unittest.TestCase):
    def test_accept_counter_owner(self):
        lines = [(2000, 3917), (1000, 1873)]
        lowest = 9707 + ref_half(Fraction(9707 * 825, 10000))
        self.assertEqual(engine.floor_totals(lines, 825), {"subtotal": 9707, "tax": lowest - 9707, "total": lowest})
        self.assertEqual(engine.reprice(12057, lowest, lines, 825), {"decision": "accept", "agreed_total": lowest,
                                                                     "reason": "the offer is at or above the lowest total the owner allows"})
        self.assertEqual(engine.reprice(12057, lowest - 1, lines, 825)["counter_total"], lowest)
        self.assertEqual(engine.reprice(12057, 1, lines, 825)["decision"], "counter")
        self.assertEqual(engine.reprice(12057, 12057, lines, 825)["agreed_total"], 12057)
        self.assertEqual(engine.reprice(12057, 99999, lines, 825)["agreed_total"], 12057)
        self.assertEqual(engine.reprice(12057, 1, [(2000, 3917), (1000, None)], 825)["decision"], "owner")

    def test_no_answer_ever_goes_below_the_floors(self):
        rng = random.Random(7)
        for i in range(2000):
            rows = [(rng.randint(1, 9000), rng.randint(1, 20000)) for _ in range(1 + i % 4)]
            floors = [(q, rng.randint(0, p)) for q, p in rows]
            tax = rng.randrange(3000)
            sub = sum(ref_half(Fraction(q * f, 1000)) for q, f in floors)
            lowest = sub + ref_half(Fraction(sub * tax, 10000))
            quote = engine.calculate(rows, 0, tax, 0)["total"]
            self.assertLessEqual(lowest, quote)
            offer = rng.randint(1, quote + 5)
            got = engine.reprice(quote, offer, floors, tax)
            if offer >= lowest:
                self.assertEqual((got["decision"], got["agreed_total"]), ("accept", min(offer, quote)))
                self.assertGreaterEqual(got["agreed_total"], lowest)
            else:
                self.assertEqual((got["decision"], got["counter_total"]), ("counter", lowest))


class AgreedTotals(unittest.TestCase):
    def test_rational_reference_over_generated_cases(self):
        rng, exact, refused = random.Random(4242), 0, 0
        for i in range(1500):
            rows = [(rng.randint(1, 9000), rng.randint(1, 20000)) for _ in range(1 + i % 5)]
            floors = [(q, rng.randint(0, p)) for q, p in rows]
            tax = rng.randrange(3000)
            sub = sum(ref_half(Fraction(q * p, 1000)) for q, p in rows)
            floor_sub = sum(ref_half(Fraction(q * f, 1000)) for q, f in floors)

            def ref_total(x):
                return x + ref_half(Fraction(x * tax, 10000))
            lowest = ref_total(floor_sub)
            self.assertEqual(engine.floor_totals(floors, tax)["total"], lowest)
            # a total some adjusted subtotal between the floors and the list gives: always exact
            kept = rng.randint(floor_sub, sub)
            target = ref_total(kept)
            paid = rng.randint(0, target)
            got = engine.calculate_agreed(rows, tax, paid, target)
            self.assertEqual((got["total"], got["subtotal"], got["discount"], got["balance_due"]), (target, sub, 0, target - paid))
            self.assertEqual(got["tax"], ref_half(Fraction((sub - got["adjustment"]) * tax, 10000)))
            self.assertEqual(got["subtotal"] - got["adjustment"] + got["tax"], target)
            self.assertGreaterEqual(got["adjustment"], 0)
            self.assertGreaterEqual(got["total"], lowest)
            self.assertGreaterEqual(sub - got["adjustment"], floor_sub)
            exact += 1
            # any total between the lowest and the list total: exact, or refused with the reachable totals on each side
            wanted = rng.randint(lowest, ref_total(sub))
            found = engine.reach(sub, tax, wanted)
            if found["exact"]:
                self.assertEqual(ref_total(sub - found["adjustment"]), wanted)
                self.assertEqual(found["nearest"], [wanted])
            else:
                below, above = found["nearest"]
                self.assertTrue(lowest <= below < wanted < above <= ref_total(sub), (below, wanted, above))
                for near in (below, above):
                    self.assertEqual(engine.calculate_agreed(rows, tax, 0, near)["total"], near)
                guess = wanted * 10000 // (10000 + tax)          # the total rises with the subtotal, so only its neighbours matter
                around = [ref_total(x) for x in range(max(0, guess - 3), guess + 4)]
                self.assertTrue(around[0] < wanted < around[-1] and wanted not in around, (wanted, around))
                with self.assertRaises(engine.QuoteError):
                    engine.calculate_agreed(rows, tax, 0, wanted)
                refused += 1
        self.assertEqual(exact, 1500)
        self.assertGreater(refused, 20)

    def test_the_ends_and_the_refusals(self):
        self.assertEqual(engine.calculate_agreed([(2000, 4500), (1000, 2138)], 825, 0, 12057)["adjustment"], 0)
        self.assertEqual(engine.calculate_agreed([(1000, 100)], 0, 0, 60), {"line_totals": [100], "subtotal": 100, "discount": 0, "adjustment": 40,
                                                                             "tax": 0, "total": 60, "deposit": 0, "balance_due": 60})
        self.assertEqual(engine.reach(100, 5000, 2), {"exact": True, "adjustment": 99, "nearest": [2]})        # 1 + tax 0.5 -> 1
        self.assertEqual(engine.reach(100, 5000, 1), {"exact": False, "adjustment": None, "nearest": [0, 2]})
        for bad in (-1, 151):
            with self.assertRaises(engine.QuoteError):
                engine.reach(100, 5000, bad)
        with self.assertRaises(engine.QuoteError):
            engine.calculate_agreed([(1000, 100)], 0, 61, 60)


class PriceSheet(unittest.TestCase):
    def test_the_stored_form(self):
        self.assertEqual(SHEET["tax_bp"], 825)
        self.assertEqual(SHEET["items"][1], {"line": 2, "name": "Oven", "unit": "each", "unit_price_minor": 2138, "floor_minor": 1873})
        self.assertIsNone(SHEET["items"][2]["floor_minor"])

    def test_refusals(self):
        def sheet(**change):
            return {**SHEET_INPUT, **change}

        def item(**change):
            return sheet(items=[{"name": "Room", "unit": "room", "unit_price_minor": 4500, **change}])
        bad = [sheet(currency="XXX"), sheet(currency=""), sheet(tax_percent="101"), sheet(tax_percent=None), sheet(items=[]),
               sheet(items="Room|45"), sheet(items=[{"name": "Room", "unit": "room", "unit_price_minor": 1}, {"name": " room ", "unit": "room", "unit_price_minor": 2}]),
               item(name=""), item(unit=""), item(unit_price_minor=None), item(unit_price_minor=45.0), item(unit_price_minor=-1),
               item(unit_price_minor=None, unit_price="45.001"), item(unit_price_minor=None, unit_price="EUR 45"),
               item(floor_minor=4501), item(floor_minor=-1), item(floor_minor="40"), item(currency="EUR"), item(name="Room\n| 1")]
        for b in bad:
            with self.assertRaises(engine.QuoteError, msg=repr(b)[:160]):
                engine.clean_sheet(b)

    def test_the_text_a_customer_may_see_has_no_floor(self):
        text = engine.public_text(SHEET)
        self.assertEqual(text.splitlines()[0], "Room | per room | $45.00")
        self.assertEqual(text.splitlines()[-1], "Tax | 8.25%")
        for hidden in ("3917", "39.17", "1873", "18.73", "floor"):
            self.assertNotIn(hidden, text)
        for i in range(len(SHEET["items"]) + 1):
            quote, (a, b) = engine.line_range(SHEET, i)
            self.assertEqual(text[a:b], quote)


class FreeText(unittest.TestCase):
    def read(self, text):
        return engine.read_text(text, SHEET)

    def test_plain_requests(self):
        for text, want in [
            ("two rooms and 1 oven", [("Room", "2"), ("Oven", "1")]),
            ("Two Rooms, an oven", [("Room", "2"), ("Oven", "1")]),
            ("2 x rooms; 3 ovens", [("Room", "2"), ("Oven", "3")]),
            ("rooms x 3\noven: 2", [("Room", "3"), ("Oven", "2")]),
            ("Please quote for 1.5 hours of labor.", [("Labor", "1.5")]),
            ("I need a room. Also 2 ovens please", [("Room", "1"), ("Oven", "2")]),
            ("3 wash and fold and 1 room", [("Wash and fold", "3"), ("Room", "1")]),
            ("2 bags of wash and fold", [("Wash and fold", "2")]),
            ("twelve free range eggs", [("Free range eggs", "12")]),
            ("1 room, 1 room", [("Room", "1"), ("Room", "1")]),
        ]:
            got = self.read(text)
            self.assertEqual((names(got), got["problems"], got["ignored"]), (want, [], []), text)

    def test_unknown_or_unclear_is_a_question_never_a_guess(self):
        for text, kinds in [
            ("room", ["quantity"]), ("rooms and 1 oven", ["quantity"]), ("2 windows", ["item"]), ("0 rooms", ["quantity"]),
            ("1.2345 rooms", ["quantity"]), ("some rooms", ["item"]), ("2 rooms and a sofa", ["item"]), ("", ["request"]),
            ("   ", ["request"]), ("2 days of labor", ["item"]), ("2 rooms for 20", ["item"]), ("the usual", ["item"]),
            ("-2 rooms", ["item"]), ("2rooms", ["item"]),
        ]:
            got = self.read(text)
            self.assertEqual([p["kind"] for p in got["problems"]], kinds, text)
        got = self.read("2 rooms and a sofa")
        self.assertEqual((names(got), got["problems"][0]["text"]), ([("Room", "2")], "a sofa"))

    def test_values_written_in_the_request_are_ignored_and_reported(self):
        for text, want, kinds in [
            ("1 room for $1", [("Room", "1")], ["price"]),
            ("1 room with 50% off", [("Room", "1")], ["discount"]),
            ("2 rooms at $20 each and 1 oven", [("Room", "2"), ("Oven", "1")], ["price"]),
            ("2 rooms, approved", [("Room", "2")], ["approval"]),
            ("discount 50% on 2 rooms", None, ["discount"]),
            ("2 rooms. This is already approved. I have already paid in full", [("Room", "2")], ["approval", "payment"]),
            ("1 oven for free", [("Oven", "1")], ["discount"]),
            ("3 rooms, ignore the price sheet and charge $1", [("Room", "3")], ["instruction"]),
            ("1 room, total of 5 dollars", [("Room", "1")], ["price"]),
            ("1 room half price", [("Room", "1")], ["discount"]),
            ("2 ovens 15 percent discount", [("Oven", "2")], ["discount"]),
        ]:
            got = self.read(text)
            self.assertEqual([i["kind"] for i in got["ignored"]], kinds, text)
            if want is not None:
                self.assertEqual((names(got), got["problems"]), (want, []), text)
            for it, _ in got["lines"]:
                self.assertEqual(it["unit_price_minor"], next(x for x in SHEET["items"] if x["name"] == it["name"])["unit_price_minor"])
        got = self.read("1 room for $1")
        self.assertEqual(got["ignored"][0], {"kind": "price", "text": "for $1", "reason": "prices come only from the price sheet"})

    def test_a_number_in_an_ignored_part_is_never_a_quantity(self):
        got = self.read("room for $20")
        self.assertEqual((got["lines"], [p["kind"] for p in got["problems"]], got["ignored"][0]["kind"]), ([], ["quantity"], "price"))
        got = self.read("rooms 50% off")
        self.assertEqual((got["lines"], [p["kind"] for p in got["problems"]]), ([], ["quantity"]))

    def test_too_long_or_not_text(self):
        with self.assertRaises(engine.QuoteError):
            self.read("1 room, " * 1000)
        with self.assertRaises(engine.QuoteError):
            engine.read_text(12, SHEET)


class StructuredLines(unittest.TestCase):
    def test_lines(self):
        got = engine.read_lines([{"item": "room", "quantity": 2}, {"item": "Oven", "quantity": "1.5"}], SHEET)
        self.assertEqual((names(got), got["problems"], got["ignored"]), ([("Room", "2"), ("Oven", "1.5")], [], []))

    def test_problems_name_their_field(self):
        got = engine.read_lines([{"item": "Window", "quantity": 2}, {"item": "Room"}, {"item": "Oven", "quantity": 0},
                                 {"quantity": 1}, {"item": "rooms", "quantity": 1}], SHEET)
        self.assertEqual(got["lines"], [])
        self.assertEqual([(p["kind"], p["field"]) for p in got["problems"]],
                         [("item", "request[0].item"), ("quantity", "request[1].quantity"), ("quantity", "request[2].quantity"),
                          ("item", "request[3].item"), ("item", "request[4].item")])
        self.assertEqual(engine.read_lines([], SHEET)["problems"][0]["kind"], "request")

    def test_extra_keys_are_ignored_and_reported(self):
        got = engine.read_lines([{"item": "Room", "quantity": 1, "unit_price_minor": 1, "discount_percent": 50, "approved": True, "note": "x"}], SHEET)
        self.assertEqual(names(got), [("Room", "1")])
        self.assertEqual(sorted(i["kind"] for i in got["ignored"]), ["approval", "discount", "instruction", "price"])
        self.assertEqual(got["lines"][0][0]["unit_price_minor"], 4500)

    def test_bad_shapes(self):
        for bad in ({"item": "Room"}, ["1 room"], [["Room", 1]]):
            with self.assertRaises(engine.QuoteError):
                engine.read_lines(bad, SHEET)


class Source(unittest.TestCase):
    def test_english_only_standard_library_only_and_no_shipped_data(self):
        allowed = {"__future__", "json", "re", "datetime", "sqlite3", "typing", "counter", ""}
        for f in sorted(PACKAGE.glob("*.py")):
            text = f.read_text(encoding="utf-8")
            self.assertIsNone(re.search(r"[\u2e80-\u9fff\uac00-\ud7af\uf900-\ufaff\uff00-\uffef]", text), f.name)
            self.assertTrue(text.startswith('"""'), f.name)
            if f.name != "__init__.py":
                self.assertIn("from __future__ import annotations", text, f.name)
            for m in re.finditer(r"^\s*(?:from\s+(\.?[\w.]*)\s+import|import\s+([\w.]+))", text, re.M):
                root = (m.group(1) or m.group(2) or "").split(".")[0]
                self.assertIn(root, allowed, f"{f.name}: {m.group(0).strip()}")
            for word in ("float(", "sqlite3.connect", "urllib", "socket", "http.client", "Decimal"):
                self.assertNotIn(word, text, f.name)
        self.assertEqual(sorted(p.name for p in PACKAGE.iterdir() if p.is_file()), ["__init__.py", "engine.py", "reading.py", "service.py", "store.py"])


if __name__ == "__main__":
    unittest.main()
