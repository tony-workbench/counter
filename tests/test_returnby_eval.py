"""The Return By evaluation harness: independent spec, deterministic generator, product vs truth, and that the
harness catches a product broken on purpose."""
from __future__ import annotations

import shutil
import sys
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EVAL = ROOT / "eval" / "returnby"


def _load(name):
    """Load eval/returnby/<name>.py under a unique module name (other eval folders use the same file names)."""
    import importlib.util
    key = f"returnby_eval_{name}"
    if key not in sys.modules:
        sp = importlib.util.spec_from_file_location(key, EVAL / f"{name}.py")
        mod = importlib.util.module_from_spec(sp)
        sys.modules[key] = mod
        sp.loader.exec_module(mod)
    return sys.modules[key]


merchants = _load("merchants")
spec = _load("spec")
gen = _load("gen")
run = _load("run")

from counter.core.ids import pin_clock  # noqa: E402


class Spec(unittest.TestCase):
    def test_spec_is_independent_of_the_product(self):
        src = (EVAL / "spec.py").read_text()
        self.assertNotIn("import counter", src)
        self.assertNotIn("from counter", src)

    def test_cross_year_example(self):
        # delivered Dec 20 + 30 days -> Jan 19
        self.assertEqual(spec.calendar_end(date(2026, 12, 20), 30, False), date(2027, 1, 19))
        facts = {"merchant": "maple-row", "order_date": "2026-12-14", "membership": None, "seller_terms": None}
        item = {"rule_category": "cookware", "seller": "first_party", "delivered_on": "2026-12-20"}
        t = spec.label_item(merchants.RULES, facts, item, date(2026, 12, 21))
        self.assertEqual((t["status"], t["final_action"], t["last_date"], t["certainty"]), ("open", "request", "2027-01-19", "confirmed"))

    def test_business_days_skip_weekends_and_holidays(self):
        # Thu Dec 17 2026 + 10 business days skips two weekends and Dec 25 -> Fri Jan 1 is a holiday too -> Jan 4
        self.assertEqual(spec.business_end(date(2026, 12, 17), 10, False), date(2027, 1, 4))

    def test_unstated_parameters_are_conservative(self):
        facts = {"merchant": "brightline", "order_date": "2026-12-01", "membership": None, "seller_terms": None}
        t = spec.label_item(merchants.RULES, facts, {"rule_category": "decor", "seller": "first_party", "delivered_on": "2026-12-04"},
                            date(2026, 12, 5))
        self.assertEqual((t["certainty"], t["final_action"], t["last_date"]), ("conservative", "deliver", "2027-01-02"))

    def test_version_in_force_on_purchase_date(self):
        old = spec.version_key(merchants.RULES, "oakhollow", date(2026, 11, 20), None)
        new = spec.version_key(merchants.RULES, "oakhollow", date(2026, 12, 3), None)
        self.assertEqual((old, new), ("oakhollow-old", "oakhollow-new"))


class Generator(unittest.TestCase):
    def test_deterministic_and_sized(self):
        a, b = gen.build(), gen.build()
        self.assertEqual(a, b)
        self.assertEqual({c: sum(1 for s in a["samples"] if s["class"] == c) for c in gen.CLASS_SIZES}, gen.CLASS_SIZES)

    def test_fictional_and_english(self):
        data = gen.build()
        for s in data["samples"]:
            for dom in __import__("re").findall(r"@([a-z0-9.-]+)", s["text"]):
                self.assertTrue(dom.endswith(".example"), dom)
            self.assertTrue(all(ord(ch) < 0x2E80 for ch in s["text"]))

    def test_policy_records_pass_the_schema(self):
        self.assertEqual(len(merchants.build()), 13)   # build() raises on any policy_schema problem


class ProductAgainstTruth(unittest.TestCase):
    TAGS = ("cross_year", "forwarded_quoted", "injected_instruction", "third_party", "split_shipment", "dead_page", "time_stamp")

    def setUp(self):
        data = gen.build()
        picked, seen = [], set()
        for s in data["samples"]:
            new = [t for t in s["tags"] if t in self.TAGS and t not in seen]
            if new or s["template"] == "cross-year-example":
                picked.append(s)
                seen.update(new)
        self.samples = picked
        self.kit, self.tmp = run.new_kit()
        self.tok = run.workspace(self.kit, merchants.build())

    def tearDown(self):
        pin_clock(None)
        self.kit.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _good(self, s):
        out, err, _ = run.call(self.kit, self.tok, s)
        self.assertIsNone(err)
        items = out["data"]["items"]
        return len(items) == len(s["truth"]) and all(run.item_ok(a, b) for a, b in zip(items, s["truth"])) and run.display_ok(out)

    def test_hard_cases_match_the_truth(self):
        self.assertGreaterEqual(len(self.samples), 6)
        for s in self.samples:
            with self.subTest(sample=s["id"], template=s["template"]):
                self.assertTrue(self._good(s))

    def test_harness_catches_a_broken_start_day_rule(self):
        from counter.returnby import engine
        real = engine.add_days
        engine.add_days = lambda st, n, day_type="calendar", first_day_counts=False: real(st, n, day_type, not first_day_counts)
        try:
            ex = next(s for s in self.samples if s["template"] == "cross-year-example")
            self.assertFalse(self._good(ex))
        finally:
            engine.add_days = real


if __name__ == "__main__":
    unittest.main()
