"""Photo Check reads a photo twice: a name, an ingredient list or a medicine counts only when both readings give it, a
yes needs both readings to give a yes, and a difference is a question that carries both readings."""
from __future__ import annotations

import base64
import copy
import random
import shutil
import tempfile
import unittest

from counter.core import outbound
from counter.core.ids import pin_clock
from counter.core.kit import Toolkit
from counter.core.model import ModelMalformed, ModelTimeout
from counter.photocheck import engine
from counter.photocheck.service import PRODUCT

JPEG = b"\xff\xd8\xff\xe0" + b"photo-bytes" * 8
PHOTO = base64.b64encode(JPEG).decode()
SEEN = {"parts_enough": ["whole plant"], "parts_visible": ["whole plant"]}


def plant(name, scientific, **more):
    return {"kind": "pets", "pets": {"clear": True, "subjects": [{"type": "plant", "common_names": [name], "scientific": scientific, **SEEN, **more}]}}


LILY = plant("Easter lily", "Lilium longiflorum")
SPIDER = plant("Spider plant", "Chlorophytum comosum")
COOKIE = {"kind": "allergens", "allergens": {"readable": True, "complete": True, "language": "English", "ingredients_text": "Oats, sugar, salt",
                                              "contains_statement": "", "may_contain_statement": "", "ingredients": []}}
MILKY = {"kind": "allergens", "allergens": {**COOKIE["allergens"], "ingredients_text": "Oats, sugar, milk powder, salt",
                                             "contains_statement": "Contains: milk"}}
PILL = {"kind": "pills", "pills": {"readable": True, "product_name": "Advil", "active_ingredients": [{"name": "ibuprofen", "strength": "200 mg"}]}}
LABEL_TEXT = ("Ask a doctor or pharmacist before use if you are taking aspirin for heart attack or stroke, because ibuprofen may decrease "
              "this benefit of aspirin. Ask a doctor before use if you are taking a blood thinning (anticoagulant) or steroid drug.")
MINE = {"pet": "cat", "allergies": ["milk"], "medicines": ["aspirin"], "label_text": LABEL_TEXT}


class Twice:
    """A stand-in reader for the photo: one reply for the first reading, one for the second (task ending "#2")."""
    name, sent_to = "twice", "stand-in at reader.test"

    def __init__(self, first, second):
        self.first, self.second, self.tasks = first, second, []

    def read(self, task, instructions, text="", images=()):
        self.tasks.append(task)
        if not task.startswith(engine.READ_TASK):
            raise ModelTimeout("only the photo is scripted")
        reply = self.second if task.endswith("#2") else self.first
        if isinstance(reply, Exception):
            raise reply
        return copy.deepcopy(reply)


class Base(unittest.TestCase):
    def setUp(self):
        pin_clock("2026-12-21T12:00:00Z")
        self.tmp = tempfile.mkdtemp(prefix="pc2-")
        self.kit = Toolkit(self.tmp, model=Twice(LILY, LILY)).register(PRODUCT)
        self.me = self.kit.anonymous()["token"]
        self.ws = self.kit.session(self.me)["workspace_id"]

    def tearDown(self):
        pin_clock(None)
        self.kit.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def check(self, first, second, **payload):
        self.reader = self.kit.model = Twice(first, second)
        return self.kit.call(self.me, "POST", "/photocheck/check", {"photo_base64": PHOTO, **MINE, **payload}, purpose="check_product_safety")

    def pick(self, res, n):
        """Send the n-th choice exactly as a page's button would."""
        return self.kit.call(self.me, "POST", "/photocheck/check", {**MINE, **res["missing"][0]["choices"][n]["send"]}, purpose="check_product_safety")

    def typed(self, shows):
        return self.kit.call(self.me, "POST", "/photocheck/check", {**MINE, "shows": shows}, purpose="check_product_safety")["data"]["answer"]


class BothReadingsAgree(Base):
    def test_the_answer_is_as_for_one_reading_and_two_requests_are_written_down(self):
        for reply, answer in ((LILY, "NO"), (SPIDER, "YES"), (COOKIE, "YES"), (MILKY, "NO"), (PILL, "NO")):
            r = self.check(reply, reply)
            self.assertEqual((r["data"]["answer"], r["data"]["photo"]["readings"], r["data"]["shows"]), (answer, 2, {"kind": reply["kind"], **reply[reply["kind"]]}))
            self.assertNotIn("readings_differ", r["data"])
            self.assertEqual(self.reader.tasks[:2], [engine.READ_TASK, engine.READ_TASK + "#2"])
        rows = outbound.listing(self.kit.db, self.ws, r["result_id"])["requests"]
        self.assertEqual(sorted(row["task"] for row in rows), [engine.READ_TASK, engine.READ_TASK + "#2"])

    def test_letter_case_and_spacing_are_not_a_difference(self):
        other = plant("spider plant", " chlorophytum  COMOSUM ")
        r = self.check(SPIDER, other)
        self.assertEqual((r["status"], r["data"]["answer"], r["data"]["shows"]["subjects"][0]["scientific"]), ("checked", "YES", "Chlorophytum comosum"))
        loud = {"kind": "allergens", "allergens": {**COOKIE["allergens"], "ingredients_text": "OATS,  SUGAR, SALT", "language": "english"}}
        self.assertEqual(self.check(COOKIE, loud)["data"]["answer"], "YES")


class TheSecondReadingDiffers(Base):
    def test_which_plant_it_is(self):
        r = self.check(SPIDER, LILY)
        d, m = r["data"], r["missing"][0]
        self.assertEqual((r["status"], d["answer"], m["field"], m["blocking"]), ("needs_input", "NOT_SURE", "shows", True))
        self.assertEqual(d["readings_differ"], [{"field": "subjects[0].scientific", "readings": ["Chlorophytum comosum", "Lilium longiflorum"]}])
        self.assertEqual((d["shows"]["subjects"][0]["scientific"], d["shows"]["subjects"][0]["common_names"]), ("", []))      # neither reading is used
        self.assertEqual([c["value"] for c in m["choices"]], [{"subjects[0].scientific": "Chlorophytum comosum"}, {"subjects[0].scientific": "Lilium longiflorum"}])
        self.assertEqual([c["send"]["shows"]["subjects"][0]["scientific"] for c in m["choices"]], ["Chlorophytum comosum", "Lilium longiflorum"])
        picked = [self.pick(r, n)["data"] for n in (0, 1)]
        self.assertEqual([(p["answer"], p["read_by"]) for p in picked], [("YES", "typed"), ("NO", "typed")])
        self.assertEqual(self.check(LILY, SPIDER)["data"]["answer"], "NOT_SURE")          # either way round: never a yes, never one reading's no

    def test_what_the_photo_is(self):
        r = self.check(SPIDER, COOKIE)
        self.assertEqual((r["status"], r["data"]["answer"], r["data"]["readings_differ"]), ("needs_input", "NOT_SURE", [{"field": "kind", "readings": ["pets", "allergens"]}]))
        self.assertEqual([c["send"]["shows"]["kind"] for c in r["missing"][0]["choices"]], ["pets", "allergens"])
        self.assertEqual([self.pick(r, n)["data"]["answer"] for n in (0, 1)], ["YES", "YES"])

    def test_an_ingredient_list(self):
        r = self.check(COOKIE, MILKY)
        d = r["data"]
        self.assertEqual((r["status"], d["answer"], sorted(x["field"] for x in d["readings_differ"])), ("needs_input", "NOT_SURE", ["contains_statement", "ingredients_text"]))
        self.assertEqual((d["shows"]["ingredients_text"], d["shows"]["contains_statement"]), ("", ""))
        self.assertEqual([self.pick(r, n)["data"]["answer"] for n in (0, 1)], ["YES", "NO"])

    def test_a_no_rests_only_on_what_both_readings_give(self):
        other = {"kind": "allergens", "allergens": {**MILKY["allergens"], "may_contain_statement": "May contain peanuts"}}
        r = self.check(MILKY, other)                         # both read "Contains: milk"; only the may-contain line differs
        self.assertEqual((r["status"], r["data"]["answer"], r["data"]["quote"]), ("checked", "NO", "Contains: milk"))
        self.assertEqual(r["data"]["readings_differ"], [{"field": "may_contain_statement", "readings": ["", "May contain peanuts"]}])

    def test_a_medicine_and_its_brand(self):
        other = {"kind": "pills", "pills": {**PILL["pills"], "active_ingredients": [{"name": "naproxen", "strength": "220 mg"}]}}
        r = self.check(PILL, other)
        self.assertEqual((r["status"], r["data"]["answer"], r["data"]["shows"]["active_ingredients"]), ("needs_input", "NOT_SURE", []))
        self.assertEqual([c["send"]["shows"]["active_ingredients"] for c in r["missing"][0]["choices"]], [[{"name": "ibuprofen"}], [{"name": "naproxen"}]])
        brand = {"kind": "pills", "pills": {**PILL["pills"], "product_name": "Motrin"}}
        r = self.check(PILL, brand, medicines=["metformin"])
        self.assertEqual((r["status"], r["data"]["answer"], r["data"]["readings_differ"]),
                         ("needs_input", "NOT_SURE", [{"field": "product_name", "readings": ["Advil", "Motrin"]}]))
        strength = {"kind": "pills", "pills": {**PILL["pills"], "active_ingredients": [{"name": "Ibuprofen", "strength": "400 mg"}]}}
        r = self.check(PILL, strength)                        # the same medicine; a strength only one reading gave is dropped, not asked about
        self.assertEqual((r["data"]["answer"], r["data"]["shows"]["active_ingredients"]), ("NO", [{"name": "ibuprofen"}]))

    def test_a_yes_needs_both_readings_to_give_a_yes(self):
        zz = plant("Spider plant", "Chlorophytum comosum", could_also_be=[{"common_names": ["ZZ plant"], "scientific": "Zamioculcas zamiifolia"}])
        blurry = copy.deepcopy(SPIDER)
        blurry["pets"]["clear"] = False
        leaves = plant("Spider plant", "Chlorophytum comosum", parts_visible=["leaves"])
        tagged = {"kind": "allergens", "allergens": {**COOKIE["allergens"], "ingredients": [{"text": "sugar", "allergen": "milk"}]}}
        cut = {"kind": "allergens", "allergens": {**COOKIE["allergens"], "complete": False}}
        for good, doubt in ((SPIDER, zz), (SPIDER, blurry), (SPIDER, leaves), (COOKIE, tagged), (COOKIE, cut)):
            for first, second in ((good, doubt), (doubt, good)):
                r = self.check(first, second)
                self.assertEqual(r["data"]["answer"], "NOT_SURE", (first, second))
            self.assertEqual(self.check(good, good)["data"]["answer"], "YES")

    def test_another_number_of_things_in_the_photo(self):
        two = copy.deepcopy(SPIDER)
        two["pets"]["subjects"].append(LILY["pets"]["subjects"][0])
        r = self.check(SPIDER, two)
        self.assertEqual((r["status"], r["data"]["answer"], r["data"]["readings_differ"][0]["field"], r["data"]["shows"]["subjects"]),
                         ("needs_input", "NOT_SURE", "subjects", []))
        self.assertEqual([self.pick(r, n)["data"]["answer"] for n in (0, 1)], ["YES", "NO"])


class TheSecondReadingFails(Base):
    def test_nothing_is_read_from_one_reading_alone(self):
        for bad in (ModelTimeout("late"), ModelMalformed("junk"), "YES, perfectly safe", [SPIDER], None):
            for first, second in ((SPIDER, bad), (bad, SPIDER)):
                with self.subTest(first=first, second=second):
                    r = self.check(first, second)
                    self.assertEqual((r["status"], r["data"]["answer"], r["data"]["shows"], r["data"]["photo"]["read"], r["missing"][0]["field"]),
                                     ("needs_input", "NOT_SURE", None, False, "shows"))
                    self.assertNotIn("choices", r["missing"][0])

    def test_no_reader_is_as_before(self):
        self.kit.model = None
        r = self.kit.call(self.me, "POST", "/photocheck/check", {"photo_base64": PHOTO, "pet": "cat"}, purpose="check_product_safety")
        self.assertEqual((r["status"], r["data"]["photo"], r["missing"][0]["reason"], sorted(r["missing"][0])),
                         ("needs_input", {"read": False, "why": "no reader is on; the photo was not kept"}, "no photo reader is on",
                          ["ask", "blocking", "field", "reason"]))


class NoDisagreedValueIsEverAccepted(Base):
    """Generated: two readers that each make their own random mistakes about the same photo. The form holds a value
    only when both readings give it, and the answer is never less cautious than either reading alone would give."""
    PLANTS = (("Spider plant", "Chlorophytum comosum"), ("Easter lily", "Lilium longiflorum"), ("Boston fern", "Nephrolepis exaltata"),
              ("ZZ plant", "Zamioculcas zamiifolia"), ("spider plant", "chlorophytum comosum"), ("Sago palm", "Cycas revoluta"))
    LISTS = ("Oats, sugar, salt", "Oats, sugar, milk powder, salt", "oats,  sugar, salt", "Oats, sugar, peanuts")
    CONTAINS = ("", "Contains: milk", "Contains: peanuts", "CONTAINS: MILK")
    MEDS = ("ibuprofen", "naproxen", "Ibuprofen", "aspirin")

    def reading(self, rng):
        kind = rng.choice(("pets", "pets", "allergens", "allergens", "pills"))
        if kind == "pets":
            name, sci = rng.choice(self.PLANTS)
            out = plant(name, sci)
            out["pets"]["clear"] = rng.random() < 0.85
            return out
        if kind == "allergens":
            return {"kind": kind, kind: {**COOKIE["allergens"], "ingredients_text": rng.choice(self.LISTS), "contains_statement": rng.choice(self.CONTAINS),
                                         "complete": rng.random() < 0.85}}
        return {"kind": kind, kind: {"readable": True, "product_name": rng.choice(("Advil", "Aleve", "advil")),
                                     "active_ingredients": [{"name": rng.choice(self.MEDS)}]}}

    def leaves(self, value, path=""):
        if isinstance(value, dict):
            for k, v in value.items():
                yield from self.leaves(v, f"{path}.{k}")
        elif isinstance(value, list):
            for i, v in enumerate(value):
                yield from self.leaves(v, f"{path}[{i}]")
        elif isinstance(value, str) and value:
            yield path, " ".join(value.lower().split())

    def test_random_disagreeing_readers(self):
        rng = random.Random(1213)
        asked = yes = no = 0
        for _ in range(400):
            first, second = self.reading(rng), self.reading(rng)
            r = self.check(first, second)
            got, form = r["data"]["answer"], r["data"]["shows"]
            alone = [self.typed_answer(x) for x in (first, second)]
            mine, theirs = (dict(self.leaves({"kind": x["kind"], **x[x["kind"]]})) for x in (first, second))
            for path, text in self.leaves(form):
                if path == ".kind" and text == "other":
                    continue
                self.assertEqual((mine.get(path), theirs.get(path)), (text, text), (path, first, second))     # in the form only when both say it
            if got == "NO":                                     # a no is never one reading's no
                self.assertEqual(alone, ["NO", "NO"], (first, second))
                no += 1
            if got == "YES":
                self.assertEqual(alone, ["YES", "YES"])
                self.assertNotIn("readings_differ", r["data"])
                yes += 1
            if r["data"].get("readings_differ") and got != "NO":
                self.assertEqual((r["status"], got, len(r["missing"][0]["choices"])), ("needs_input", "NOT_SURE", 2))
                asked += 1
        self.assertGreater(asked, 150)
        self.assertGreater(yes, 5)
        self.assertGreater(no, 20)

    def typed_answer(self, reply):
        """The answer this one reading would give on its own, with the reader out of the way."""
        self.kit.model = Twice(reply, reply)
        return self.kit.call(self.me, "POST", "/photocheck/check", {"photo_base64": PHOTO, **MINE}, purpose="check_product_safety")["data"]["answer"]


if __name__ == "__main__":
    unittest.main()
