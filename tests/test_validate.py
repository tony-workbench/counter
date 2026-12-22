"""The validator: every published number comes from a stored run."""
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from counter import PRODUCTS, validate

ROOT = Path(__file__).resolve().parent.parent


class Validator(unittest.TestCase):
    def copy(self):
        d = Path(tempfile.mkdtemp(prefix="dk-val-"))
        shutil.copytree(ROOT / "evidence", d / "evidence")
        if (ROOT / "docs").exists():
            shutil.copytree(ROOT / "docs", d / "docs")
        if (ROOT / "README.md").exists():
            shutil.copy(ROOT / "README.md", d / "README.md")
        else:  # the top-level README is written by the lead; a placeholder keeps these tests about one thing each
            (d / "README.md").write_text("# Counter\n")
        return d

    def test_repository_passes(self):
        out = validate.run(self.copy())
        self.assertTrue(out["ok"], json.dumps(out, indent=1)[:2000])
        self.assertGreater(out["claims_checked"], 100 if len(PRODUCTS) > 1 else 15)

    def _measured_claim(self, d):
        """First claim of an installed tool whose value is a measured number in an evidence file."""
        for product in PRODUCTS:
            claims = json.loads((d / "evidence" / product / "claims.json").read_text())
            claims = claims.get("claims", claims) if isinstance(claims, dict) else claims
            for c in claims:
                v = c.get("value")
                if c.get("path", "").startswith("measured.") and isinstance(v, int) and not isinstance(v, bool):
                    return product, c
        self.fail("no claims file holds a measured whole number: the evidence is missing, so nothing here was tested")

    def test_changed_demo_number_fails(self):
        d = self.copy()
        product, c = self._measured_claim(d)
        f = d / c["file"]
        data = json.loads(f.read_text())
        field = c["path"].split(".", 1)[1]
        data["measured"][field] = c["value"] + 1
        f.write_text(json.dumps(data))
        out = validate.run(d)
        self.assertFalse(out["ok"])
        self.assertTrue(any(field in e for p in out["products"] for e in p["errors"]))

    def test_zero_samples_fail(self):
        d = self.copy()
        f = next(f for p in PRODUCTS for f in sorted((d / "evidence" / p).glob("*.json"))
                 if isinstance(json.loads(f.read_text()), dict) and "denominator" in json.loads(f.read_text()))
        data = json.loads(f.read_text())
        data["denominator"] = 0
        f.write_text(json.dumps(data))
        self.assertFalse(validate.run(d)["ok"])

    def test_readme_number_typed_by_hand_fails(self):
        d = self.copy()
        r = d / "README.md"
        text = r.read_text() if r.exists() else ""
        product, i, v = self._first_claim(d)
        r.write_text(text + f"\n| x | {v + 1} <!-- claim:{product}#{i} value:{v + 1} --> |\n")
        out = validate.run(d)
        self.assertFalse(out["ok"])
        self.assertTrue(out["readme_errors"])

    def test_start_here_marked_numbers_are_checked(self):
        d = self.copy()
        start = d / "START_HERE.md"
        shutil.copy(ROOT / "START_HERE.md", start)
        good = validate.run(d)
        self.assertEqual(good["docs_errors"], [])
        text = start.read_text()
        for row, typed, changed in (("whole purchase | `blind1`", "286 right", "290 right"), ("whole purchase, rules only", "2 wrong yes", "0 wrong yes"),
                                    ("whole purchase, model only", "270 right", "285 right"), ("whole purchase | `dev3`", "149 right", "150 right")):
            line = next(ln for ln in text.splitlines() if row in ln)
            self.assertIn("<!-- claim:purchase#", line, row)            # every purchase row of the run log is marked
            start.write_text(text.replace(line, line.replace(typed, changed)))
            out = validate.run(d)
            self.assertFalse(out["ok"], row)
            self.assertTrue(any(e.startswith("START_HERE.md:") and "not typed on this line" in e for e in out["docs_errors"]), out["docs_errors"])
        start.write_text(text + "\n| x | 7 right <!-- claim:purchase#1 value:7 --> |\n")
        self.assertTrue(any("shows 7 but the evidence says 286" in e for e in validate.run(d)["docs_errors"]))
        start.unlink()
        self.assertTrue(validate.run(d)["ok"])                          # a copy without the file has nothing of it to check

    def test_the_readme_sentences_about_the_other_two_ways_are_marked(self):
        text = (ROOT / "README.md").read_text(encoding="utf-8")
        for words, claims in (("Rules only get 159 of 300 right, the model alone 270", ("purchase#25 value:159", "purchase#37 value:270")),
                              ("2 times in 100 on the blind set", ("purchase#35 value:2", "purchase#33 value:100"))):
            line = next(ln for ln in text.splitlines() if words in ln)
            for c in claims:
                self.assertIn(f"<!-- claim:{c} -->", line)

    def test_missing_readme_fails(self):
        d = self.copy()
        (d / "README.md").unlink()
        out = validate.run(d)
        self.assertFalse(out["ok"])
        self.assertTrue(any("missing" in e for e in out["readme_errors"]))

    def _first_claim(self, d):
        for product in PRODUCTS:
            f = d / "evidence" / product / "claims.json"
            if not f.exists():
                continue
            claims = json.loads(f.read_text())
            claims = claims.get("claims", claims) if isinstance(claims, dict) else claims
            for i, c in enumerate(claims):
                v = c.get("value")
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    return product, i, v
        self.fail("no claims file holds a number: the evidence is missing, so nothing here was tested")

    def test_docs_marker_with_changed_number_fails(self):
        d = self.copy()
        product, i, v = self._first_claim(d)
        doc = d / "docs" / product / "zz-marker-test.md"
        doc.parent.mkdir(parents=True, exist_ok=True)
        doc.write_text(f"Measured: {v} <!-- claim:{product}#{i} value:{v} -->\n")
        good = validate.run(d)
        self.assertEqual(good["docs_errors"], [], good["docs_errors"])
        self.assertGreaterEqual(good["doc_lines_checked"], 1)
        wrong = v + 1
        doc.write_text(f"Measured: {wrong} <!-- claim:{product}#{i} value:{wrong} -->\n")
        bad = validate.run(d)
        self.assertFalse(bad["ok"])
        self.assertTrue(bad["docs_errors"])
        doc.write_text(f"Measured: {wrong} <!-- claim:{product}#{i} value:{v} -->\n")
        self.assertTrue(validate.run(d)["docs_errors"], "the typed number must match the marker")

    def test_batch_file_without_denominator_fails_but_traces_pass(self):
        d = self.copy()
        p0 = PRODUCTS[0]
        before = validate.run(d)
        before_errors = sum(len(p["errors"]) for p in before["products"])
        (d / f"evidence/{p0}/zz-batch.json").write_text(json.dumps({"measured": {"x": 1}, "sample_source": "s", "simulated_model": True}))
        out = validate.run(d)
        mine = next(p for p in out["products"] if p["product"] == p0)
        self.assertTrue(any("zz-batch.json" in e and "denominator" in e for e in mine["errors"]))
        (d / f"evidence/{p0}/zz-batch.json").unlink()
        (d / f"evidence/{p0}/zz-traces.json").write_text(json.dumps([{"step": 1}]))
        after = validate.run(d)
        self.assertEqual(sum(len(p["errors"]) for p in after["products"]), before_errors)


if __name__ == "__main__":
    unittest.main()
