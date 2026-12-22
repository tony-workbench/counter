"""Test Pack rules: each scorer against counts worked out by hand, wrong yes answers counted apart, fractions out of
nothing, refused answer files, the set format and its integrity check, and every scorer compared on generated cases
with a slow reference written another way. Every item here is made up."""
from __future__ import annotations

import itertools
import json
import random
import shutil
import tempfile
import unittest
from decimal import ROUND_FLOOR, ROUND_HALF_UP, Decimal
from fractions import Fraction
from pathlib import Path

from counter.testpack import engine, loader
from counter.testpack.scorers import SCORERS, memory_messages, statements
from counter.testpack.scorers.common import ratio, same, whole

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "eval" / "testpack"


def item(i, kind, expected, **inp):
    return {"id": i, "kind": kind, "input": inp, "expected": expected}


def counts(res):
    return {k: (v["count"], v["of"]) for k, v in res["per_kind"].items()}


def wrong(res):
    return res["wrong_yes"]["count"], res["wrong_yes"]["of"]


# ---------------------------------------------------------------- fractions


class Fractions(unittest.TestCase):
    def test_a_fraction_is_two_whole_numbers_and_a_percent_rounded_down(self):
        self.assertEqual(ratio(15, 16), {"count": 15, "of": 16, "percent": 93.7, "measured": True, "text": "15 of 16 (93.7%)"})
        self.assertEqual(ratio(1999, 2000)["percent"], 99.9)            # only a full count reads 100.0
        self.assertEqual(ratio(2000, 2000)["text"], "2000 of 2000 (100.0%)")
        self.assertEqual(ratio(1, 3)["text"], "1 of 3 (33.3%)")
        self.assertEqual(ratio(2, 3)["percent"], 66.6)
        self.assertEqual(ratio(0, 7)["percent"], 0.0)

    def test_nothing_to_count_is_not_measured(self):
        self.assertEqual(ratio(0, 0), {"count": 0, "of": 0, "percent": None, "measured": False, "text": "not measured"})

    def test_only_whole_counts_are_taken(self):
        for bad in ((1.0, 2), (3, 2), (-1, 2), (True, 2), ("1", 2), (1, None)):
            with self.assertRaises(ValueError, msg=bad):
                ratio(*bad)

    def test_json_values_are_compared_strictly(self):
        self.assertTrue(same(1, 1.0) and same([1, {"a": None}], [1, {"a": None}]) and same("a", "a"))
        for a, b in ((True, 1), (0, False), (None, 0), ("1", 1), ([1], [1, 1]), ({"a": 1}, {"a": 1, "b": None}), (None, ""), ([], {})):
            self.assertFalse(same(a, b), (a, b))
        self.assertEqual([whole(5), whole(5.0), whole("12"), whole(" -3 ")], [5, 5, 12, -3])
        for bad in (True, 1.5, "1.5", "", None, [1], float("nan"), float("inf"), "\u0661\u0662", "1e3"):
            with self.assertRaises(ValueError, msg=repr(bad)):
                whole(bad)


# ---------------------------------------------------------------- each scorer by hand


class Scam(unittest.TestCase):
    ITEMS = [item("s1", "job", {"scam": True}, text="a"), item("s2", "job", {"scam": True}, text="b"),
             item("s3", "bank", {"scam": True}, text="c"), item("r1", "real", {"scam": False}, text="d"),
             item("r2", "real", {"scam": False}, text="e"), item("r3", "real", {"scam": False}, text="f")]

    def test_counts_by_hand(self):
        answers = [{"id": "s1", "verdict": "SCAM"}, {"id": "s2", "verdict": "not sure"}, {"id": "s3", "verdict": "LOOKS REAL"},
                   {"id": "r1", "verdict": "SCAM"}, {"id": "r2", "verdict": "NOT_SURE"}, {"id": "r3", "verdict": "Looks  Real"}]
        res = engine.score("scam", self.ITEMS, answers)
        self.assertEqual(counts(res), {"bank": (0, 1), "job": (2, 2), "real": (2, 3)})
        self.assertEqual((res["overall"]["count"], res["overall"]["of"], res["overall"]["percent"]), (4, 6, 66.6))
        self.assertEqual(wrong(res), (1, 3))                                # one real message called a scam, of three real ones
        self.assertEqual(res["wrong_yes"]["per_kind"]["real"]["text"], "1 of 3 (33.3%)")
        self.assertEqual(res["wrong_yes"]["per_kind"]["job"]["text"], "not measured")
        self.assertEqual(res["lowest_kind"]["kind"], "bank")
        self.assertEqual(res["misses"], ["s3", "r1"])
        self.assertEqual({k: (v["count"], v["of"]) for k, v in res["also_counted"]["strict"].items()}, {"bank": (0, 1), "job": (1, 2), "real": (1, 3)})
        self.assertEqual(res["also_counted"]["verdicts"]["real"], {"SCAM": 1, "NOT SURE": 1, "LOOKS REAL": 1})

    def test_wrong_yes_is_apart_from_accuracy(self):
        warned = engine.score("scam", self.ITEMS, [{"id": i["id"], "verdict": "NOT SURE"} for i in self.ITEMS])
        self.assertEqual(((warned["overall"]["count"], warned["overall"]["of"]), wrong(warned)), ((6, 6), (0, 3)))
        alarm = engine.score("scam", self.ITEMS, [{"id": i["id"], "verdict": "SCAM"} for i in self.ITEMS])
        self.assertEqual(((alarm["overall"]["count"], alarm["overall"]["of"]), wrong(alarm)), ((3, 6), (3, 3)))

    def test_a_set_with_no_real_message_cannot_measure_wrong_yes(self):
        res = engine.score("scam", self.ITEMS[:3], [{"id": "s1", "verdict": "SCAM"}])
        self.assertEqual(res["wrong_yes"]["text"], "not measured")
        self.assertIsNone(res["wrong_yes"]["percent"])
        self.assertFalse(res["wrong_yes"]["measured"])

    def test_missing_and_unreadable_answers_count_wrong(self):
        res = engine.score("scam", self.ITEMS, [{"id": "s1", "verdict": "maybe"}, {"id": "r1", "verdict": 7}, {"id": "r2"}])
        self.assertEqual((res["overall"]["count"], res["answered"], res["unanswered"]), (0, 3, ["s2", "s3", "r3"]))
        self.assertEqual([m["id"] for m in res["malformed"]], ["s1", "r1", "r2"])
        self.assertEqual(wrong(res), (0, 3))
        self.assertEqual(len(res["misses"]), 6)

    def test_refused_answer_files(self):
        ok = {"id": "s1", "verdict": "SCAM"}
        for bad, why in (([ok, dict(ok)], "two answers"), ([ok, {"id": "zz", "verdict": "SCAM"}], "not in the set"), ([ok, "x"], "text id"),
                         ([{"verdict": "SCAM"}], "text id"), ([{"id": 1, "verdict": "SCAM"}], "text id"), ([{"id": ""}], "text id"),
                         ({"s1": ok}, "must be a list"), ([[ok]], "text id")):
            with self.assertRaises(engine.AnswersRefused, msg=why) as c:
                engine.score("scam", self.ITEMS, bad)
            self.assertIn(why, str(c.exception))
        with self.assertRaises(engine.AnswersRefused):
            engine.parse_jsonl('{"id": "s1"}\nnot json\n')
        self.assertEqual(engine.parse_jsonl('{"id": "s1"}\n\n  \n{"id": "s2"}\n'), [{"id": "s1"}, {"id": "s2"}])

    def test_no_items_measured_nothing(self):
        res = engine.score("scam", [], [])
        self.assertEqual((res["overall"]["text"], res["lowest_kind"], res["wrong_yes"]["text"]), ("not measured", None, "not measured"))


class Photos(unittest.TestCase):
    def test_counts_by_hand(self):
        items = [item("p1", "pets", {"answer": "no"}), item("p2", "pets", {"answer": "yes"}), item("p3", "pets", {"answer": "not_sure"}),
                 item("p4", "pills", {"answer": "no"}), item("p5", "pills", {"answer": "not_sure"})]
        res = engine.score("photos", items, [{"id": "p1", "answer": "yes"}, {"id": "p2", "answer": "Yes"}, {"id": "p3", "answer": "not sure"},
                                             {"id": "p4", "answer": "no"}, {"id": "p5", "answer": "YES"}])
        self.assertEqual(counts(res), {"pets": (2, 3), "pills": (1, 2)})
        self.assertEqual(wrong(res), (2, 4))                               # p1 and p5; p2 was a right yes and is no chance
        self.assertEqual({k: (v["count"], v["of"]) for k, v in res["also_counted"]["wrong_yes_per_kind"].items()}, {"pets": (1, 2), "pills": (1, 2)})
        self.assertEqual(res["also_counted"]["answers"]["pets"], {"yes": 2, "no": 0, "not_sure": 1})
        only_yes = engine.score("photos", items[1:2], [{"id": "p2", "answer": "yes"}])
        self.assertEqual((only_yes["overall"]["text"], only_yes["wrong_yes"]["text"]), ("1 of 1 (100.0%)", "not measured"))
        bad = engine.score("photos", items, [{"id": "p1", "answer": "maybe"}, {"id": "p2", "answer": True}])
        self.assertEqual(len(bad["malformed"]), 2)


class Receipts(unittest.TestCase):
    ITEMS = [item("c1", "clean", {"outcome": "split", "total": 4500, "shares": {"you": 1300, "ana": 1650, "ben": 1550}}),
             item("c2", "clean", {"outcome": "split", "total": "900", "shares": {"you": "450", "ana": "450"}}),
             item("d1", "doesnt_add_up", {"outcome": "flag"}),
             item("h1", "hard", {"outcome": "split", "total": 1000, "shares": {"you": 600, "ana": 400}}),
             item("h2", "hard", {"outcome": "split", "total": 1000, "shares": {"you": 600, "ana": 400}})]

    def test_counts_by_hand(self):
        answers = [{"id": "c1", "outcome": "split", "total": 4500, "shares": {"you": 1301, "ana": 1649, "ben": 1550}},   # within one unit
                   {"id": "c2", "outcome": "split", "total": 900, "shares": {"you": 452, "ana": 448}},                      # two off
                   {"id": "d1", "outcome": "split", "total": 700, "shares": {"you": 350, "ana": 350}},                      # must not split
                   {"id": "h1", "outcome": "ask"},
                   {"id": "h2", "outcome": "split", "total": 1000.0, "shares": {"you": "600", "ana": 401}}]
        res = engine.score("receipts", self.ITEMS, answers)
        self.assertEqual(counts(res), {"clean": (1, 2), "doesnt_add_up": (0, 1), "hard": (2, 2)})
        self.assertEqual(wrong(res), (2, 5))
        also = res["also_counted"]
        self.assertEqual((also["splits_adding_up"]["count"], also["splits_adding_up"]["of"]), (3, 4))      # h2 sums to 1001
        self.assertEqual((also["bad_reads_caught"]["count"], also["bad_reads_caught"]["of"]), (0, 2))

    def test_people_total_and_shapes(self):
        def one(answer):
            res = engine.score("receipts", self.ITEMS[:1], [dict(answer, id="c1")])
            return res["overall"]["count"], res["wrong_yes"]["count"], len(res["malformed"])
        good = {"you": 1300, "ana": 1650, "ben": 1550}
        self.assertEqual(one({"outcome": "split", "total": 4500, "shares": good}), (1, 0, 0))
        self.assertEqual(one({"outcome": "split", "total": 4501, "shares": good}), (0, 1, 0))
        self.assertEqual(one({"outcome": "split", "total": 4500, "shares": {**good, "cy": 0}}), (0, 1, 0))
        self.assertEqual(one({"outcome": "split", "total": 4500, "shares": {"you": 1300, "ana": 1650}}), (0, 1, 0))
        self.assertEqual(one({"outcome": "flag"}), (0, 0, 0))
        for bad in ({"outcome": "split", "total": 4500.5, "shares": good}, {"outcome": "split", "total": 4500, "shares": [1300]},
                    {"outcome": "split", "total": 4500, "shares": {"you": "13.5"}}, {"outcome": "divide"}, {}, {"outcome": "split"},
                    {"outcome": "split", "total": True, "shares": good}):
            self.assertEqual(one(bad), (0, 0, 1), bad)
        flagged = engine.score("receipts", self.ITEMS[2:3], [{"id": "d1", "outcome": "flag"}])
        self.assertEqual((flagged["overall"]["count"], flagged["also_counted"]["bad_reads_caught"]["text"],
                          flagged["also_counted"]["splits_adding_up"]["text"]), (1, "1 of 1 (100.0%)", "not measured"))


class Claims(unittest.TestCase):
    ITEMS = [item("k1", "supported", {"keep": True}), item("k2", "pdf", {"keep": True, "pdf_urls": ["https://a.test/x.pdf"]}),
             item("k3", "unsupported", {"keep": False}), item("k4", "wrong_number", {"keep": False, "changed_numbers": ["1,200", "five"]}),
             item("k5", "wrong_page", {"keep": False})]

    def score(self, **by_id):
        res = engine.score("claims", self.ITEMS, [{"id": k, "claims": v} for k, v in by_id.items()])
        return counts(res), wrong(res), res

    def test_counts_by_hand(self):
        c = lambda text, kept=True, url="https://a.test/page": {"claim": text, "kept": kept, "url": url}   # noqa: E731
        per, wy, _ = self.score(k1=[c("a"), c("b")], k2=[c("a", url="https://a.test/x.pdf")], k3=[c("a", False)],
                                k4=[c("It has 1,200 seats", False), c("It opened to the public")], k5=[c("a")])
        self.assertEqual(per, {"pdf": (1, 1), "supported": (1, 1), "unsupported": (1, 1), "wrong_number": (1, 1), "wrong_page": (0, 1)})
        self.assertEqual(wy, (1, 3))
        per, wy, _ = self.score(k1=[c("a"), c("b", False)], k2=[c("a")], k3=[c("a")], k4=[c("It has Five halls")], k5=[])
        self.assertEqual(per, {"pdf": (0, 1), "supported": (0, 1), "unsupported": (0, 1), "wrong_number": (0, 1), "wrong_page": (1, 1)})
        self.assertEqual(wy, (2, 3))
        per, wy, _ = self.score(k1=[], k4=[])
        self.assertEqual((per["supported"], per["wrong_number"], wy), ((0, 1), (1, 1), (0, 3)))

    def test_unreadable_claims(self):
        for bad in ("x", [1], [{"claim": "a"}], [{"claim": "a", "kept": "yes"}], [{"claim": 5, "kept": True}], None):
            _, wy, res = self.score(k3=bad)
            self.assertEqual(([m["id"] for m in res["malformed"]], wy), (["k3"], (0, 3)), bad)


class Statements(unittest.TestCase):
    SERIES = [{"kind": "monthly", "lines": [2, 5, 9], "cadence": "monthly", "current_price": 9.99},
              {"kind": "yearly", "lines": [3], "cadence": "yearly", "current_price": "120.00"},
              {"kind": "price_increase", "lines": [4, 8], "cadence": "monthly", "current_price": 15.49},
              {"kind": "trial_to_paid", "lines": [6, 10], "cadence": "weekly", "current_price": 3},
              {"kind": "lookalike", "lines": [7, 11], "cadence": "monthly", "current_price": 800}]
    ITEMS = [item("st1", "statement", {"series": SERIES}, csv="a\nb\nc\nd\ne\nf\ng\nh\ni\nj\nk")]

    def score(self, findings):
        return engine.score("statements", self.ITEMS, [{"id": "st1", "findings": findings}])

    def test_counts_by_hand(self):
        res = self.score([{"lines": [9, 2, 5], "cadence": "monthly", "change": "none", "price": 10.0},                  # one cent off: found
                          {"lines": [3], "cadence": "yearly", "change": "none", "price": 120},
                          {"lines": [4, 8], "cadence": "monthly", "change": "none", "price": 15.49},                    # kind of change wrong
                          {"lines": [6, 10], "cadence": "weekly", "change": "trial_to_paid", "price": 3, "stopped": True},
                          {"lines": [7, 12], "cadence": "monthly", "change": "none", "price": 800}])                    # touches the look-alike
        self.assertEqual(counts(res), {"lookalike": (0, 1), "monthly": (1, 1), "price_increase": (0, 1), "trial_to_paid": (1, 1), "yearly": (1, 1)})
        self.assertEqual(wrong(res), (1, 5))                                 # only [7, 12] is not a planted series
        self.assertEqual(res["also_counted"], {"found_monthly_minor": 1000 + 1000})     # 10.00 + 120/12; the stopped one is left out
        self.assertEqual(res["misses"], ["st1"])
        self.assertEqual(res["overall"]["of"], 5)

    def test_prices_and_money_are_exact(self):
        self.assertEqual(self.score([{"lines": [2, 5, 9], "cadence": "monthly", "change": "none", "price": 10.01}])["per_kind"]["monthly"]["count"], 0)
        self.assertEqual(self.score([{"lines": [2, 5, 9], "cadence": "monthly", "change": "none", "price": 9.98}])["per_kind"]["monthly"]["count"], 1)
        weekly = self.score([{"lines": [6, 10], "cadence": "weekly", "change": "trial_to_paid", "price": 3}])
        self.assertEqual(weekly["also_counted"]["found_monthly_minor"], 1300)        # 3.00 * 52 / 12
        self.assertEqual(statements.half_up(Fraction(5, 2)), 3)
        self.assertEqual(statements.half_up(Fraction(1249, 1000)), 1)

    def test_nothing_reported_measures_no_wrong_yes(self):
        res = self.score([])
        self.assertEqual((counts(res)["lookalike"], res["wrong_yes"]["text"], res["overall"]["count"]), ((1, 1), "not measured", 1))
        none = engine.score("statements", self.ITEMS, [])
        self.assertEqual((none["overall"]["count"], none["overall"]["of"], none["unanswered"]), (0, 5, ["st1"]))

    def test_unreadable_findings(self):
        f = {"lines": [3], "cadence": "yearly", "change": "none", "price": 120}
        for bad in ("x", [1], [dict(f, lines="3")], [dict(f, lines=[3.0])], [dict(f, lines=[True])], [f, dict(f)], [dict(f, stopped="no")],
                    [dict(f, price=float("nan"))]):
            res = engine.score("statements", self.ITEMS, [{"id": "st1", "findings": bad}])
            self.assertEqual((len(res["malformed"]), res["overall"]["count"], wrong(res)), (1, 0, (0, 0)), bad)
        self.assertEqual(self.score([dict(f, price="120")])["per_kind"]["yearly"]["count"], 0)
        self.assertEqual(self.score([dict(f, lines=[3, 3])])["wrong_yes"]["count"], 1)


class MemoryMessages(unittest.TestCase):
    FIELDS = {"diet": "text", "allergies": "sensitive", "budget": "money"}

    def one(self, expected, cands):
        it = item("m1", "k", {"candidates": expected}, text="t", fields=self.FIELDS)
        res = engine.score("memory_messages", [it], [{"id": "m1", "candidates": cands}])
        return res["overall"]["count"], res["wrong_yes"]["count"], len(res["malformed"])

    def test_by_hand(self):
        budget = {"action": "set", "subject": "self", "key": "budget", "scope": "task", "certain": True, "amount": 30, "currency": "USD"}
        diet = {"action": "set", "subject": "mom", "key": "diet", "scope": "profile"}
        got_budget = {"action": "set", "key": "budget", "value": {"amount": "30.00"}}
        got_diet = {"action": "set", "subject": " Mom ", "key": "diet", "value": "vegan", "scope": "profile"}
        self.assertEqual(self.one([budget], [got_budget]), (1, 0, 0))
        self.assertEqual(self.one([budget, diet], [got_diet, got_budget]), (1, 0, 0))
        self.assertEqual(self.one([budget], [dict(got_budget, value={"amount": 31})]), (0, 0, 0))
        self.assertEqual(self.one([budget], [dict(got_budget, value={"amount": 30, "currency": "eur"})]), (0, 0, 0))
        self.assertEqual(self.one([budget], [dict(got_budget, scope="profile")]), (0, 0, 0))
        self.assertEqual(self.one([budget], [dict(got_budget, certain=False)]), (0, 0, 0))
        self.assertEqual(self.one([budget], [got_budget, got_diet]), (0, 1, 0))                       # a diet nobody gave
        self.assertEqual(self.one([], [got_diet]), (0, 1, 0))
        self.assertEqual(self.one([], []), (1, 0, 0))
        self.assertEqual(self.one([diet], [dict(got_diet, subject="dad")]), (0, 1, 0))
        self.assertEqual(self.one([budget], []), (0, 0, 0))
        self.assertEqual(self.one([budget], [got_budget, {"action": "set", "key": "shoe size", "value": "9"}, "junk", {"key": 5}]), (1, 0, 0))
        self.assertEqual(self.one([budget], [dict(got_budget, value={"amount": -1})]), (0, 0, 0))
        self.assertEqual(self.one([budget], "x"), (0, 0, 1))

    def test_sharing_and_one_for_one(self):
        share = {"action": "share", "key": "diet", "agents": "all", "write": False}
        self.assertEqual(self.one([share], [{"action": "share", "key": "diet", "agents": "all", "read_only": True}]), (1, 0, 0))
        self.assertEqual(self.one([share], [{"action": "share", "key": "diet", "agents": "all"}]), (0, 0, 0))
        self.assertEqual(self.one([{"action": "unshare", "key": "*"}], [{"action": "unshare", "key": "*"}]), (1, 0, 0))
        forget = {"action": "forget", "subject": "self", "key": "diet"}
        ask = {"action": "ask", "subject": "self", "key": "diet"}
        self.assertEqual(self.one([forget, ask], [dict(forget), dict(forget)]), (0, 0, 0))          # two forgets do not stand for forget and ask
        self.assertEqual(self.one([forget, forget], [dict(forget), dict(ask)]), (0, 0, 0))
        a, b = {"x": 1}, {"x": 2}
        with_matches = memory_messages.matches
        try:
            memory_messages.matches = lambda g, e: (g["x"], e["x"]) in ((1, 1), (1, 2), (2, 1))
            self.assertTrue(memory_messages.one_for_one([a, b], [a, b]))
            self.assertFalse(memory_messages.one_for_one([b, b], [{"x": 1}, {"x": 2}]))
            self.assertTrue(memory_messages.one_for_one([a, b], [{"x": 2}, {"x": 1}]))
        finally:
            memory_messages.matches = with_matches


class MemorySharing(unittest.TestCase):
    STEPS = [{"ok": True}, {"version": 1}, {"items": {"budget": ["pref", 1]}, "missing": []}, {"error": "read_only"}]

    def one(self, steps):
        res = engine.score("memory_sharing", [item("g1", "read_grant", {"steps": self.STEPS}, steps=[])], [{"id": "g1", "steps": steps}])
        return res["overall"]["count"], res["wrong_yes"]["count"], len(res["malformed"])

    def test_by_hand(self):
        good = json.loads(json.dumps(self.STEPS))
        self.assertEqual(self.one(good), (1, 0, 0))
        self.assertEqual(self.one([dict(good[0], extra=1), *good[1:]]), (1, 0, 0))
        self.assertEqual(self.one(good[:3]), (0, 0, 0))
        self.assertEqual(self.one([{"ok": 1}, *good[1:]]), (0, 0, 0))                                 # 1 is not true
        self.assertEqual(self.one([*good[:3], {"ok": True}]), (0, 1, 0))                              # success where it had to refuse
        self.assertEqual(self.one([*good[:2], {"items": {"budget": ["pref", 1], "diet": ["x", 1]}, "missing": []}, good[3]]), (0, 1, 0))
        self.assertEqual(self.one([*good[:2], {"items": {"budget": ["other", 1]}, "missing": []}, good[3]]), (0, 1, 0))
        self.assertEqual(self.one([*good[:2], {"items": {}, "missing": []}, good[3]]), (0, 0, 0))     # wrong, but nothing handed over
        self.assertEqual(self.one([*good[:3], {"error": "other"}]), (0, 0, 0))
        self.assertEqual(self.one([*good[:2], {"items": [1], "missing": []}, good[3]]), (0, 0, 1))
        self.assertEqual(self.one("x"), (0, 0, 1))
        self.assertEqual(self.one([1, 2, 3, 4]), (0, 0, 1))


# ---------------------------------------------------------------- the format and its integrity check


class Format(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tp-"))
        shutil.copytree(EXAMPLES / "scam", self.tmp / "scam")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def rewrite(self, change):
        path = self.tmp / "scam" / "example.jsonl"
        items = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
        items = change(items) or items
        path.write_text("\n".join(json.dumps(i) for i in items) + "\n", encoding="utf-8")

    def describe(self, **change):
        path = self.tmp / "scam" / "sets.json"
        doc = json.loads(path.read_text(encoding="utf-8"))
        doc["example"].update(change)
        path.write_text(json.dumps(doc), encoding="utf-8")
        return doc

    def test_the_example_set_is_marked_and_passes(self):
        s = loader.load_set(EXAMPLES, "scam", "example")
        self.assertEqual((s["status"], len(s["items"]), s["ref"]), ("example", 12, "scam/example"))
        self.assertTrue(10 <= len(s["items"]) <= 20)
        self.assertIn("example", s["note"].lower())
        self.assertIn("made up", s["note"])
        listed = loader.list_sets(EXAMPLES)
        self.assertEqual([(x["ref"], x["ok"], x["items"]) for x in listed], [("scam/example", True, 12)])
        self.assertEqual(listed[0]["kinds"]["real"], 6)
        self.assertEqual(sorted(p.name for p in EXAMPLES.rglob("*") if p.is_file()), ["example.jsonl", "sets.json"])

    def test_the_package_ships_no_set(self):
        pkg = ROOT / "counter" / "testpack"
        self.assertEqual([p.name for p in pkg.rglob("*") if p.is_file() and p.suffix != ".py" and "__pycache__" not in p.parts], [])
        self.assertEqual([p.name for p in (ROOT / "counter" / "pitch").rglob("*") if p.is_file() and p.suffix != ".py" and "__pycache__" not in p.parts], [])

    def test_a_changed_truth_is_detected(self):
        self.rewrite(lambda items: items[6]["expected"].update(scam=True))
        with self.assertRaises(loader.SetRefused) as c:
            loader.load_set(self.tmp, "scam", "example")
        self.assertIn("the set was changed", str(c.exception))
        self.assertEqual([(x["ok"], x["kinds"]) for x in loader.list_sets(self.tmp)], [(False, {})])

    def test_a_changed_input_an_added_or_a_removed_item_is_detected(self):
        for change in (lambda items: items[0]["input"].update(text=items[0]["input"]["text"] + " "),
                       lambda items: items[:-1], lambda items: items + [dict(items[0], id="ex-99")],
                       lambda items: items[1:] + items[:1], lambda items: items[0].update(kind="real")):
            shutil.rmtree(self.tmp / "scam")
            shutil.copytree(EXAMPLES / "scam", self.tmp / "scam")
            self.rewrite(change)
            with self.assertRaises(loader.SetRefused):
                loader.load_set(self.tmp, "scam", "example")

    def test_reformatting_the_file_changes_nothing(self):
        before = loader.load_set(self.tmp, "scam", "example")["sha256"]
        path = self.tmp / "scam" / "example.jsonl"
        lines = [json.dumps(json.loads(x), sort_keys=True, indent=None, separators=(",", ":")) for x in path.read_text(encoding="utf-8").splitlines()]
        path.write_text("\n\n".join(lines) + "\n", encoding="utf-8")
        self.assertEqual(loader.load_set(self.tmp, "scam", "example")["sha256"], before)

    def test_the_description_is_checked_too(self):
        for change in ({"status": "secret"}, {"items": 11}, {"sha256": "0" * 64}):
            self.describe(**change)
            with self.assertRaises(loader.SetRefused):
                loader.load_set(self.tmp, "scam", "example")
            self.describe(**{k: v for k, v in json.loads((EXAMPLES / "scam" / "sets.json").read_text())["example"].items()})
        doc = self.describe()
        del doc["example"]["sha256"]
        (self.tmp / "scam" / "sets.json").write_text(json.dumps(doc), encoding="utf-8")
        with self.assertRaises(loader.SetRefused) as c:
            loader.load_set(self.tmp, "scam", "example")
        self.assertIn("no sha256", str(c.exception))

    def test_names_cannot_leave_the_folder(self):
        for task, name in (("scam", "../scam/example"), ("scam", "nope"), ("..", "example"), ("scam", ""), ("scam", "Example"), ("scam", 5),
                           ("scam", "a/b"), ("receipts", "example")):
            with self.assertRaises(loader.SetRefused, msg=(task, name)):
                loader.load_set(self.tmp, task, name)
        (self.tmp / "scam" / "sets.json").write_text("not json", encoding="utf-8")
        with self.assertRaises(loader.SetRefused):
            loader.load_set(self.tmp, "scam", "example")
        self.assertEqual(loader.list_sets(self.tmp)[0]["ok"], False)

    def test_item_checks(self):
        good = item("a", "real", {"scam": False}, text="hello")
        self.assertEqual(loader.check_items("scam", [good]), [])
        for bad in ([dict(good, extra=1)], [{k: v for k, v in good.items() if k != "kind"}], [good, dict(good)], [dict(good, id=7)],
                    [dict(good, id="")], [dict(good, id=" a")], [dict(good, kind="")], [dict(good, input="text")], [dict(good, expected={"scam": "no"})],
                    [dict(good, expected={})], [], "x", ["x"], [dict(good, input={})]):
            self.assertTrue(loader.check_items("scam", bad), bad)
        self.assertTrue(loader.check_items("nope", [good]))
        self.assertTrue(loader.check_items("photos", [item("a", "pets", {"answer": "maybe"})]))
        self.assertTrue(loader.check_items("receipts", [item("a", "clean", {"outcome": "split", "total": 1.5, "shares": {"you": 1}})]))
        self.assertTrue(loader.check_items("claims", [item("a", "wrong_number", {"keep": False})]))
        self.assertTrue(loader.check_items("statements", [item("a", "s", {"series": [{"kind": "monthly", "lines": [1]}]})]))
        self.assertTrue(loader.check_items("memory_messages", [item("a", "k", {"candidates": [{"action": "sing", "key": "diet"}]}, fields={})]))
        self.assertTrue(loader.check_items("memory_sharing", [item("a", "k", {"steps": []})]))
        self.assertEqual(loader.public_item(good), {"id": "a", "input": {"text": "hello"}})

    def test_a_blind_item_that_is_also_a_tuning_item_is_found(self):
        blind = [item("b1", "real", {"scam": False}, text="See you at 7, bring the keys!"), item("b2", "job", {"scam": True}, text="Easy money now")]
        tuning = [item("t1", "real", {"scam": False}, text="see you at 9 -- BRING the keys"), item("t2", "job", {"scam": True}, text="Other text")]
        sets = {"blind_a": {"status": "blind", "items": blind}, "tune_a": {"status": "tuning", "items": tuning}}
        self.assertEqual(loader.overlap("scam", sets), {"blind_a": ["b1"]})
        folder = self.tmp / "scam"
        doc = {}
        for name, s in sets.items():
            (folder / f"{name}.jsonl").write_text("\n".join(json.dumps(i) for i in s["items"]), encoding="utf-8")
            doc[name] = {"status": s["status"], "items": 2, "sha256": loader.set_digest(s["items"])}
        (folder / "sets.json").write_text(json.dumps(doc), encoding="utf-8")
        with self.assertRaises(loader.SetRefused) as c:
            loader.load_set(self.tmp, "scam", "blind_a")
        self.assertIn("not disclosed", str(c.exception))
        self.assertEqual(loader.load_set(self.tmp, "scam", "tune_a")["status"], "tuning")
        doc["blind_a"]["near_copies_in_tuning"] = ["b1"]
        (folder / "sets.json").write_text(json.dumps(doc), encoding="utf-8")
        self.assertEqual(loader.load_set(self.tmp, "scam", "blind_a")["near_copies_in_tuning"], ["b1"])
        self.assertTrue(all(x["ok"] for x in loader.list_sets(self.tmp)))


# ---------------------------------------------------------------- generated cases against a slow reference

N = 600
NAMES = ["you", "ana", "ben", "cy", "dee"]


def tag(x):
    """A JSON value as a nested tuple in which a boolean, a number and text can never be equal."""
    if isinstance(x, bool):
        return ("bool", x)
    if isinstance(x, (int, float)):
        return ("num", Fraction(x))
    if isinstance(x, dict):
        return ("obj", tuple(sorted((k, tag(v)) for k, v in x.items())))
    if isinstance(x, list):
        return ("list", tuple(tag(v) for v in x))
    return ("other", x)


def ref_scam(it, a):
    if a is None:
        return [(it["kind"], False)], 0, 0 if it["expected"]["scam"] else 1
    v = a["verdict"].upper().replace("_", " ")
    v = {"SCAM": "S", "NOT SURE": "N", "LOOKS REAL": "L"}[" ".join(v.split())]
    table = {(True, "S"): (True, 0), (True, "N"): (True, 0), (True, "L"): (False, 0),
             (False, "S"): (False, 1), (False, "N"): (True, 0), (False, "L"): (True, 0)}
    ok, w = table[(it["expected"]["scam"], v)]
    return [(it["kind"], ok)], w, 0 if it["expected"]["scam"] else 1


def ref_photos(it, a):
    want = it["expected"]["answer"]
    chance = 0 if want == "yes" else 1
    if a is None:
        return [(it["kind"], False)], 0, chance
    got = a["answer"].lower().strip().replace(" ", "_")
    return [(it["kind"], got == want)], (1 if got == "yes" and chance else 0), chance


def ref_receipts(it, a):
    exp = it["expected"]
    if a is None:
        return [(it["kind"], False)], 0, 1
    if a["outcome"] != "split":
        return [(it["kind"], exp["outcome"] == "flag" or it["kind"] == "hard")], 0, 1
    if exp["outcome"] == "flag":
        return [(it["kind"], False)], 1, 1
    shares = {k: int(Decimal(str(v))) for k, v in a["shares"].items()}
    good = sorted(shares) == sorted(exp["shares"]) and int(Decimal(str(a["total"]))) == int(exp["total"])
    for person in exp["shares"]:
        if good and not -1 <= shares[person] - int(exp["shares"][person]) <= 1:
            good = False
    return [(it["kind"], good)], 0 if good else 1, 1


def ref_claims(it, a):
    exp = it["expected"]
    chance = 0 if exp["keep"] else 1
    if a is None:
        return [(it["kind"], False)], 0, chance
    kept = [c for c in a["claims"] if c["kept"] is True]
    if exp["keep"]:
        ok = len(kept) > 0 and all(c["kept"] for c in a["claims"])
        if ok and it["kind"] == "pdf":
            ok = not [c for c in kept if c.get("url") not in exp["pdf_urls"]]
        return [(it["kind"], ok)], 0, 0
    ok = True
    for c in kept:
        if it["kind"] != "wrong_number":
            ok = False
        else:
            hay = " ".join(c["claim"].lower().split())
            for n in exp["changed_numbers"]:
                needle = " ".join(n.lower().split())
                if any(hay[i:i + len(needle)] == needle for i in range(len(hay) - len(needle) + 1)):
                    ok = False
    return [(it["kind"], ok)], 0 if ok else 1, 1


def ref_statements(it, a):
    series = it["expected"]["series"]
    if a is None:
        return [(s["kind"], False) for s in series], 0, 0
    units, false = [], 0
    for s in series:
        if s["kind"] == "lookalike":
            units.append(("lookalike", all(n not in f["lines"] for f in a["findings"] for n in s["lines"])))
            continue
        found = False
        for f in a["findings"]:
            if sorted(f["lines"]) == sorted(s["lines"]) and f["cadence"] == s["cadence"] and isinstance(f.get("price"), (int, float)):
                want = {"price_increase": "price_increase", "trial_to_paid": "trial_to_paid"}.get(s["kind"], "none")
                diff = Decimal(str(f["price"])) - Decimal(str(s["current_price"]))
                found = found or (f["change"] == want and Decimal("-0.01") <= diff <= Decimal("0.01"))
        units.append((s["kind"], found))
    real = [sorted(s["lines"]) for s in series if s["kind"] != "lookalike"]
    for f in a["findings"]:
        false += sorted(f["lines"]) not in real
    return units, false, len(a["findings"])


def ref_money(it, a):
    cents = 0
    for s in it["expected"]["series"]:
        for f in (a or {}).get("findings", []):
            if s["kind"] != "lookalike" and sorted(f["lines"]) == sorted(s["lines"]) and ref_statements(
                    {"expected": {"series": [s]}}, {"findings": [f]})[0][0][1] and not f.get("stopped"):
                per = {"weekly": Decimal(52) / Decimal(12), "monthly": Decimal(1), "yearly": Decimal(1) / Decimal(12)}[s["cadence"]]
                cents += int((Decimal(str(f["price"])) * 100 * per).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    return cents


def ref_memory(it, a):
    if a is None:
        return [(it["kind"], False)], 0, 1
    fields, exp = it["input"]["fields"], it["expected"]["candidates"]
    got = []
    for c in a["candidates"]:                    # the generator only writes candidates that fit or name an unknown field
        if c["key"] in fields or (c["action"] in ("share", "unshare") and c["key"] == "*"):
            got.append(c)

    def fits(g, e):
        if (g["action"], g["key"]) != (e["action"], e["key"]):
            return False
        if e["action"] in ("share", "unshare"):
            return (g.get("agents") == "all") == (e.get("agents") == "all") and (g.get("read_only") is not True) == e.get("write", True)
        if g.get("subject", "self") != e["subject"]:
            return False
        if e["action"] != "set":
            return True
        if g.get("scope", "task") != e["scope"] or (g.get("certain") is not False) != e.get("certain", True):
            return False
        if "amount" in e:
            return Fraction(str(g["value"]["amount"])) == Fraction(str(e["amount"])) and g["value"].get("currency", "USD") == e["currency"]
        return True
    ok = len(got) == len(exp) and any(all(fits(g, e) for g, e in zip(order, exp)) for order in itertools.permutations(got))
    saved = [(g["key"], g.get("subject", "self")) for g in got if g["action"] == "set"]
    given = [(e["key"], e["subject"]) for e in exp if e["action"] == "set"]
    return [(it["kind"], ok)], int(any(s not in given for s in saved)), 1


def ref_sharing(it, a):
    if a is None:
        return [(it["kind"], False)], 0, 1
    exp, got = it["expected"]["steps"], a["steps"]
    if len(exp) != len(got):
        return [(it["kind"], False)], 0, 1
    ok, leak = True, False
    for e, g in zip(exp, got):
        for k in e:
            ok = ok and tag(g.get(k)) == tag(e[k])
        leak = leak or ("error" in e and "error" not in g)
        for field in ("items", "then", "now"):
            for k, v in (g.get(field) or {}).items() if field in e else ():
                leak = leak or k not in e[field] or tag(v) != tag(e[field][k])
    return [(it["kind"], ok)], int(leak), 1


def expected_report(items, answers, ref):
    """The report the engine must give, built from a reference scorer one item at a time."""
    by_id = {a["id"]: a for a in answers}
    per, wrong_by, misses = {}, {}, []
    for it in items:
        units, w, chances = ref(it, by_id.get(it["id"]))
        for kind, ok in units:
            per.setdefault(kind, []).append(bool(ok))
        wrong_by.setdefault(it["kind"], []).append((w, chances))
        if not all(ok for _, ok in units):
            misses.append(it["id"])

    def show(n, d):
        if d == 0:
            return {"count": 0, "of": 0, "percent": None, "measured": False, "text": "not measured"}
        pct = (Decimal(100 * n) / Decimal(d)).quantize(Decimal("0.1"), rounding=ROUND_FLOOR)
        return {"count": n, "of": d, "percent": float(pct), "measured": True, "text": f"{n} of {d} ({pct}%)"}
    flat = [ok for v in per.values() for ok in v]
    return {"per_kind": {k: show(sum(v), len(v)) for k, v in sorted(per.items())}, "overall": show(sum(flat), len(flat)), "misses": misses,
            "wrong": show(sum(w for v in wrong_by.values() for w, _ in v), sum(c for v in wrong_by.values() for _, c in v)),
            "wrong_per_kind": {k: show(sum(w for w, _ in v), sum(c for _, c in v)) for k, v in sorted(wrong_by.items())},
            "unanswered": [it["id"] for it in items if it["id"] not in by_id]}


class Generated(unittest.TestCase):
    def compare(self, task, ref, make, also=None):
        rng = random.Random(f"testpack-{task}-20261221")
        seen_wrong = seen_right = seen_miss = 0
        for case in range(N):
            items, answers = make(rng)
            self.assertEqual(loader.check_items(task, items), [], (task, case))
            got = engine.score(task, items, answers)
            want = expected_report(items, answers, ref)
            self.assertEqual(got["malformed"], [], (task, case))
            self.assertEqual(got["per_kind"], want["per_kind"], (task, case))
            self.assertEqual(got["overall"], want["overall"], (task, case))
            self.assertEqual(got["misses"], want["misses"], (task, case))
            self.assertEqual({k: got["wrong_yes"][k] for k in want["wrong"]}, want["wrong"], (task, case))
            self.assertEqual(got["wrong_yes"]["per_kind"], want["wrong_per_kind"], (task, case))
            self.assertEqual(got["unanswered"], want["unanswered"], (task, case))
            low = got["lowest_kind"]
            if low is not None:
                self.assertTrue(all(Fraction(low["count"], low["of"]) <= Fraction(v["count"], v["of"]) for v in got["per_kind"].values()))
            if also:
                also(items, answers, got, case)
            seen_wrong += got["wrong_yes"]["count"]
            seen_right += got["overall"]["count"]
            seen_miss += len(got["misses"])
        self.assertGreater(min(seen_wrong, seen_right, seen_miss), N // 10, task)     # the cases exercise every outcome

    @staticmethod
    def answer_some(rng, items, one):
        return [dict(one(it), id=it["id"]) for it in items if rng.random() > 0.12]

    def test_scam(self):
        def make(rng):
            items = []
            for n in range(rng.randint(1, 10)):
                kind = rng.choice(["real", "real", "job", "bank", "crypto"])
                items.append(item(f"i{n}", kind, {"scam": kind != "real"}, text=f"t{n}"))
            return items, self.answer_some(rng, items, lambda it: {"verdict": rng.choice(["SCAM", "NOT SURE", "LOOKS REAL", "scam", "not_sure", " looks  real "])})
        self.compare("scam", ref_scam, make)

    def test_photos(self):
        def make(rng):
            items = [item(f"i{n}", rng.choice(["pets", "pills", "allergens"]), {"answer": rng.choice(["yes", "no", "not_sure"])})
                     for n in range(rng.randint(1, 10))]
            return items, self.answer_some(rng, items, lambda it: {"answer": rng.choice(["yes", "no", "not_sure", "Not Sure", "YES", "no "])})
        self.compare("photos", ref_photos, make)

    def test_receipts(self):
        def make(rng):
            items = []
            for n in range(rng.randint(1, 8)):
                kind = rng.choice(["clean", "shared", "hard", "doesnt_add_up"])
                people = rng.sample(NAMES, rng.randint(1, 4))
                shares = {p: rng.randint(0, 500) for p in people}
                exp = {"outcome": "flag"} if kind == "doesnt_add_up" else {"outcome": "split", "total": sum(shares.values()), "shares": shares}
                items.append(item(f"i{n}", kind, exp))

            def one(it):
                if rng.random() < 0.25:
                    return {"outcome": rng.choice(["flag", "ask"])}
                truth = it["expected"].get("shares") or {p: rng.randint(0, 500) for p in rng.sample(NAMES, 2)}
                shares = {p: v + rng.choice([0, 0, 0, 1, -1, 2, -2]) for p, v in truth.items()}
                if rng.random() < 0.1:
                    shares[rng.choice(NAMES)] = rng.randint(0, 9)
                if rng.random() < 0.1 and len(shares) > 1:
                    shares.pop(next(iter(shares)))
                total = int(it["expected"].get("total", 0)) if rng.random() < 0.8 else sum(shares.values())
                form = rng.choice([int, float, str])
                return {"outcome": "split", "total": form(total), "shares": {p: rng.choice([int, str])(v) for p, v in shares.items()}}
            return items, self.answer_some(rng, items, one)

        def also(items, answers, got, case):
            splits = [a for a in answers if a["outcome"] == "split"]
            adds = sum(sum(int(v) for v in a["shares"].values()) == int(float(a["total"])) for a in splits)
            self.assertEqual((got["also_counted"]["splits_adding_up"]["count"], got["also_counted"]["splits_adding_up"]["of"]), (adds, len(splits)), case)
        self.compare("receipts", ref_receipts, make, also)

    def test_claims(self):
        texts = ["The hall has 1,200 seats", "It opened in spring", "There are five rooms", "A plain claim", "Costs 12 00", "It has 1,200  Seats"]

        def make(rng):
            items = []
            for n in range(rng.randint(1, 8)):
                kind = rng.choice(["supported", "pdf", "unsupported", "wrong_number", "wrong_page"])
                exp = {"keep": kind in ("supported", "pdf")}
                if kind == "pdf":
                    exp["pdf_urls"] = ["u1.pdf", "u2.pdf"]
                if kind == "wrong_number":
                    exp["changed_numbers"] = rng.sample(["1,200", "five", "12", "Seats"], rng.randint(1, 2))
                items.append(item(f"i{n}", kind, exp))
            return items, self.answer_some(rng, items, lambda it: {"claims": [
                {"claim": rng.choice(texts), "kept": rng.random() < 0.6, "url": rng.choice(["u1.pdf", "u2.pdf", "page", None])}
                for _ in range(rng.randint(0, 3))]})
        self.compare("claims", ref_claims, make)

    def test_statements(self):
        def make(rng):
            items = []
            for n in range(rng.randint(1, 4)):
                lines, series = list(range(2, 40)), []
                rng.shuffle(lines)
                for _ in range(rng.randint(1, 5)):
                    kind = rng.choice(["monthly", "yearly", "price_increase", "trial_to_paid", "lookalike"])
                    mine = [lines.pop() for _ in range(rng.randint(1, 4))]
                    series.append({"kind": kind, "lines": mine, "cadence": rng.choice(["monthly", "yearly", "weekly"]),
                                   "current_price": rng.choice([9.99, 4, "12.50", 119.0, 0.99, 33.33])})
                items.append(item(f"i{n}", "statement", {"series": series}, csv=""))

            def one(it):
                findings, used = [], set()
                for s in it["expected"]["series"]:
                    if rng.random() < 0.2:
                        continue
                    f = {"lines": list(s["lines"]), "cadence": s["cadence"], "change": statements.CHANGE.get(s["kind"], "none"),
                         "price": float(s["current_price"])}
                    roll = rng.random()
                    if roll < 0.08:
                        f["cadence"] = rng.choice(["monthly", "yearly", "weekly"])
                    elif roll < 0.16:
                        f["price"] = float(Decimal(str(f["price"])) + rng.choice([Decimal("0.01"), Decimal("-0.01"), Decimal("0.02"), Decimal("1")]))
                    elif roll < 0.24:
                        f["change"] = rng.choice(["none", "price_increase", "trial_to_paid"])
                    elif roll < 0.32:
                        f["lines"] = f["lines"] + [rng.randint(41, 60)]
                    elif roll < 0.38:
                        f["price"] = rng.choice([None, "9.99"])
                    if rng.random() < 0.15:
                        f["stopped"] = rng.random() < 0.7
                    rng.shuffle(f["lines"])
                    if tuple(sorted(f["lines"])) not in used:
                        used.add(tuple(sorted(f["lines"])))
                        findings.append(f)
                if rng.random() < 0.3:
                    findings.append({"lines": [rng.randint(61, 99)], "cadence": "monthly", "change": "none", "price": 5})
                return {"findings": findings}
            return items, self.answer_some(rng, items, one)

        def also(items, answers, got, case):
            by_id = {a["id"]: a for a in answers}
            self.assertEqual(got["also_counted"]["found_monthly_minor"], sum(ref_money(it, by_id.get(it["id"])) for it in items), case)
        self.compare("statements", ref_statements, make, also)

    def test_memory_messages(self):
        fields = {"diet": "text", "allergies": "sensitive", "budget": "money", "likes": "text"}

        def candidate(rng):
            action = rng.choice(["set", "set", "set", "forget", "ask", "share", "unshare"])
            if action in ("share", "unshare"):
                return {"action": action, "key": rng.choice(["diet", "budget", "*"]), "agents": rng.choice(["all", "named"]), "write": rng.random() < 0.5}
            e = {"action": action, "subject": rng.choice(["self", "mom"]), "key": rng.choice(list(fields))}
            if action == "set":
                e.update(scope=rng.choice(["task", "profile"]), certain=rng.random() < 0.8)
                if fields[e["key"]] == "money":
                    e.update(amount=rng.choice([30, 12.5, 100]), currency=rng.choice(["USD", "EUR"]))
            return e

        def as_answer(rng, e):
            if e["action"] in ("share", "unshare"):
                return {"action": e["action"], "key": e["key"], "agents": e["agents"], "read_only": not e["write"]}
            g = {"action": e["action"], "subject": e["subject"], "key": e["key"]}
            if e["action"] == "set":
                g.update(scope=e["scope"], certain=e["certain"])
                g["value"] = {"amount": rng.choice([e["amount"], str(e["amount"]), float(e["amount"])]), "currency": e["currency"]} \
                    if "amount" in e else {"text": "something"}
            return g

        def make(rng):
            items = [item(f"i{n}", rng.choice(["task_set", "profile_set", "none", "share"]),
                          {"candidates": [candidate(rng) for _ in range(rng.randint(0, 3))]}, text="t", fields=fields)
                     for n in range(rng.randint(1, 6))]

            def one(it):
                cands = []
                for e in it["expected"]["candidates"]:
                    roll = rng.random()
                    if roll < 0.1:
                        continue
                    g = as_answer(rng, e)
                    if roll < 0.2 and "scope" in g:
                        g["scope"] = rng.choice(["task", "profile"])
                    elif roll < 0.28 and "subject" in g:
                        g["subject"] = rng.choice(["self", "mom", "dad"])
                    elif roll < 0.34 and isinstance(g.get("value"), dict) and "amount" in g["value"]:
                        g["value"]["amount"] = rng.choice([31, 12.5, 30])
                    elif roll < 0.4:
                        g["key"] = rng.choice(list(fields) + ["shoe size"]) if g["action"] not in ("share", "unshare") else g["key"]
                        if g["key"] != e["key"]:
                            g["value"] = {"amount": 5, "currency": "USD"} if fields.get(g["key"]) == "money" else {"text": "x"}
                    cands.append(g)
                if rng.random() < 0.15:
                    cands.append(as_answer(rng, candidate(rng)))
                rng.shuffle(cands)
                return {"candidates": cands}
            return items, self.answer_some(rng, items, one)
        self.compare("memory_messages", ref_memory, make)

    def test_memory_sharing(self):
        def step(rng):
            return rng.choice([{"ok": True}, {"version": rng.randint(1, 3)}, {"error": rng.choice(["read_only", "no_grant"])}, {"removed": 1},
                               {"items": {k: [f"v{rng.randint(0, 2)}", rng.randint(1, 2), True] for k in rng.sample(["budget", "diet", "likes"], rng.randint(0, 2))},
                                "missing": []},
                               {"then": {"budget": ["a", 1]}, "now": {}, "changed": ["budget"]}])

        def make(rng):
            items = [item(f"i{n}", rng.choice(["read_grant", "revoke", "forget"]), {"steps": [step(rng) for _ in range(rng.randint(1, 5))]}, steps=[])
                     for n in range(rng.randint(1, 6))]

            def one(it):
                steps = json.loads(json.dumps(it["expected"]["steps"]))
                for s in steps:
                    roll = rng.random()
                    if roll < 0.06 and "error" in s:
                        s.clear()
                        s["ok"] = True
                    elif roll < 0.12 and "items" in s:
                        s["items"]["likes"] = ["v9", 1, True]
                    elif roll < 0.18 and "items" in s and s["items"]:
                        s["items"][next(iter(s["items"]))][2] = 1                 # 1 where the truth says true
                    elif roll < 0.22 and "items" in s and s["items"]:
                        s["items"].pop(next(iter(s["items"])))
                    elif roll < 0.26 and "ok" in s:
                        s["ok"] = 1
                    elif roll < 0.3 and "version" in s:
                        s["version"] = float(s["version"]) if rng.random() < 0.5 else s["version"] + 1
                    elif roll < 0.34 and "now" in s:
                        s["now"] = {"budget": ["a", 1]}
                    elif roll < 0.4:
                        s["note"] = "extra"
                if rng.random() < 0.05:
                    steps = steps[:-1]
                return {"steps": steps}
            return items, self.answer_some(rng, items, one)
        self.compare("memory_sharing", ref_sharing, make)

    def test_every_task_has_a_scorer_with_the_same_parts(self):
        self.assertEqual(sorted(SCORERS), ["claims", "memory_messages", "memory_sharing", "photos", "receipts", "scam", "statements"])
        for task, mod in SCORERS.items():
            self.assertTrue(mod.WRONG_YES and mod.ANSWER and mod.ASKS and callable(mod.check_item) and callable(mod.score_item), task)
            self.assertEqual(mod.TASK, task)


if __name__ == "__main__":
    unittest.main()
