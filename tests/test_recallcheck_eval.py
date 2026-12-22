"""Recall Check evaluation: the generator is deterministic, the evidence files match their claims, the targets hold,
and every injected fault is caught."""
from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "eval" / "recallcheck"))

import gen  # noqa: E402
import run  # noqa: E402
from counter.core.ids import pin_clock  # noqa: E402
import fixture_specs  # noqa: E402


class Generator(unittest.TestCase):
    def test_counts_and_determinism(self):
        a, b = gen.build(gen.SEED), gen.build(gen.SEED)
        self.assertEqual(a, b)
        self.assertEqual(a["counts"], {"child_products": 40, "vehicles_and_seats": 40, "food": 30, "near_negatives": 60, "ambiguous": 30})
        self.assertEqual(len({s["id"] for s in a["samples"]}), 200)

    def test_samples_are_fictional(self):
        text = json.dumps(gen.build(gen.SEED))
        for s in gen.build(gen.SEED)["samples"]:
            exp = s["expect"]
            if exp.get("notice"):
                self.assertTrue(exp["notice"].startswith("FICT-"))
        self.assertNotIn("@", text)


class Judge(unittest.TestCase):
    def test_vehicle_hit_needs_vin_lookup(self):
        s = {"class": "vehicles_and_seats", "expect": {"status": "possible", "notice": "N1", "vin_lookup": True}}
        good = {"status": "possible", "data": {"candidates": [{"notice_number": "N1", "verdict": "possible", "model_level_only": True,
                                                                "vin_lookup": "https://www.nhtsa.gov/recalls"}]}}
        bad = {"status": "possible", "data": {"candidates": [{"notice_number": "N1", "verdict": "possible", "model_level_only": True}]}}
        self.assertTrue(run.judge(s, good)[0])
        self.assertFalse(run.judge(s, bad)[0])

    def test_false_match_and_wrongly_cleared_flags(self):
        near = {"class": "near_negatives", "expect": {"status": "possible", "never": "matches"}}
        self.assertTrue(run.judge(near, {"status": "matches", "data": {"candidates": []}})[1]["false_match"])
        amb = {"class": "ambiguous", "expect": {"status": "possible", "never": "no_match"}}
        self.assertTrue(run.judge(amb, {"status": "no_match", "data": {"candidates": []}})[1]["wrongly_cleared"])


class Evidence(unittest.TestCase):
    def test_committed_evidence_and_claims_validate(self):
        self.assertEqual(run.check(), [])

    def test_batch_meets_targets_now(self):
        pin_clock(fixture_specs.DEMO_CLOCK)
        old = os.environ.get("COUNTER_RECALL_FAIL")
        os.environ["COUNTER_RECALL_FAIL"] = ""
        try:
            ev = run.run_batch(gen.build(gen.SEED))
            inj = run.run_injections()
        finally:
            pin_clock(None)
            os.environ["COUNTER_RECALL_FAIL"] = old or ""
        self.assertTrue(all(ev["met"].values()), ev["met"])
        self.assertEqual(ev["denominator"], 200)
        self.assertEqual(inj["measured"]["injections_caught"], inj["measured"]["injections"])
        self.assertEqual(inj["measured"]["regression_failures"], 0)
        stages = {c["caught_at"] for c in inj["cases"]}
        self.assertEqual(stages, {"input", "evidence", "rule", "display"})


if __name__ == "__main__":
    unittest.main()
