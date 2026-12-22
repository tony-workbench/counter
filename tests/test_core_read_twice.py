"""Two readings, accepted where they agree: the helper every photo reading goes through."""
from __future__ import annotations

import random
import shutil
import tempfile
import unittest

from counter.core import reader
from counter.core.model import ModelMalformed, ModelTimeout
from counter.core.outbound import ReaderWaits

FIELDS = {"brand": reader.any_case, "lot": reader.as_printed, "price": reader.money_units("USD")}
LABEL = {"brand": "Acme Tools", "lot": "L-2291", "price": "12.50"}


class Stub:
    """Answers the first reading with `first` and the second (task ending "#2") with `second`; an exception is raised."""
    name = "stub"

    def __init__(self, first, second):
        self.first, self.second, self.calls = first, second, []

    def read(self, task, instructions, text="", images=()):
        self.calls.append((task, instructions, text, tuple(images)))
        reply = self.second if task.endswith("#2") else self.first
        if isinstance(reply, Exception):
            raise reply
        return reply


class TwoReadings(unittest.TestCase):
    def twice(self, first, second, fields=FIELDS):
        self.stub = Stub(first, second)
        return reader.read_twice(self.stub, "copy_label", "Copy the label.", "", (b"photo",), fields=fields)

    def test_the_second_reading_is_another_request_for_the_same_thing(self):
        two = self.twice(LABEL, dict(LABEL))
        (t1, i1, x1, p1), (t2, i2, x2, p2) = self.stub.calls
        self.assertEqual((t1, i1, t2, (x1, p1)), ("copy_label", "Copy the label.", "copy_label#2", (x2, p2)))
        self.assertTrue(i2.startswith(i1) and len(i2) > len(i1))
        self.assertNotEqual(reader.request_id(t1, i1, x1, p1), reader.request_id(t2, i2, x2, p2))
        self.assertEqual((two.ok, two.calls, two.agreed, two.differ), (True, 2, LABEL, {}))

    def test_only_differences_that_cannot_change_the_meaning_are_let_through(self):
        two = self.twice(LABEL, {"brand": "  ACME   tools ", "lot": " L-2291 ", "price": "$12.5"})
        self.assertEqual((two.agreed, two.differ), (LABEL, {}))
        two = self.twice(LABEL, {"brand": "Acme Tool", "lot": "l-2291", "price": "12.05"})
        self.assertEqual(two.agreed, {})
        self.assertEqual(two.differ, {"brand": ["Acme Tools", "Acme Tool"], "lot": ["L-2291", "l-2291"], "price": ["12.50", "12.05"]})
        two = self.twice(LABEL, {"brand": "Acme Tools", "price": "1250"})
        self.assertEqual((two.agreed, two.differ), ({"brand": "Acme Tools"}, {"lot": ["L-2291", None], "price": ["12.50", "1250"]}))

    def test_a_reading_that_answers_differently_the_second_time_agrees_on_nothing_it_changed(self):
        two = self.twice(LABEL, {**LABEL, "lot": "L-2297"})
        self.assertEqual((two.agreed, two.differ), ({"brand": "Acme Tools", "price": "12.50"}, {"lot": ["L-2291", "L-2297"]}))

    def test_a_reading_that_fails_leaves_no_agreed_value(self):
        for bad in (ModelTimeout("late"), ModelMalformed("junk"), "not an object", [LABEL], None):
            with self.subTest(second=bad):
                two = self.twice(LABEL, bad)
                self.assertEqual((two.ok, two.agreed, two.differ, two.first, two.second, two.calls), (False, {}, {}, None, None, 2))
                self.assertIsInstance(two.failed, (ModelTimeout, ModelMalformed))
            with self.subTest(first=bad):
                two = self.twice(bad, LABEL)
                self.assertEqual((two.ok, two.agreed, two.first, two.second, two.calls), (False, {}, None, None, 1))
                self.assertEqual(len(self.stub.calls), 1)                      # nothing more is sent after a failure

    def test_a_request_that_waits_for_a_yes_asks_for_both_readings(self):
        two = self.twice(ReaderWaits("waits"), ReaderWaits("waits"))
        self.assertEqual((two.ok, two.calls, len(self.stub.calls), two.agreed), (False, 2, 2, {}))
        two = self.twice(ReaderWaits("waits"), LABEL)                         # one reading alone is never used
        self.assertEqual((two.ok, two.agreed, two.first, two.second), (False, {}, None, None))

    def test_a_value_can_sit_deeper_in_the_reply_and_a_comparison_that_breaks_is_a_difference(self):
        fields = {"model": (lambda r: r["product"]["model"], reader.any_case), "odd": (lambda r: r["missing"], reader.as_printed)}
        two = self.twice({"product": {"model": "X-200"}}, {"product": {"model": "x-200"}}, fields)
        self.assertEqual((two.agreed, two.differ), ({"model": "X-200"}, {"odd": [None, None]}))

    def test_recorded_replies_keep_the_two_readings_apart(self):
        tmp = tempfile.mkdtemp(prefix="twice-")
        try:
            rec = reader.Recorder(Stub(LABEL, {**LABEL, "lot": "L-2297"}), tmp)
            reader.read_twice(rec, "copy_label", "Copy the label.", images=(b"photo",), fields=FIELDS)
            again = reader.read_twice(reader.Replay(tmp), "copy_label", "Copy the label.", images=(b"photo",), fields=FIELDS)
            self.assertEqual(again.differ, {"lot": ["L-2291", "L-2297"]})
            only_first = reader.read_twice(reader.Replay(tmp), "copy_label", "Copy the label.", images=(b"other",), fields=FIELDS)
            self.assertFalse(only_first.ok)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class NoDisagreedValueIsEverAccepted(unittest.TestCase):
    """Generated: two readers that each make their own mistakes. Whatever they say, a value is agreed only when both
    readings say it, and a reading that fails agrees on nothing."""

    WORDS = ("Acme", "ACME", "acme ", "Akme", "Bolt Co", "bolt co", "", None, 7)
    LOTS = ("L-1", "l-1", " L-1", "L-7", "", None)
    PRICES = ("12.50", "12.5", "$12.50", "12.05", "1250", "125.0", "12,50", "", None, "twelve")

    def test_random_disagreeing_readers(self):
        rng = random.Random(20261221)
        accepted = refused = 0
        for _ in range(3000):
            first = {"brand": rng.choice(self.WORDS), "lot": rng.choice(self.LOTS), "price": rng.choice(self.PRICES)}
            second = {"brand": rng.choice(self.WORDS), "lot": rng.choice(self.LOTS), "price": rng.choice(self.PRICES)}
            fails = rng.random() < 0.1
            two = reader.read_twice(Stub(first, ModelTimeout("late") if fails else second), "t", "i", fields=FIELDS)
            if fails:
                self.assertEqual((two.agreed, two.differ, two.first), ({}, {}, None))
                continue
            self.assertEqual(set(two.agreed) | set(two.differ), set(FIELDS))
            self.assertFalse(set(two.agreed) & set(two.differ))
            for name in FIELDS:
                a, b = first[name], second[name]
                same = self.same(name, a, b)
                if name in two.agreed:
                    self.assertTrue(same, (name, a, b))
                    self.assertEqual(two.agreed[name], a)
                    accepted += 1
                else:
                    self.assertFalse(same, (name, a, b))
                    self.assertEqual(two.differ[name], [a, b])
                    refused += 1
        self.assertGreater(accepted, 500)
        self.assertGreater(refused, 500)

    @staticmethod
    def same(name, a, b) -> bool:
        """The rule written out again, independently of the helper."""
        if not isinstance(a, str) or not isinstance(b, str):
            return a == b
        if name == "brand":
            return a.lower().split() == b.lower().split()
        if name == "lot":
            return a.strip() == b.strip()
        cents = {"12.50": 1250, "12.5": 1250, "$12.50": 1250, "12.05": 1205, "1250": 125000, "125.0": 12500}
        return cents[a] == cents[b] if a in cents and b in cents else a == b


if __name__ == "__main__":
    unittest.main()
