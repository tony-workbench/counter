"""A source switched off, a user leaving, and the validator."""
import json
import shutil
import tempfile
import unittest
from pathlib import Path

import sample_recallcheck as sample_call
from counter import PRODUCTS, validate
from counter.core import controls
from counter.core.kit import Toolkit

ROOT = Path(__file__).resolve().parent.parent


def counts(kit, ws):
    n = lambda table, where="": kit.db.one(f"SELECT COUNT(*) AS n FROM {table} WHERE workspace_id=?{where}", (ws,))["n"]  # noqa: E731
    return {t: n(t) for t in ("results", "evidence", "records", "todos", "search_index")}


class SourceOff(unittest.TestCase):
    def test_results_freeze_and_their_evidence_stays(self):
        kit = Toolkit(tempfile.mkdtemp(prefix="dk-off-")).register_all()
        tok = kit.anonymous()["token"]
        res = sample_call.save(kit, tok, 1)
        ws = kit.session(tok)["workspace_id"]
        before = counts(kit, ws)["evidence"]
        self.assertGreater(before, 0)
        controls.switch_off(kit.db, "source:cpsc_recalls", "the interface changed")
        out = controls.freeze_stale(kit.db, "cpsc_recalls")
        self.assertIn(res["result_id"], [r["result_id"] for r in out["frozen"]])
        self.assertTrue(kit.db.one("SELECT frozen FROM results WHERE result_id=?", (res["result_id"],))["frozen"])
        self.assertEqual(counts(kit, ws)["evidence"], before)


class UserExit(unittest.TestCase):
    def test_exit_removes_everything_and_a_restored_backup_keeps_it_gone(self):
        kit = Toolkit(tempfile.mkdtemp(prefix="dk-exit-")).register_all()
        leaver, stayer = (kit.anonymous()["token"] for h in ("leaver", "stayer"))
        for tok in (leaver, stayer):
            sample_call.save(kit, tok, 1)
            kit.call(tok, "POST", "/recalls/items", {**sample_call.CHECKS[1], "alerts": ["notice_update"]}, purpose="save_recall_item")
            sample_call.add_notice(kit, tok, remedy="Ask for a refund.")                # raises an alert and a to-do
        gone, kept = (kit.session(t)["workspace_id"] for t in (leaver, stayer))
        before = counts(kit, gone)
        self.assertTrue(all(before.values()), before)
        backup = tempfile.mkdtemp(prefix="dk-backup-")
        kit.lifecycle.backup(backup)
        kit.lifecycle.exit_workspace(gone)
        zero = dict.fromkeys(before, 0)
        self.assertEqual(counts(kit, gone), zero)
        kit.lifecycle.restore(backup)
        self.assertEqual(counts(kit, gone), zero)
        self.assertEqual(counts(kit, kept), before)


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
