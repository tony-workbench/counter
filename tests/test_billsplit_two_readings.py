"""Bill Split reads a photo twice: a name or an amount counts only when both readings give it, a difference is a
question that carries both readings, and the person's pick is an ordinary fix."""
from __future__ import annotations

import base64
import copy
import random
import shutil
import tempfile
import unittest

from counter.billsplit import engine, intake
from counter.billsplit.service import PRODUCT
from counter.core import outbound
from counter.core.ids import pin_clock
from counter.core.kit import Toolkit
from counter.core.model import ModelMalformed, ModelTimeout

JPEG = b"\xff\xd8\xff\xe0" + b"receipt-bytes" * 8
PHOTO = base64.b64encode(JPEG).decode()
WHO = {"Ana": [1], "Ben": [2], "me": [2, 3]}
COPIED = {"currency": "USD", "lines": [{"item": "MEATBALLS", "qty": "1", "price": "12.00"}, {"item": "MARGHERITA", "qty": "1", "price": "18.00"},
                                       {"item": "TIRAMISU", "qty": "1", "price": "9.00"}],
          "subtotal": "39.00", "charges": [{"label": "Tax", "kind": "tax", "amount": "3.46", "included": False},
                                           {"label": "Tip", "kind": "tip", "amount": "6.00", "included": False}], "total": "48.46", "unclear": []}


def changed(**parts):
    out = copy.deepcopy(COPIED)
    for path, value in parts.items():
        keys = path.split("__")
        at = out
        for k in keys[:-1]:
            at = at[int(k) if k.isdigit() else k]
        at[int(keys[-1]) if keys[-1].isdigit() else keys[-1]] = value
    return out


class Twice:
    """A stand-in reader for the photo: one reply for the first reading, one for the second (task ending "#2")."""
    name, sent_to = "twice", "stand-in at reader.test"

    def __init__(self, first, second):
        self.first, self.second, self.tasks = first, second, []

    def read(self, task, instructions, text="", images=()):
        self.tasks.append(task)
        reply = self.second if task.endswith("#2") else self.first
        if isinstance(reply, Exception):
            raise reply
        return copy.deepcopy(reply)


class Base(unittest.TestCase):
    def setUp(self):
        pin_clock("2026-12-21T12:00:00Z")
        self.tmp = tempfile.mkdtemp(prefix="bs2-")
        self.kit = Toolkit(self.tmp, model=Twice(COPIED, COPIED)).register(PRODUCT)
        self.me = self.kit.anonymous()["token"]
        self.ws = self.kit.session(self.me)["workspace_id"]

    def tearDown(self):
        pin_clock(None)
        self.kit.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def split(self, first=COPIED, second=COPIED, **payload):
        self.reader = self.kit.model = Twice(first, second)
        return self.kit.call(self.me, "POST", "/billsplit/split", {"photo_base64": PHOTO, "who": WHO, **payload}, purpose="split_bill")

    def pick(self, res, n, **more):
        """Send the request again with the n-th choice of every question, exactly as a page's button would."""
        payload = {"who": WHO, **more}
        for m in res["missing"]:
            for key, value in m["choices"][n]["send"].items():
                payload[key] = payload.get(key, []) + value if isinstance(value, list) else value
        if "bill" not in payload:
            payload["photo_ref"] = res["data"]["photo"]["photo_ref"]
        return self.kit.call(self.me, "POST", "/billsplit/split", payload, purpose="split_bill")


class BothReadingsAgree(Base):
    def test_the_bill_is_split_and_two_requests_are_written_down(self):
        r = self.split()
        self.assertEqual((r["status"], r["data"]["read_by"], r["data"]["photo"]["readings"], r["data"]["total"]["minor"]), ("split", "model", 2, 4846))
        self.assertEqual(self.reader.tasks, ["billsplit_copy", "billsplit_copy#2"])
        rows = outbound.listing(self.kit.db, self.ws, r["result_id"])["requests"]
        self.assertEqual(sorted(row["task"] for row in rows), ["billsplit_copy", "billsplit_copy#2"])
        self.assertNotIn("choices", r["missing"][0] if r["missing"] else {})

    def test_spelling_of_the_same_amount_or_name_is_not_a_difference(self):
        other = changed(lines__1__item="  margherita ", lines__1__price="18.0", total="$48.46", currency="usd", charges__0__label="TAX")
        r = self.split(COPIED, other)
        self.assertEqual((r["status"], r["data"]["total"]["minor"], [w["item"] for w in r["data"]["who"]]),
                         ("split", 4846, ["MEATBALLS", "MARGHERITA", "TIRAMISU"]))


class TheSecondReadingDiffers(Base):
    def test_a_line_amount(self):
        r = self.split(COPIED, changed(lines__1__price="78.00"))
        d = r["data"]
        self.assertEqual((r["status"], d["reason"], d["read_by"], len(r["missing"])), ("needs_input", "readings_differ", "model", 1))
        m = r["missing"][0]
        self.assertEqual((m["field"], m["blocking"]), ("fixes", True))
        self.assertEqual(m["choices"], [{"value": "18.00", "send": {"fixes": [{"what": "2", "amount": "18.00"}]}},
                                        {"value": "78.00", "send": {"fixes": [{"what": "2", "amount": "78.00"}]}}])
        self.assertIn("18.00 and 78.00", m["ask"])
        self.assertEqual(d["readings_differ"][0]["choices"], m["choices"])
        self.assertIsNone(d["bill"]["lines"][1]["price"])                         # neither reading is in the bill
        self.assertEqual([l["price"] for l in d["bill"]["lines"]], ["12.00", None, "9.00"])
        self.assertNotIn("shares", d)
        done = self.pick(r, 0)
        self.assertEqual((done["status"], done["data"]["total"]["minor"], done["data"]["settled_by_you"]), ("split", 4846, ["the price of line 2 (MARGHERITA)"]))
        wrong = self.pick(r, 1)                                                   # the other button: the sums catch it
        self.assertEqual(wrong["status"], "does_not_add_up")

    def test_a_name_a_total_tax_and_tip(self):
        other = changed(lines__0__item="MEATBALL SUB", total="43.46", charges__0__amount="8.46", charges__1__amount="1.00")
        r = self.split(COPIED, other)
        self.assertEqual(r["status"], "needs_input")
        asked = {(d["what"], d["part"]): [c["value"] for c in d["choices"]] for d in r["data"]["readings_differ"]}
        self.assertEqual(asked, {("1", "item"): ["MEATBALLS", "MEATBALL SUB"], ("charge #1", "amount"): ["3.46", "8.46"],
                                 ("charge #2", "amount"): ["6.00", "1.00"], ("total", "total"): ["48.46", "43.46"]})
        bill = r["data"]["bill"]
        self.assertEqual((bill["lines"][0]["item"], bill["total"], [c["amount"] for c in bill["charges"]]), ("", None, [None, None]))
        half = self.kit.call(self.me, "POST", "/billsplit/split", {"photo_ref": r["data"]["photo"]["photo_ref"], "who": WHO,
                                                                    "fixes": [{"what": "total", "amount": "48.46"}]}, purpose="split_bill")
        self.assertEqual((half["status"], len(half["missing"])), ("needs_input", 3))          # the rest still waits
        done = self.pick(r, 0)
        self.assertEqual((done["status"], done["data"]["total"]["minor"], done["data"]["who"][0]["item"]), ("split", 4846, "MEATBALLS"))

    def test_a_subtotal_only_one_reading_saw(self):
        r = self.split(COPIED, changed(subtotal=None))
        m = r["missing"][0]
        self.assertEqual(m["choices"], [{"value": "39.00", "send": {"fixes": [{"what": "subtotal", "amount": "39.00"}]}},
                                        {"value": None, "send": {"fixes": [{"what": "subtotal", "not_printed": True}]}}])
        self.assertIn("none printed", m["ask"])
        for n in (0, 1):
            self.assertEqual(self.pick(r, n)["status"], "split")

    def test_the_currency(self):
        r = self.split(COPIED, changed(currency="CAD"))
        m = r["missing"][0]
        self.assertEqual((r["data"]["reason"], m["field"], m["choices"]), ("readings_differ", "currency", [
            {"value": "USD", "send": {"currency": "USD"}}, {"value": "CAD", "send": {"currency": "CAD"}}]))
        done = self.pick(r, 1)
        self.assertEqual((done["status"], done["data"]["currency"]), ("split", "CAD"))

    def test_other_lines_altogether_offers_the_two_bills(self):
        fewer = changed(subtotal="30.00", total="39.46")
        fewer["lines"] = fewer["lines"][:2]
        r = self.split(COPIED, fewer, who={"ana": "all"})
        m = r["missing"][0]
        self.assertEqual((r["status"], r["data"]["reason"], m["field"], r["data"]["bill"]), ("needs_input", "readings_differ", "bill", None))
        self.assertEqual([len(c["value"]["lines"]) for c in m["choices"]], [3, 2])
        self.assertEqual(m["choices"][0]["send"], {"bill": m["choices"][0]["value"]})
        totals = [self.pick(r, n, who={"ana": "all"}) for n in (0, 1)]
        self.assertEqual([(t["status"], t["data"]["read_by"], t["data"]["total"]["minor"]) for t in totals],
                         [("split", "typed", 4846), ("split", "typed", 3946)])
        self.assertEqual(self.split(COPIED, changed(charges__1__kind="service"))["missing"][0]["field"], "bill")

    def test_a_fix_a_reader_took_from_a_message_does_not_pick_for_the_person(self):
        class WithMessage(Twice):
            def read(self, task, instructions, text="", images=()):
                if task == "billsplit_who_had_what":
                    self.tasks.append(task)
                    return {"people": ["ana"], "lines": [], "rest": ["ana"], "fixes": [{"what": "2", "amount": "78.00"}]}
                return super().read(task, instructions, text, images)
        self.kit.model = WithMessage(COPIED, changed(lines__1__price="78.00"))
        r = self.kit.call(self.me, "POST", "/billsplit/split", {"photo_base64": PHOTO, "message": "ana pays all, line 2 is 78"}, purpose="split_bill")
        self.assertEqual((r["status"], r["data"]["reason"], self.kit.model.tasks), ("needs_input", "readings_differ", ["billsplit_copy", "billsplit_copy#2"]))


class TheSecondReadingFails(Base):
    def test_nothing_is_read_from_one_reading_alone(self):
        for bad in (ModelTimeout("late"), ModelMalformed("junk"), "the same as before", [COPIED], {"lines": "pizza"}, {"lines": [7]}):
            with self.subTest(second=bad):
                r = self.split(COPIED, bad)
                self.assertEqual((r["status"], r["data"]["reason"], r["missing"][0]["field"], r["data"]["photo"]["read"]),
                                 ("needs_input", "unread_photo", "bill", False))
                self.assertNotIn("shares", r["data"])
                self.assertNotIn("bill", r["data"])
            with self.subTest(first=bad):
                r = self.split(bad, COPIED)
                self.assertEqual((r["status"], r["data"]["reason"]), ("needs_input", "unread_photo"))

    def test_ask_first_makes_both_readings_wait_together(self):
        outbound.set_ask_first(self.kit.db, self.ws, True)
        r = self.split()
        self.assertEqual((r["status"], r["data"]["reason"], self.reader.tasks), ("needs_input", "unread_photo", []))
        waiting = [q for q in outbound.listing(self.kit.db, self.ws)["requests"] if q["state"] == "waiting"]
        self.assertEqual(sorted(q["task"] for q in waiting), ["billsplit_copy", "billsplit_copy#2"])
        for q in waiting:
            outbound.decide(self.kit.db, self.ws, q["outbound_id"], True)
        again = self.kit.call(self.me, "POST", "/billsplit/split", {"photo_ref": r["data"]["photo"]["photo_ref"], "who": WHO}, purpose="split_bill")
        self.assertEqual((again["status"], self.reader.tasks), ("split", ["billsplit_copy", "billsplit_copy#2"]))


class NoReaderIsAsBefore(Base):
    def test_a_photo_without_a_reader_and_a_typed_bill(self):
        self.kit.model = None
        r = self.kit.call(self.me, "POST", "/billsplit/split", {"photo_base64": PHOTO, "who": WHO}, purpose="split_bill")
        self.assertEqual((r["status"], r["data"]["reason"], r["missing"]), ("needs_input", "no_reader", [
            {"field": "bill", "reason": "no photo reader is on; the photo was not kept", "blocking": True, "ask": r["missing"][0]["ask"]}]))
        bill = {"currency": "USD", "lines": [{"item": "A", "price": "12.00"}, {"item": "B", "price": "18.00"}, {"item": "C", "price": "9.00"}],
                "total": "39.00"}
        r = self.kit.call(self.me, "POST", "/billsplit/split", {"bill": bill, "who": WHO, "fixes": [{"what": "1", "item": "Meatballs"}]},
                          purpose="split_bill")
        self.assertEqual((r["status"], r["data"]["who"][0]["item"], r["data"]["total"]["minor"]), ("split", "Meatballs", 3900))


class NoDisagreedValueIsEverAccepted(Base):
    """Generated: the second reader makes its own random mistakes. A value the two readings differ on is never in the
    bill, never in a split, and always offered with both readings."""

    def mistakes(self, rng):
        second = copy.deepcopy(COPIED)
        spots = []
        for _ in range(rng.randint(1, 3)):
            kind = rng.choice(("price", "item", "charge", "subtotal", "total"))
            new = f"{rng.randint(1, 99)}.{rng.randint(0, 99):02d}"
            if kind == "price":
                i = rng.randrange(3)
                second["lines"][i]["price"], spot = new, (str(i + 1), "price")
            elif kind == "item":
                i = rng.randrange(3)
                second["lines"][i]["item"], spot = f"ITEM {rng.randint(100, 999)}", (str(i + 1), "item")
            elif kind == "charge":
                i = rng.randrange(2)
                second["charges"][i]["amount"], spot = new, (f"charge #{i + 1}", "amount")
            else:
                second[kind], spot = new, (kind, kind)
            spots.append(spot)
        return second, spots

    @staticmethod
    def value(reading, what, part):
        if part == "item":
            return reading["lines"][int(what) - 1]["item"]
        if part == "price":
            return reading["lines"][int(what) - 1]["price"]
        return reading["charges"][int(what[-1]) - 1]["amount"] if part == "amount" else reading[what]

    def test_random_disagreeing_readers(self):
        rng = random.Random(4846)
        seen = 0
        for _ in range(150):
            second, spots = self.mistakes(rng)
            first = intake.reading_from_bill(COPIED, from_reader=True)
            differs = {s for s in spots if not self.same(self.value(first, *s), self.value(intake.reading_from_bill(second, True), *s), s[1])}
            agreed, listed = intake.agree(first, intake.reading_from_bill(second, from_reader=True))
            self.assertEqual({(d["what"], d["part"]) for d in listed}, differs)
            r = self.split(COPIED, second)
            if not differs:
                self.assertEqual(r["status"], "split")
                continue
            self.assertEqual((r["status"], r["data"]["reason"]), ("needs_input", "readings_differ"))
            self.assertNotIn("shares", r["data"])
            self.assertEqual({(d["what"], d["part"]) for d in r["data"]["readings_differ"]}, differs)
            for d in r["data"]["readings_differ"]:
                self.assertIn(self.value(r["data"]["bill"], d["what"], d["part"]), (None, ""))
                self.assertEqual([c["value"] for c in d["choices"]],
                                 [self.value(COPIED, d["what"], d["part"]), self.value(second, d["what"], d["part"])])
                seen += 1
        self.assertGreater(seen, 150)

    @staticmethod
    def same(a, b, part) -> bool:
        if part == "item":
            return a.lower().split() == b.lower().split()
        return engine.parse(a, 2) == engine.parse(b, 2)


if __name__ == "__main__":
    unittest.main()
