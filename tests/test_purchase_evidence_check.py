"""The whole-purchase evidence check counts every total again from the verdicts, so a summary edited by hand fails."""
from __future__ import annotations

import contextlib
import copy
import importlib.util
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("purchase_evidence_check", ROOT / "eval" / "purchase" / "check.py")
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)


def evidence(right=96, cases=100) -> dict:
    """One blind set: `cases` verdicts of each kind, `right` of them correct, none a wrong yes."""
    verdicts = [{"id": f"{kind[0]}{n}", "kind": kind, "correct": n < right, "wrong_yes": False} for kind in check.KINDS for n in range(cases)]
    summary = check.counted(verdicts)
    return {"blind1": {"replies_not_recorded": 0, "verdicts": verdicts, "summary": summary,
                       "ways": {"rules_only": copy.deepcopy(summary), "model_only": copy.deepcopy(summary), "model_and_rules": copy.deepcopy(summary)}}}


class TheCheck(unittest.TestCase):
    def test_honest_evidence_passes_and_a_low_score_fails(self):
        self.assertEqual(check.problems_in(evidence()), [])
        self.assertEqual(check.problems_in(evidence(right=94)), ["blind1: 282 of 300 right, under the 95.0% target"])

    def test_an_all_edited_by_hand_fails_the_check(self):
        doc = evidence(right=94)            # really 282 of 300
        doc["blind1"]["summary"]["all"]["correct"] = 290
        got = check.problems_in(doc)
        self.assertIn("blind1: the all summary does not match its verdicts", got)
        self.assertIn("blind1: 282 of 300 right, under the 95.0% target", got)          # judged on what the verdicts say, not on the edit
        doc = evidence()
        doc["blind1"]["summary"]["all"]["wrong_yes"] = 3
        self.assertEqual(check.problems_in(doc), ["blind1: the all summary does not match its verdicts"])

    def test_the_three_ways_are_checked_too(self):
        doc = evidence()
        doc["blind1"]["ways"]["model_and_rules"]["all"]["correct"] += 1
        self.assertEqual(check.problems_in(doc), ["blind1: the model_and_rules totals do not match the verdicts"])
        doc = evidence()
        doc["blind1"]["ways"]["rules_only"]["all"]["correct"] -= 5
        self.assertEqual(check.problems_in(doc), ["blind1: the rules_only totals are not the sum of their kinds"])
        doc = evidence()
        doc["blind1"]["ways"]["model_and_rules"]["seller"]["wrong_yes"] = 1
        self.assertIn("blind1: the model_and_rules totals do not match the verdicts", check.problems_in(doc))

    def test_the_command_fails_on_edited_files_and_passes_on_the_stored_evidence(self):
        tmp = Path(tempfile.mkdtemp(prefix="purchase-check-"))
        try:
            doc = evidence()
            doc["blind1"]["summary"]["all"]["correct"] = 300
            (tmp / "blind1.json").write_text(json.dumps(doc["blind1"]), encoding="utf-8")
            (tmp / "claims.json").write_text("[]", encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(check.main(tmp), 1)
            self.assertIn("the all summary does not match its verdicts", out.getvalue())
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(check.main(), 0)       # the evidence shipped in this repository
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
