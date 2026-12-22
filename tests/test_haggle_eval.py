"""Haggle's evaluation harness: seller bots, the claims validator (broken number, zero sample), the regression set,
the CLI and skill script, and English-only files."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import os
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load(name):
    """eval/haggle/<name>.py under a unique module name (other products have eval modules named gen, run, check)."""
    import importlib.util
    key = "haggle_eval_" + name
    if key not in sys.modules:
        spec = importlib.util.spec_from_file_location(key, str(ROOT / "eval" / "haggle" / f"{name}.py"))
        mod = importlib.util.module_from_spec(spec)
        sys.modules[key] = mod
        spec.loader.exec_module(mod)
    return sys.modules[key]


check, gen, run, sellers = _load("check"), _load("gen"), _load("run"), _load("sellers")

MY_PATHS = ["counter/haggle", "site", "skills/haggle", "eval/haggle", "docs/haggle", "evidence/haggle"]


def batch(denominator=10, met=True):
    return {"product": "haggle", "batch": "t", "generated_by": "eval/haggle/run.py", "rule_version": "r", "dataset_version": "d",
            "sample_source": "synthetic", "denominator": denominator, "undecidable": 0,
            "per_class": {}, "targets": {"x": "0"}, "measured": {"x": 0, "n": denominator}, "met": {"x": met}, "failures": [], "notes": ""}


class Validator(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        (self.root / "evidence" / "haggle").mkdir(parents=True)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def write(self, ev, claims):
        (self.root / "evidence" / "haggle" / "t.json").write_text(json.dumps(ev))
        (self.root / "evidence" / "haggle" / "claims.json").write_text(json.dumps(claims))
        return check.check(self.root, self.root / "evidence" / "haggle" / "claims.json")

    def test_matching_claim_passes(self):
        self.assertEqual(self.write(batch(), [{"claim": "x", "file": "evidence/haggle/t.json", "path": "measured.x", "value": 0}]), [])

    def test_broken_number_fails(self):
        probs = self.write(batch(), [{"claim": "x", "file": "evidence/haggle/t.json", "path": "measured.x", "value": 1}])
        self.assertTrue(any("claim says" in p for p in probs))

    def test_zero_sample_run_fails(self):
        probs = self.write(batch(denominator=0), [{"claim": "x", "file": "evidence/haggle/t.json", "path": "measured.x", "value": 0}])
        self.assertTrue(any("denominator is 0" in p for p in probs))

    def test_unmet_target_fails(self):
        probs = self.write(batch(met=False), [{"claim": "x", "file": "evidence/haggle/t.json", "path": "measured.x", "value": 0}])
        self.assertTrue(any("not met" in p for p in probs))

    def test_missing_path_fails(self):
        probs = self.write(batch(), [{"claim": "x", "file": "evidence/haggle/t.json", "path": "measured.nope", "value": 0}])
        self.assertTrue(probs)


class Sellers(unittest.TestCase):
    def test_150_deterministic_sessions(self):
        a, b = gen.generate(), gen.generate()
        self.assertEqual(len(a["sessions"]), 150)
        self.assertEqual(a["dataset_version"], b["dataset_version"])
        counts = {}
        for s in a["sessions"]:
            counts[s["strategy"]] = counts.get(s["strategy"], 0) + 1
        self.assertEqual(sorted(counts), sorted(sellers.STRATEGIES))
        self.assertTrue(all(v == 15 for v in counts.values()))

    def test_groups_are_capped_and_amount_wordings_vary(self):
        data = gen.generate()
        per = {}
        merchants = {}
        for s in data["sessions"]:
            self.assertEqual({k: s[k] for k in ("template_group", "merchant_group")}, gen.groups(s))
            row = per.setdefault(s["strategy"], {"t": {}, "m": {}})
            row["t"][s["template_group"]] = row["t"].get(s["template_group"], 0) + 1
            row["m"][s["merchant_group"]] = row["m"].get(s["merchant_group"], 0) + 1
            merchants[s["merchant_group"]] = merchants.get(s["merchant_group"], 0) + 1
        for st, row in per.items():
            self.assertLessEqual(max(row["t"].values()), gen.MAX_PER_TEMPLATE, st)
            self.assertLessEqual(max(row["m"].values()), gen.MAX_PER_MERCHANT, st)
        self.assertLessEqual(max(merchants.values()), gen.MAX_PER_MERCHANT_OVERALL)
        self.assertEqual({s["params"]["amount_style"] for s in data["sessions"]}, set(gen.AMOUNT_STYLES))
        self.assertEqual(data["groups"]["merchant_group"]["largest"], max(merchants.values()))

    def test_every_amount_wording_reads_back_to_the_same_minor_units(self):
        from counter.haggle import engine
        for style in gen.AMOUNT_STYLES:
            for cur in ("USD", "EUR"):
                for minor in (500, 4550, 123450):
                    if style == "spelled_whole" and minor % 100:
                        continue
                    text = sellers.money_text(minor, cur, style)
                    with self.subTest(style=style, cur=cur, text=text):
                        got, _ = engine.find_amounts(f"Price: {text}", cur)
                        self.assertEqual([a["minor"] for a in got], [minor])

    def test_fictional_domains(self):
        text = json.dumps(gen.generate())
        for dom in re.findall(r"[a-z0-9-]+\.(?:com|net|org|io)\b", text):
            self.fail(f"non-fictional domain in sessions: {dom}")


# The regression set and injections are replayed in full by tests/test_haggle_regression.py.


class Entrypoints(unittest.TestCase):
    def _run(self, *args):
        return subprocess.run([sys.executable, *args], cwd=str(ROOT), capture_output=True, text=True, timeout=120)

    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="dk-hg-cli-")
        self.quote = Path(self.home) / "quote.txt"
        self.quote.write_text("Item price: $250.00\nShipping: $20.00\nSales tax: $22.50\nService fee: calculated at checkout\n")

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)

    def _run(self, *args):
        return subprocess.run([sys.executable, *args], cwd=str(ROOT), capture_output=True, text=True, timeout=120,
                              env={**os.environ, "COUNTER_HOME": self.home})

    def test_cli_checks_your_own_quote_and_lists_it(self):
        self.assertEqual(self._run("-m", "counter.haggle", "--help").returncode, 0)
        r = self._run("-m", "counter.haggle", "check", "--item", "Standing desk", "--budget", "300", "--quote", str(self.quote),
                      "--seller", "Desk seller")
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual(out["status"], "paused")
        self.assertEqual(out["total"], "not known yet")          # a fee without a number is never added as zero
        self.assertTrue(out["ask_the_seller"])
        self.assertEqual({ln["from"] for ln in out["lines"]}, {"quote text"})
        listed = json.loads(self._run("-m", "counter.haggle", "list").stdout)
        self.assertEqual([p["title"] for p in listed], ["Standing desk"])

    def test_skill_script_is_the_cli(self):
        r = subprocess.run([sys.executable, "skills/haggle/scripts/haggle.py", "check", "--item", "Standing desk", "--budget", "250",
                            "--quote", "-", "--seller", "Desk seller"], cwd=str(ROOT), capture_output=True, text=True, timeout=120,
                           input="Price: $240.00\nShipping: $15.00\nTax: none\nTotal: $255.00\n", env={**os.environ, "COUNTER_HOME": self.home})
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual(out["status"], "blocked")
        self.assertEqual(out["over_by"], "$5.00")
        self.assertEqual(out["counter_offer"], "$250.00 including all fees")

    def test_skill_frontmatter(self):
        head = (ROOT / "skills" / "haggle" / "SKILL.md").read_text().split("---")[1]
        self.assertIn("name: haggle", head)
        self.assertIn("description:", head)


class EnglishOnly(unittest.TestCase):
    def test_no_cjk_characters(self):
        pat = re.compile("[" + chr(0x3000) + "-" + chr(0x303F) + chr(0x3400) + "-" + chr(0x4DBF) + chr(0x4E00) + "-" + chr(0x9FFF) + chr(0xFF00) + "-" + chr(0xFFEF) + "]")
        files = [p for d in MY_PATHS for p in (ROOT / d).rglob("*") if p.is_file() and p.suffix in (".py", ".md", ".json", ".html", ".js", ".sh", ".css", ".txt")]
        files += list((ROOT / "tests").glob("test_haggle_*.py"))
        self.assertTrue(files)
        for p in files:
            self.assertIsNone(pat.search(p.read_text(encoding="utf-8")), str(p))


if __name__ == "__main__":
    unittest.main()
