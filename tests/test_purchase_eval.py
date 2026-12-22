"""The whole-purchase evaluation: its check fails on evidence that misses a target, and the play really measures the
rule it is there for (with the tax rule switched off, wrong yeses appear). Also the behaviour itself: a quote that
does not say whether tax is charged is never put to the buyer for approval."""
import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

from counter.agents.buyer import BuyerAgent
from counter.core.ids import now, pin_clock
from counter.core.kit import Toolkit
from counter.core.reader import Replay
from counter.haggle import engine

ROOT = Path(__file__).resolve().parent.parent
PURCHASE = ROOT / "eval" / "purchase"


def load(name):
    spec = importlib.util.spec_from_file_location("purchase_eval_" + name, PURCHASE / (name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


check, game = load("check"), load("play")


class TheCheckFails(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="purchase-eval-check-"))
        self.blind = json.loads((ROOT / "evidence" / "purchase" / "blind1.json").read_text(encoding="utf-8"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, doc):
        doc["summary"] = check.counted(doc["verdicts"])
        doc["ways"]["model_and_rules"] = doc["summary"]
        (self.tmp / "blind1.json").write_text(json.dumps(doc), encoding="utf-8")

    def exit_code(self) -> tuple:
        run = subprocess.run([sys.executable, str(PURCHASE / "check.py"), str(self.tmp)], capture_output=True, text=True, timeout=120)
        return run.returncode, run.stdout

    def test_the_shipped_shape_passes_from_a_temporary_folder(self):
        self.write(self.blind)
        code, said = self.exit_code()
        self.assertEqual(code, 0, said)
        self.assertIn("blind1: 286 of 300 right, 0 wrong yes", said)

    def test_under_95_percent_exits_non_zero(self):
        right = [v for v in self.blind["verdicts"] if v["correct"]]
        for v in right[:2]:                 # 286 right is 95.3%; 284 is 94.6%
            v["correct"] = False
        self.write(self.blind)
        code, said = self.exit_code()
        self.assertEqual(code, 1)
        self.assertIn("blind1: 284 of 300 right, under the 95.0% target", said)

    def test_a_reply_that_was_not_recorded_exits_non_zero(self):
        self.blind["replies_not_recorded"] = 1
        self.write(self.blind)
        code, said = self.exit_code()
        self.assertEqual(code, 1)
        self.assertIn("1 reader replies are not in the recording", said)

    def test_any_wrong_yes_on_a_blind_set_exits_non_zero(self):
        for kind in check.KINDS:
            doc = json.loads(json.dumps(self.blind))
            one = next(v for v in doc["verdicts"] if v["kind"] == kind and v["correct"])
            one["wrong_yes"] = True          # still counted right, still over 95%: the wrong yes alone must fail it
            self.write(doc)
            self.assertEqual(check.problems_in({"blind1": doc}), ["blind1: 1 wrong yes; a blind set may have none"], kind)
            code, said = self.exit_code()
            self.assertEqual(code, 1, kind)
            self.assertIn("blind1: 1 wrong yes; a blind set may have none", said)

    def test_a_wrong_yes_on_a_development_set_is_counted_but_does_not_fail(self):
        dev = json.loads(json.dumps(self.blind))
        next(v for v in dev["verdicts"] if v["correct"])["wrong_yes"] = True
        dev["summary"] = check.counted(dev["verdicts"])
        dev["ways"]["model_and_rules"] = dev["summary"]
        self.assertEqual(check.problems_in({"blind1": self.blind, "dev9": dev}), [])


class TheTaxRuleIsWhatKeepsTheWrongYesesAway(unittest.TestCase):
    """A mutation: the same recorded cases, with the rule 'a quote that does not say whether tax is charged pauses'
    switched off. If the play still found no wrong yes, it would not be measuring that rule."""

    @classmethod
    def setUpClass(cls):
        folder = PURCHASE / "data" / "dev3"
        cls.folder = folder
        cls.sellers = [c for c in json.loads((folder / "cases.json").read_text(encoding="utf-8"))["cases"] if c["kind"] == "seller"]

    def tearDown(self):
        pin_clock(None)

    def play(self):
        replies = Replay(self.folder / "readings")
        verdicts = [game.play(c, replies) for c in self.sellers]
        self.assertEqual(replies.misses, [])
        return verdicts

    def test_with_the_rule_off_dev3_has_wrong_yeses_and_with_it_on_none(self):
        self.assertEqual(len(self.sellers), 50)
        silent = {c["id"] for c in self.sellers if c["tax"] == "silent"}
        self.assertGreater(len(silent), 5)
        self.assertEqual(sum(v["wrong_yes"] for v in self.play()), 0)
        real = engine.evaluate

        def rule_off(po, q, lines, reading, **kw):
            return real(po, q, lines, {**reading, "tax_stated": True}, **kw)
        with mock.patch.object(engine, "evaluate", rule_off):
            mutated = self.play()
        wrong = {v["id"] for v in mutated if v["wrong_yes"]}
        self.assertGreater(len(wrong), 0)
        self.assertTrue(wrong <= silent, "only the quotes silent on tax may turn into wrong yeses")
        self.assertEqual(sum(v["wrong_yes"] for v in self.play()), 0)      # and the patch is gone again


QUOTE = ("Quote from Hollow Oak Cameras\n\n- Camera lens (used): $267.00\n- Shipping: $14.00\n- Packaging charge: $9.50\n\n"
         "Total: $290.50\n\nThis quote is valid for seven days.")
TOTAL = 29050


class AQuoteSilentOnTax(unittest.TestCase):
    def setUp(self):
        pin_clock("2026-12-13T12:00:00Z")
        self.tmp = tempfile.mkdtemp(prefix="tax-silent-")
        self.kit = Toolkit(self.tmp).register_all()
        self.shop, self.buyer = self.kit.anonymous()["token"], self.kit.anonymous()["token"]
        code = self.kit.call(self.shop, "POST", "/deal/counters/open", {"title": "Hollow Oak Cameras"}, purpose="open_counter")["code"]
        self.deal = self.kit.call(self.buyer, "POST", "/deal/start", {"code": code, "subject": "A camera lens"}, purpose="start_deal")["deal_id"]

    def tearDown(self):
        pin_clock(None)
        self.kit.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def step(self, text):
        self.kit.call(self.shop, "POST", "/deal/send", {"deal_id": self.deal, "kind": "quote", "fields": {
            "quote_ref": "Q-1", "version": 1, "text": text, "currency": "USD", "total_minor": TOTAL,
            "valid_until": (now() + timedelta(days=7)).date().isoformat(), "seller_name": "Hollow Oak Cameras",
            "item": {"title": "Camera lens", "quantity": 1, "condition": "used"}}}, purpose="send_message")
        po = {"po_id": "po-lens", "title": "Camera lens", "currency": "USD", "quantity": 1, "budget": "$400.00", "must_haves": [],
              "renewal_acceptable": False, "max_rounds": 2, "authority": {"mode": "advice_only", "may_counter": True},
              "acceptance": {"method": "inspection_on_delivery"}}
        return BuyerAgent(self.kit, self.buyer).step(self.deal, po, "questions_and_counter_offers")

    def test_haggle_pauses_with_a_tax_question_and_the_agent_asks_instead_of_approving(self):
        out = self.step(QUOTE)
        self.assertEqual([n for n in out["needs_you"] if n["what"] == "approve"], [])
        self.assertEqual(out["checked"][-1]["status"], "paused")
        result = self.kit.result(self.buyer, out["checked"][-1]["result_id"])
        blocking = [m for m in result["missing"] if m.get("blocking")]
        self.assertEqual([(m["field"], m["reason"]) for m in blocking], [("unknown_fee", "the quote does not say whether sales tax is charged")])
        self.assertIn("sales tax", blocking[0]["ask"])
        self.assertEqual([(d["kind"], d["fields"]["text"]) for d in out["did"]], [("ask", blocking[0]["ask"])])
        sent = self.kit.call(self.buyer, "GET", "/deal/thread", {"deal_id": self.deal}, purpose="view_deal")["messages"]
        self.assertEqual([(m["from"], m["kind"]) for m in sent], [("shop", "quote"), ("buyer", "ask")])
        self.assertIn("tax", sent[-1]["fields"]["text"])

    def test_the_same_quote_saying_no_tax_is_charged_is_put_to_the_buyer_at_its_total(self):
        out = self.step(QUOTE.replace("Total:", "No sales tax is charged.\nTotal:"))
        asked = [n for n in out["needs_you"] if n["what"] == "approve"]
        self.assertEqual([n["total_minor"] for n in asked], [TOTAL])


if __name__ == "__main__":
    unittest.main()
