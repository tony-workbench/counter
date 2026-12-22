"""The stored evaluation: shape, targets, claims, and that an altered number is caught by a fresh run."""
import importlib.util
import json
import shutil
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("policybook_eval_run", ROOT / "eval" / "policybook" / "run.py")
run = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(run)


class Evaluation(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="pb-evid-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        shutil.copytree(run.EVID, self.dir / "e")

    def change(self, name, fn):
        p = self.dir / "e" / f"{name}.json"
        d = json.loads(p.read_text())
        fn(d)
        p.write_text(run.dump(d))
        return run.verify(self.dir / "e")

    def test_stored_files_match_a_fresh_run_and_meet_every_target(self):
        self.assertEqual(run.verify(), [])
        for n in run.BATCHES:
            f = json.loads((run.EVID / f"{n}.json").read_text())
            self.assertGreater(f["denominator"], 0)
            self.assertIn("synthetic", f["sample_source"])
            self.assertEqual(set(f["met"]), set(f["targets"]))

    def test_changed_numbers_are_caught(self):
        self.assertEqual(self.change("reading", lambda d: d["measured"].update(fields_agree=1)), ["reading.json: differs from a fresh run"])
        self.assertIn("claims.json: differs from a fresh run", self.change("claims", lambda d: d[0].update(value=1)))

    def test_no_samples_never_pass(self):
        files = {n: {"denominator": 0, "met": {}} for n in run.BATCHES}
        self.assertEqual(len(run.unmet(files)), len(run.BATCHES))


if __name__ == "__main__":
    unittest.main()
