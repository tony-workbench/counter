"""Recall Check rules (pure functions): identifier comparison, code parsing, decisions, wording guard."""
from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

from counter.recallcheck import engine, sources
from sample_recallcheck import entered, fixture_specs

ROOT = Path(__file__).resolve().parents[1]


def notice(src, number):
    for r in entered.records(src):
        n = sources.normalize(src, r)
        if n["notice_number"] == number:
            return n
    raise AssertionError(number)


class Identifiers(unittest.TestCase):
    def test_exact_and_case(self):
        self.assertEqual(engine.relation("bh-12", "BH-12")[0], "exact")
        self.assertEqual(engine.relation("KX-200", "KX-200")[0], "exact")

    def test_similar_model_is_never_exact(self):
        self.assertEqual(engine.relation("KX-2000", "KX-200"), ("near", "suffix"))
        self.assertEqual(engine.relation("PB-310", "PB-310X"), ("near", "suffix"))
        self.assertEqual(engine.relation("KX-2OO", "KX-200"), ("near", "look_alike"))

    def test_leading_zero_kept(self):
        self.assertEqual(engine.relation("457", "0457"), ("near", "leading_zero"))
        values, meta = engine.normalize_label({"lot": "0457", "model": "PB-310X"})
        self.assertEqual(values["lot"], "0457")
        self.assertEqual(values["model"], "PB-310X")
        self.assertEqual(meta["lot"]["raw"], "0457")

    def test_separators_only_when_notice_allows(self):
        self.assertEqual(engine.relation("BH12", "BH-12", False), ("near", "separators"))
        self.assertEqual(engine.relation("BH12", "BH-12", True)[0], "exact")

    def test_redaction(self):
        r = engine.redact({"serial": "104233", "vin": "FICTDEMO000000001", "model": "X"})
        self.assertEqual(r["serial"], "**4233")
        self.assertTrue(r["vin"].endswith("0001") and "FICT" not in r["vin"])


class Codes(unittest.TestCase):
    def test_reliable_range(self):
        c = engine.parse_codes("Lot codes 2307 through 2312", "Description")
        self.assertEqual((c[0]["op"], c[0]["values"], c[0]["reliable"]), ("range", ["2307", "2312"], True))

    def test_unparseable_ranges_go_to_manual_review(self):
        for text in ("lot codes 23A1 through 24C9", "lots 2401-09 are affected"):
            c = engine.parse_codes(text, "Description")
            self.assertEqual(c[0]["op"], "unparsed")
            self.assertFalse(c[0]["reliable"])

    def test_dates(self):
        self.assertEqual(str(engine.parse_date("06/30/2027")[0]), "2027-06-30")
        a, b = engine.parse_date("2026-03")
        self.assertEqual((str(a), str(b)), ("2026-03-01", "2026-03-31"))
        self.assertIsNone(engine.parse_date("garbage"))

    def test_every_fixture_quote_is_exact(self):
        for src in sources.REGISTRY:
            for r in entered.records(src):
                n = sources.normalize(src, r)
                for cond in engine.notice_conditions(n):
                    a, b = cond["text_range"]
                    self.assertEqual(n["fields"][cond["source_field"]][a:b], cond["quote"], (n["notice_number"], cond))


class Matching(unittest.TestCase):
    def test_child_product_states(self):
        n = notice("cpsc_recalls", "FICT-CPSC-26C-001")
        self.assertEqual(engine.match({"brand": "Pebblecart", "model": "PB-310", "lot": "2309"}, n, "child_product")["verdict"], "matches")
        no_lot = engine.match({"brand": "Pebblecart", "model": "PB-310"}, n, "child_product")
        self.assertEqual(no_lot["verdict"], "possible")
        self.assertIn("missing", [r["state"] for r in no_lot["conditions"]])
        self.assertEqual(engine.match({"brand": "Pebblecart", "model": "PB-310", "lot": "2401"}, n, "child_product")["verdict"], "differs")

    def test_vehicle_never_matches_from_a_model_level_notice(self):
        n = notice("nhtsa_recalls", "FICT-NHTSA-26V-001")
        c = engine.match({"make": "FICTORA", "model": "VELA", "model_year": "2024"}, n, "vehicle")
        self.assertEqual(c["verdict"], "possible")
        self.assertTrue(c["model_level_only"])

    def test_decide(self):
        self.assertEqual(engine.decide("child_product", [], [{"source": "cpsc_recalls", "reason": "stale"}]), "incomplete")
        self.assertEqual(engine.decide("child_product", [], []), "no_match")
        self.assertEqual(engine.decide("cosmetic", [], []), "incomplete")


class Wording(unittest.TestCase):
    def test_guard_catches_safety_claims(self):
        bad = ["This item is safe.", "It was never recalled", "No recalls exist for it", "not recalled", "recall-free",
               "Your item is not affected", "There is no recall for this model"]
        for s in bad:
            self.assertTrue(engine.guard([s]), s)
        for s in ["No match this time", "Matches the notice", "this is not a statement about the item's history"]:
            self.assertFalse(engine.guard([s]), s)

    def test_no_match_summary_is_not_a_safety_claim(self):
        checked = [{"source": "cpsc_recalls", "title": "CPSC", "snapshot_at": fixture_specs.SNAPSHOT_AT, "coverage": "x"}]
        s = engine.compose_summary("no_match", [], checked, [], {"category": "child_product", "model": "ZZ-1"}, "child_product")
        self.assertFalse(engine.guard([s]))
        self.assertIn("not a statement", s)


class Content(unittest.TestCase):
    def test_fixtures_are_fictional_and_shaped_like_the_apis(self):
        for name, key in (("cpsc_recalls.json", None), ("nhtsa_recalls.json", "results"), ("openfda_food_enforcement.json", "results")):
            doc = json.loads((ROOT / "eval" / "recallcheck" / "fixtures" / name).read_text())
            self.assertTrue(doc["_fixture"]["fictional"])
            self.assertFalse(doc["_fixture"]["live"])
            self.assertTrue(doc["_fixture"]["snapshot_at"])
            body = doc["response"]
            recs = body if key is None else body[key]
            self.assertTrue(recs)
            text = json.dumps(recs)
            self.assertNotRegex(text, r"https?://(?![a-z.]*\.example)(?!www\.nhtsa\.gov)(?!www\.cpsc\.gov)(?!www\.fda\.gov)(?!www\.fsis)")
            self.assertTrue(all("FICT-" in json.dumps(r) for r in recs))

    def test_no_cjk_anywhere_in_recallcheck_files(self):
        ranges = [(0x3000, 0x303F), (0x3400, 0x4DBF), (0x4E00, 0x9FFF), (0xFF00, 0xFFEF)]
        cjk = re.compile("[" + "".join(chr(a) + "-" + chr(b) for a, b in ranges) + "]")
        dirs = ["counter/recallcheck", "site/recallcheck", "skills/recallcheck", "eval/recallcheck", "docs/recallcheck", "evidence/recallcheck"]
        files = [p for d in dirs for p in (ROOT / d).rglob("*") if p.is_file() and p.suffix in (".py", ".md", ".json", ".js", ".html", ".sh", ".css")]
        files += list((ROOT / "tests").glob("test_recallcheck_*.py"))
        for p in files:
            self.assertIsNone(cjk.search(p.read_text(encoding="utf-8")), str(p))


if __name__ == "__main__":
    unittest.main()
