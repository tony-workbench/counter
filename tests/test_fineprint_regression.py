"""Replays the append-only Fine Print regression set (eval/fineprint/regression.json)."""
import hashlib
import json
import unittest
from pathlib import Path

from counter.fineprint import engine, textdoc

ROOT = Path(__file__).resolve().parent.parent
REG = ROOT / "eval" / "fineprint" / "regression.json"


def outcome(sentence: str, expect: dict) -> bool:
    doc = textdoc.build([{"page": 1, "kind": "text", "text": "1. Terms\n" + sentence}])
    cards = engine.review(doc)["cards"]
    if expect.get("no_card"):
        return not cards
    hits = [c for c in cards if c["type"] == expect["type"]]
    if "status" in expect:
        hits = [c for c in hits if c["status"] == expect["status"]]
    if "amount_minor" in expect:
        hits = [c for c in hits if any(a.get("minor") == expect["amount_minor"] for a in c["values"]["amounts"])]
    return bool(hits)


class RegressionSetTest(unittest.TestCase):
    def setUp(self):
        self.data = json.loads(REG.read_text())

    def test_append_only(self):
        e = self.data["entries"]
        self.assertEqual([x["n"] for x in e], list(range(1, len(e) + 1)))
        k = self.data["locked_count"]
        self.assertGreaterEqual(len(e), k)
        self.assertEqual(hashlib.sha256(json.dumps(e[:k], sort_keys=True).encode()).hexdigest(), self.data["locked_sha256"],
                         "an existing regression entry was edited or removed; append new entries instead")

    def test_fixed_entries_pass(self):
        failed = [x["n"] for x in self.data["entries"] if x["state"] == "fixed" and not outcome(x["sentence"], x["expect"])]
        self.assertEqual(failed, [])

    def test_open_entries_replay(self):
        for x in self.data["entries"]:
            if x["state"] == "open":
                self.assertIsInstance(outcome(x["sentence"], x["expect"]), bool)


if __name__ == "__main__":
    unittest.main()
