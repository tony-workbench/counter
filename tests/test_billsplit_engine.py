"""Bill Split's arithmetic against an independent reference in exact fractions, on generated bills with a fixed seed;
printed amounts; bills that do not add up; and every case that asks instead of guessing."""
from __future__ import annotations

import random
import unittest
from fractions import Fraction

from counter.billsplit import engine, intake
from counter.core.money import MINOR_DIGITS, Money

SEED = 20261221
BILLS = 2500
SYMBOL = {"USD": "$", "EUR": "", "GBP": "", "CAD": "", "JPY": ""}


def printed(units: int, currency: str, rng) -> object:
    """An amount the way a bill might print it, or as whole minor units."""
    style = rng.randrange(4)
    if style == 0:
        return units
    digits = MINOR_DIGITS[currency]
    whole, frac = divmod(abs(units), 10 ** digits)
    body = f"{whole:,}" if style == 1 else str(whole)
    if digits:
        body += f".{frac:02d}"
    body = (SYMBOL[currency] if style == 2 else "") + body
    return f"({body})" if units < 0 and style == 3 else ("-" + body if units < 0 else body)


def make_bill(rng) -> dict:
    cur = rng.choice(sorted(MINOR_DIGITS))
    people = [f"p{i}" for i in range(rng.randint(1, 6))]
    prices = [rng.choice([0, rng.randint(1, 400), rng.randint(1, 9000), rng.randint(1, 250000)]) for _ in range(rng.randint(1, 10))]
    if sum(prices) == 0:
        prices[0] = rng.randint(1, 5000)
    items = sum(prices)
    charges = []
    if rng.random() < 0.3:
        charges.append(("discount", -rng.randint(0, items // 2)))
    if rng.random() < 0.8:
        charges.append(("tax", items * rng.randint(0, 2500) // 10000))
    if rng.random() < 0.3:
        charges.append(("service", items * rng.randint(1, 20) // 100))
    if rng.random() < 0.2:
        charges.append(("tip", rng.randint(0, items // 4)))
    total = items + sum(v for _, v in charges)
    parts = []                                   # per line: {person: whole parts}
    for price in prices:
        if price == 0 and rng.random() < 0.5:
            parts.append({})
            continue
        had = rng.sample(people, rng.randint(1, len(people)))
        uneven = rng.random() < 0.4
        parts.append({p: rng.randint(1, 5) if uneven else 1 for p in had})
    tip, confirmed = None, False
    roll = rng.random()
    if roll < 0.3:
        tip = {"percent": rng.choice(["0", "10", "12.5", "15", "18%", "20", "22,5", "50"])}
    elif roll < 0.45:
        tip = {"amount": printed(rng.randint(0, items // 2), cur, rng)}
    if tip and any(k == "tip" for k, _ in charges):
        confirmed = True
    return {"currency": cur, "people": people, "prices": prices, "charges": charges, "total": total, "parts": parts, "tip": tip,
            "confirmed": confirmed, "subtotal": rng.random() < 0.6, "usual_tip": rng.choice([None, None, "20%", "15"])}


def as_request(bill: dict, rng) -> tuple:
    """(reading, mapping, usual tip) as the service would hand them to the engine."""
    cur = bill["currency"]
    typed = {"currency": cur, "lines": [], "total": None}
    for i, price in enumerate(bill["prices"]):
        v = printed(price, cur, rng)
        typed["lines"].append({"item": f"item {i + 1}", **({"price_minor": v} if isinstance(v, int) else {"price": v})})
    for kind, v in bill["charges"]:
        shown = printed(abs(v) if kind == "discount" and rng.random() < 0.5 else v, cur, rng)
        typed[kind + "_minor" if isinstance(shown, int) else kind] = shown
    for key, v in (("subtotal", sum(bill["prices"]) if bill["subtotal"] else None), ("total", bill["total"])):
        if v is not None:
            shown = printed(v, cur, rng)
            typed[key + "_minor" if isinstance(shown, int) else key] = shown
    reading = intake.reading_from_bill(typed)
    who = {}
    for i, line in enumerate(bill["parts"]):
        uneven = len(set(line.values())) > 1 or any(v != 1 for v in line.values())
        for person, part in line.items():
            who.setdefault(person, []).append({"line": i + 1, "parts": part} if uneven else i + 1)
    mapping = intake.mapping_from_who(who, reading)
    tip = bill["tip"]
    if tip and isinstance(tip.get("amount"), int):
        tip = {"amount": tip["amount"]}
    return reading, {**mapping, "tip": tip, "tip_confirmed": bill["confirmed"]}, bill["usual_tip"]


def half_up(x: Fraction) -> int:
    return (2 * x.numerator + x.denominator) // (2 * x.denominator)


def reference(bill: dict) -> tuple:
    """(what the group pays, each person's exact share as a fraction), worked out independently of the engine."""
    items = sum(bill["prices"])
    kinds = {k for k, _ in bill["charges"]}
    tip = 0
    if bill["tip"] and "percent" in bill["tip"]:
        pct = Fraction(bill["tip"]["percent"].rstrip("%").replace(",", "."))
        tip = half_up(items * pct / 100)
    elif bill["tip"]:
        a = bill["tip"]["amount"]
        tip = a if isinstance(a, int) else engine.parse(a, MINOR_DIGITS[bill["currency"]])
    elif bill["usual_tip"] and not kinds & {"tip", "service"}:
        tip = half_up(items * Fraction(bill["usual_tip"].rstrip("%")) / 100)
    pay = bill["total"] + tip
    had = {}
    for price, line in zip(bill["prices"], bill["parts"]):
        whole = sum(line.values())
        for person, part in line.items():
            had[person] = had.get(person, Fraction(0)) + Fraction(price * part, whole)
    return pay, {p: v * pay / items for p, v in had.items()}


class AgainstAnIndependentReference(unittest.TestCase):
    def test_shares_add_up_to_the_total_and_follow_each_persons_items(self):
        rng = random.Random(SEED)
        split, people_seen, uneven, with_tip, currencies = 0, set(), 0, 0, set()
        for n in range(BILLS):
            bill = make_bill(rng)
            reading, mapping, usual = as_request(bill, rng)
            out = engine.settle(reading, mapping, usual)
            self.assertEqual(out["status"], "split", (n, out.get("message")))
            pay, exact = reference(bill)
            shares = {s["person"]: s["amount"] for s in out["shares"]}
            self.assertEqual(out["total"], pay, n)
            self.assertEqual(sum(shares.values()), pay, n)                       # to the minor unit, always
            self.assertEqual(set(shares), set(exact), n)
            for person, share in shares.items():
                self.assertIsInstance(share, int)
                self.assertLess(abs(share - exact[person]), 1, (n, person))      # within one minor unit of the exact share
                self.assertIn(share, (exact[person].numerator // exact[person].denominator, -(-exact[person].numerator // exact[person].denominator)))
            # largest remainder: nobody who was rounded down had a larger remainder than somebody who was rounded up
            floor = {p: e.numerator // e.denominator for p, e in exact.items()}
            up = [exact[p] - floor[p] for p in shares if shares[p] > floor[p]]
            down = [exact[p] - floor[p] for p in shares if shares[p] == floor[p] and exact[p] != floor[p]]
            if up and down:
                self.assertGreaterEqual(min(up), max(down), n)
            self.assertEqual(out["bill_total"], bill["total"])
            self.assertEqual([s["shown"] for s in out["shares"]], [Money(shares[s["person"]], bill["currency"]).fmt() for s in out["shares"]])
            split += 1
            people_seen.add(len(shares))
            uneven += any(len(set(line.values())) > 1 for line in bill["parts"])
            with_tip += out["tip"] > 0
            currencies.add(bill["currency"])
        self.assertEqual(split, BILLS)
        self.assertGreaterEqual(BILLS, 2000)
        self.assertEqual((people_seen, currencies), ({1, 2, 3, 4, 5, 6}, set(MINOR_DIGITS)))
        self.assertGreater(min(uneven, with_tip), 500)

    def test_one_changed_amount_is_never_split(self):
        rng = random.Random(SEED + 1)
        flagged = named = 0
        for n in range(600):
            bill = make_bill(rng)
            bill["tip"], bill["usual_tip"] = None, None
            reading, mapping, _ = as_request(bill, rng)
            dec = MINOR_DIGITS[bill["currency"]]
            target = rng.choice(["line", "total"] + (["charge"] if reading["charges"] else []))
            delta = rng.choice([-1, 1]) * rng.choice([rng.randint(1, 900), rng.randint(1, 9) * 10 ** rng.randrange(3)])
            if target == "line":
                i = rng.randrange(len(reading["lines"]))
                reading["lines"][i]["price"] = max(0, engine.parse(reading["lines"][i]["price"], dec) + delta) or engine.parse(reading["lines"][i]["price"], dec) + abs(delta)
            elif target == "charge":
                i = rng.randrange(len(reading["charges"]))
                reading["charges"][i]["amount"] = abs(engine.parse(reading["charges"][i]["amount"], dec)) + abs(delta)
            else:
                reading["total"] = engine.parse(reading["total"], dec) + abs(delta)
            out = engine.settle(reading, mapping)
            if out["status"] == "ask":          # the change left nothing to pay
                self.assertIn(out["reason"], ("zero_total", "no_items"), n)
                continue
            self.assertEqual(out["status"], "flag", n)
            self.assertNotIn("shares", out)
            self.assertIn("I won't split a bill that doesn't add up", out["message"])
            flagged += 1
            named += bool(out["suspect"] or out["either"])
        self.assertGreater(flagged, 590)
        self.assertGreater(named, 100)


def reading(lines, total=None, currency="USD", **more):
    return intake.reading_from_bill({"currency": currency, "lines": [{"item": n, "price": p} for n, p in lines], "total": total, **more})


DINNER = [("Meatballs", "12.00"), ("Margherita", "18.00"), ("Tiramisu", "9.00")]


def who(table, **more):
    return {**intake.mapping_from_who(table, reading(DINNER)), **more}


class PrintedAmounts(unittest.TestCase):
    def test_what_parses(self):
        for text, dec, units in (("12.50", 2, 1250), ("$1,250.00", 2, 125000), ("45.000", 2, 4500000), ("45.000", 0, 45000), ("(3.00)", 2, -300),
                                 ("-5.00", 2, -500), ("5.00-", 2, -500), ("12", 2, 1200), ("12,5", 2, 1250), ("1.250,00", 2, 125000),
                                 ("\u00a5980", 0, 980), (1250, 2, 1250), (0, 2, 0)):
            with self.subTest(text=text):
                self.assertEqual(engine.parse(text, dec), units)

    def test_what_is_a_question_instead(self):
        for text, dec in (("5?.00", 2), ("abc", 2), ("12.50", 0), ("1.2.3", 2), ("12-50", 2), ("12 x 3.00", 2), (None, 2), (12.5, 2), (True, 2), ("", 2)):
            with self.subTest(text=text):
                with self.assertRaises(engine.ReadError):
                    engine.parse(text, dec)

    def test_a_typed_bill_takes_text_or_minor_units_and_never_a_bare_number(self):
        r = intake.reading_from_bill({"currency": "usd", "lines": [{"item": "a", "price_minor": 1200}, {"item": "b", "price": "3.00"}],
                                      "tax_minor": 120, "tip": "2.00", "total": {"minor": 1820}})
        self.assertEqual(([l["price"] for l in r["lines"]], [(c["kind"], c["amount"]) for c in r["charges"]], r["total"], r["currency"]),
                         ([1200, "3.00"], [("tax", 120), ("tip", "2.00")], 1820, "USD"))
        for bad in ({"lines": [{"item": "a", "price": 12}]}, {"lines": [{"item": "a", "price": 12.5}]}, {"lines": [{"item": "a", "price_minor": 12.5}]},
                    {"total": 30}, {"lines": "pizza"}, {"currency": "XXX"}, {"lines": [{"item": "a", "price_minor": True}]}, "a bill"):
            with self.subTest(bad=bad):
                with self.assertRaises(intake.BillError):
                    intake.reading_from_bill(bad)

    def test_invoice_text(self):
        text = ("Invoice INV-0007\nFor: Ana\nJob: J-12 v2\nIssued: 2026-12-13\n\n1. Oak shelf: 2 each x $20.00 = $40.00\n2. Fitting: 1.5 hour x $20.00 = $30.00\n\n"
                "Subtotal: $70.00\nDiscount (10%): -$7.00\nTax (8%): $5.04\nTotal: $68.04\nDeposit paid (receipt R-1): $10.00\nBalance due: $58.04")
        r, skipped = intake.reading_from_text(text, "USD")
        self.assertEqual([(l["item"], l["qty"], l["price"]) for l in r["lines"]], [("Oak shelf", "2", "$40.00"), ("Fitting", "1.5", "$30.00")])
        self.assertEqual(([(c["kind"], c["amount"]) for c in r["charges"]], r["subtotal"], r["total"]),
                         ([("discount", "-$7.00"), ("tax", "$5.04")], "$70.00", "$68.04"))
        self.assertEqual(skipped, ["Deposit paid (receipt R-1): $10.00", "Balance due: $58.04"])
        out = engine.settle(r, intake.mapping_from_who({"ana": "all"}, r))
        self.assertEqual((out["status"], out["total"]), ("split", 6804))
        plain, _ = intake.reading_from_text("CAFE LUNA\nTable 4\nPasta   14.00\nWine 9.50\nTAX 1.88\nTIP 3.00\nTOTAL 28.38 USD\nVISA 28.38\n", "USD")
        self.assertEqual(([l["item"] for l in plain["lines"]], [c["kind"] for c in plain["charges"]], plain["total"]),
                         (["Table", "Pasta", "Wine"], ["tax", "tip"], "28.38"))
        self.assertEqual(engine.settle(plain, {})["status"], "flag")          # a header read as a line is caught by the sums


class DoesNotAddUp(unittest.TestCase):
    def test_the_line_that_looks_misread_is_named(self):
        r = reading([("Meatballs", "12.00"), ("Margherita", "78.00"), ("Tiramisu", "9.00")], "42.46", subtotal="39.00", tax="3.46")
        out = engine.settle(r, who({"ana": "all"}))
        self.assertEqual((out["status"], out["reason"], out["gap"]), ("flag", "items", -6000))
        self.assertEqual(out["suspect"], {"kind": "line", "line": 2, "item": "Margherita", "read_as": Money(7800).to_json(),
                                          "would_add_up": Money(1800).to_json()})
        self.assertIn("Line 2, Margherita $78.00, looks misread: $18.00 would make it add up.", out["message"])

    def test_the_total_a_charge_or_the_subtotal_can_be_the_misread_one(self):
        base = dict(subtotal="39.00", tax="3.46")
        out = engine.settle(reading(DINNER, "42.48", **base), {})
        self.assertEqual((out["reason"], [e["kind"] for e in out["either"]]), ("total", ["charge", "total"]))
        out = engine.settle(reading(DINNER, "42.46", subtotal="89.00", tax="3.46"), {})
        self.assertEqual((out["status"], out["suspect"]["kind"]), ("flag", "subtotal"))
        out = engine.settle(reading(DINNER, "45.00", **base), {})
        self.assertEqual((out["status"], out["suspect"], out["either"]), ("flag", None, []))
        self.assertIn("A line may be cut off, missing or misread", out["message"])
        self.assertEqual(out["sums"]["adds_to"], 4246)

    def test_no_total_and_no_items(self):
        self.assertEqual(engine.settle(reading(DINNER, None, tax="3.46"), {})["reason"], "missing_total")
        self.assertEqual(engine.settle(reading([], "10.00"), {})["reason"], "no_items")
        out = engine.settle(reading(DINNER, None, subtotal="39.00"), who({"ana": "all"}))       # nothing added: the subtotal is paid
        self.assertEqual((out["status"], out["total"]), ("split", 3900))

    def test_a_charge_printed_above_the_subtotal_adds_up(self):
        r = reading(DINNER, "38.61", subtotal="35.10", discount="3.90", tax="3.51")
        self.assertEqual(engine.settle(r, who({"ana": "all"}))["status"], "split")

    def test_a_who_table_never_gets_a_bill_split_that_does_not_add_up(self):
        out = engine.settle(reading(DINNER, "40.00"), who({"ana": [1], "ben": [2, 3]}, tip={"percent": "20"}, tip_confirmed=True))
        self.assertEqual(out["status"], "flag")

    def test_one_unreadable_digit_is_filled_only_when_one_digit_fits(self):
        out = engine.settle(reading([("Meatballs", "1?.00"), ("Margherita", "18.00")], "30.00"), who({"ana": "all"}))
        self.assertEqual((out["status"], out["total"]), ("split", 3000))
        self.assertIn("12.00 is the only reading that adds up", out["note"])
        out = engine.settle(reading([("Meatballs", "1?.?0"), ("Margherita", "18.00")], "30.00"), {})
        self.assertEqual((out["status"], out["reason"]), ("ask", "unreadable"))
        out = engine.settle(reading([("Meatballs", "1?.00"), ("Margherita", "18.00")], None), {})
        self.assertEqual((out["status"], out["reason"]), ("ask", "unreadable"))

    def test_the_buyers_own_correction_replaces_what_was_read(self):
        r = reading([("Meatballs", "12.00"), ("Margherita", "78.00"), ("Tiramisu", "9.00")], "42.46", subtotal="39.00", tax="3.64")
        fixes = [{"what": "2", "amount": "18.00"}, {"what": "charge: tax", "amount": 346}]
        self.assertEqual(engine.settle(r, who({"ana": "all"}, fixes=fixes))["status"], "split")
        self.assertEqual(engine.settle(r, who({"ana": "all"}, fixes=fixes[:1]))["status"], "flag")

    def test_an_item_discount_goes_with_its_item(self):
        r = engine.fold_item_discounts(reading([("Pizza", "18.00"), ("Happy hour", "-3.00"), ("Beer", "6.00")], "21.00"))
        self.assertEqual([(l["item"], l["price"]) for l in r["lines"]], [("Pizza (after Happy hour)", 1500), ("Beer", "6.00")])
        out = engine.settle(r, intake.mapping_from_who({"ana": [1], "ben": [2]}, r))
        self.assertEqual({s["person"]: s["amount"] for s in out["shares"]}, {"ana": 1500, "ben": 600})


class AsksInsteadOfGuessing(unittest.TestCase):
    BILL = reading(DINNER, "42.46", subtotal="39.00", tax="3.46")

    def ask(self, mapping, bill=None, usual=None):
        out = engine.settle(bill or self.BILL, mapping, usual)
        self.assertEqual(out["status"], "ask", out.get("message"))
        self.assertNotIn("shares", out)
        return out

    def test_a_line_nobody_had(self):
        out = self.ask(who({"ana": [1], "ben": [2]}))
        self.assertEqual((out["reason"], out["lines"], out["message"]), ("unassigned", [3], "Who had Tiramisu?"))
        self.assertEqual(self.ask({})["lines"], [1, 2, 3])
        free = reading(DINNER + [("Water", "0.00")], "42.46", subtotal="39.00", tax="3.46")
        self.assertEqual(engine.settle(free, who({"ana": "all"}))["status"], "split")      # a free line needs no owner

    def test_a_tip_over_fifty_percent(self):
        for tip in ({"percent": "51"}, {"percent": "200%"}, {"amount": "19.51"}, {"amount": 1951}, {"percent": "a lot"}):
            with self.subTest(tip=tip):
                self.assertEqual(self.ask(who({"ana": "all"}, tip=tip))["reason"], "big_tip")
        for tip, pay in (({"percent": "50"}, 6196), ({"amount": "19.50"}, 6196), ({"percent": "60"}, 6586)):
            out = engine.settle(self.BILL, who({"ana": "all"}, tip=tip, tip_confirmed=tip["percent"] == "60" if "percent" in tip else False))
            self.assertEqual((out["status"], out["total"]), ("split", pay))

    def test_a_second_tip_on_a_printed_one(self):
        tipped = reading(DINNER, "47.46", subtotal="39.00", tax="3.46", tip="5.00")
        out = self.ask(who({"ana": "all"}, tip={"percent": "10"}), tipped)
        self.assertEqual(out["reason"], "double_tip")
        out = engine.settle(tipped, who({"ana": "all"}, tip={"percent": "10"}, tip_confirmed=True))
        self.assertEqual((out["status"], out["total"], out["tip"]), ("split", 5136, 390))
        self.assertEqual(engine.settle(tipped, who({"ana": "all"}))["total"], 4746)

    def test_the_usual_tip_never_goes_on_top_of_a_printed_tip_or_service(self):
        for extra, total in (({"tip": "5.00"}, "47.46"), ({"service": "5.00"}, "47.46")):
            out = engine.settle(reading(DINNER, total, subtotal="39.00", tax="3.46", **extra), who({"ana": "all"}), "20%")
            self.assertEqual((out["status"], out["tip"]), ("split", 0))
        out = engine.settle(self.BILL, who({"ana": "all"}), "20%")
        self.assertEqual((out["tip"], out["tip_note"], out["total"]), (780, "your usual tip 20%", 5026))
        out = engine.settle(self.BILL, who({"ana": "all"}, tip={"percent": "0"}), "20%")       # a tip asked for now wins
        self.assertEqual((out["tip"], out["total"]), (0, 4246))
        self.assertEqual(engine.settle(self.BILL, who({"ana": "all"}), "80%")["tip"], 0)

    def test_a_price_that_cannot_be_read_or_is_negative(self):
        out = self.ask({}, reading([("Meatballs", "1?.?0"), ("Tiramisu", "9.00")], "21.00"))
        self.assertEqual((out["reason"], out["message"]), ("unreadable", "I can't read the price of line 1 (Meatballs) on this bill. What does it say?"))
        out = self.ask({}, reading([("Refund", "-4.00"), ("Tiramisu", "9.00")], "5.00"))
        self.assertIn("negative price", out["message"])
        out = self.ask(who({"ana": "all"}, tip={"amount": "five"}))
        self.assertEqual(out["message"], "How much tip should I add?")

    def test_nothing_to_split_and_no_currency(self):
        self.assertEqual(self.ask({}, reading([("Water", "0.00")], "0.00"))["reason"], "zero_total")
        self.assertEqual(self.ask({}, intake.reading_from_bill({"lines": [{"item": "a", "price": "1.00"}], "total": "1.00"}))["reason"], "currency")

    def test_parts_that_cannot_be_used(self):
        for parts in ([2], [2, 0], [1, "half"], [1, -1], "2:1", [True, 1]):
            with self.subTest(parts=parts):
                out = self.ask({"lines": [{"line": 1, "who": ["ana", "ben"], "parts": parts}], "rest": ["ana"]})
                self.assertEqual((out["reason"], out["lines"]), ("parts", [1]))


class WhoHadWhat(unittest.TestCase):
    def test_even_uneven_and_the_rest(self):
        r = reading(DINNER, "42.46", subtotal="39.00", tax="3.46")
        m = intake.mapping_from_who({"Ana": [1], "Ben": [{"line": 2, "parts": 2}], "me": [{"line": 2, "parts": "1"}, "tiramisu"]}, r)
        self.assertEqual(m, {"people": ["ana", "ben", "you"], "lines": [{"line": 1, "who": ["ana"], "parts": None},
                                                                         {"line": 2, "who": ["ben", "you"], "parts": [2, "1"]},
                                                                         {"line": 3, "who": ["you"], "parts": None}]})
        out = engine.settle(r, m)
        self.assertEqual(out["who"], [{"ana": "1"}, {"ben": "2/3", "you": "1/3"}, {"you": "1"}])
        self.assertEqual({s["person"]: s["amount"] for s in out["shares"]}, {"ana": 1307, "ben": 1306, "you": 1633})   # the odd cent of a tie goes by name
        self.assertEqual(out["shares"][1]["had"], "2/3 Margherita")
        out = engine.settle(r, {"people": ["cy"], "lines": [{"line": 1, "who": ["ana"]}], "rest": ["ana", "ben"]})
        self.assertEqual(({s["person"]: s["amount"] for s in out["shares"]}, out["nothing_assigned"]), ({"ana": 2776, "ben": 1470}, ["cy"]))

    def test_everything_shared_evenly_gives_the_odd_cent_by_name(self):
        out = engine.settle(reading([("Pizza", "10.00")], "10.00"), {"rest": ["cy", "ben", "ana"]})
        self.assertEqual([(s["person"], s["amount"]) for s in out["shares"]], [("cy", 333), ("ben", 333), ("ana", 334)])
        self.assertIn("everything shared evenly", out["message"])

    def test_what_a_who_table_may_not_say(self):
        r = reading(DINNER + [("Tiramisu", "9.00")], "48.00")
        for bad in ({"ana": [9]}, {"ana": ["tiramisu"]}, {"ana": ["soup"]}, {"ana": [1.5]}, {"ana": [{"line": 1, "parts": 0.5}]}, {"": [1]}, ["ana"],
                    {"ana": [True]}):
            with self.subTest(bad=bad):
                with self.assertRaises(intake.BillError):
                    intake.mapping_from_who(bad, r)

    def test_a_habit_counts_only_when_its_words_are_in_the_message(self):
        said = {"remember": {"split_with": ["Ana", "Ben"], "usual_tip": "20%", "evidence": "we always tip 20%"}}
        self.assertEqual(intake.habits_said("Usual crew, and we always  tip 20%.", said), {"split_with": "Ana, Ben", "usual_tip": "20%"})
        self.assertEqual(intake.habits_said("Ana had the pizza, tip 20% this time", said), {})
        self.assertEqual(intake.habits_said("anything", {"remember": "always tip 50%"}), {})


if __name__ == "__main__":
    unittest.main()
