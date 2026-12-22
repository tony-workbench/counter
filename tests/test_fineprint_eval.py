from __future__ import annotations

import hashlib
import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EVAL_DIR = os.path.join(ROOT, "eval", "fineprint")


def _load(name: str):
    """Load eval/fineprint/<name>.py under a private module name (other products have their own gen.py/run.py)."""
    import importlib.util
    shared = ("spec", "gen", "run")
    saved = {k: sys.modules.pop(k) for k in shared if k in sys.modules}
    old_path = list(sys.path)
    sys.path.insert(0, EVAL_DIR)
    try:
        sp = importlib.util.spec_from_file_location(f"fineprint_eval_{name}", os.path.join(EVAL_DIR, name + ".py"))
        mod = importlib.util.module_from_spec(sp)
        sp.loader.exec_module(mod)
    finally:
        for k in shared:
            sys.modules.pop(k, None)
        sys.modules.update(saved)
        sys.path[:] = old_path
    return mod

EVIDENCE = os.path.join(ROOT, "evidence", "fineprint")
REAL = os.path.join(ROOT, "eval", "fineprint", "real")
REQUIRED = ["product", "batch", "generated_by", "rule_version", "dataset_version", "sample_source",
            "denominator", "undecidable", "per_class", "targets", "measured", "met",
            "failures", "notes"]
BATCHES = ["planted-clean-v1", "injections-v1", "real-v1", "heldout-v1", "long-document-v1"]


class GeneratorTests(unittest.TestCase):
    def test_generator_is_deterministic_and_matches_saved_dataset(self):
        gen = _load("gen")
        a = gen.generate()
        b = gen.generate()
        self.assertEqual(json.dumps(a, sort_keys=True), json.dumps(b, sort_keys=True))
        saved = os.path.join(ROOT, "eval", "fineprint", "data", "dataset-v1.json")
        if os.path.exists(saved):
            with open(saved, encoding="utf-8") as f:
                self.assertEqual(json.load(f)["dataset_version"], a["dataset_version"])

    def test_dataset_counts(self):
        gen = _load("gen")
        d = gen.generate()
        planted = [x for x in d["documents"] if x.get("set") == "planted"]
        clean = [x for x in d["documents"] if x.get("set") == "clean"]
        self.assertEqual(len(planted), 80)
        self.assertEqual(len(clean), 40)


class RealDocumentTests(unittest.TestCase):
    def test_real_documents_unmodified(self):
        with open(os.path.join(REAL, "manifest.json"), encoding="utf-8") as f:
            manifest = json.load(f)
        docs = manifest
        self.assertEqual(len(docs), 20)
        for d in docs:
            with open(os.path.join(REAL, d["file"]), "rb") as f:
                self.assertEqual(hashlib.sha256(f.read()).hexdigest(), d["sha256"], d["file"])
        self.assertTrue(os.path.exists(os.path.join(REAL, "LICENSE-SOURCES.md")))


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        # missing evidence is a failure, not a skip: a run that tested nothing must not look green
        self.assertTrue(os.path.exists(os.path.join(EVIDENCE, "claims.json")), "evidence/fineprint/claims.json is missing: run eval/fineprint/run.py")

    def test_evidence_shape(self):
        for b in BATCHES:
            with open(os.path.join(EVIDENCE, b + ".json"), encoding="utf-8") as f:
                ev = json.load(f)
            for key in REQUIRED:
                self.assertIn(key, ev, f"{b}: {key}")
            self.assertEqual(ev["product"], "fineprint")
            self.assertEqual(ev["generated_by"], "eval/fineprint/run.py")
            for name, c in ev["per_class"].items():
                self.assertEqual(set(c), {"n", "correct", "rate"}, name)
            for k, v in ev["met"].items():
                self.assertTrue(v is True or v is False or (isinstance(v, str) and v.startswith("not judged:")),
                                f"{b}.{k}")
            for fl in ev["failures"]:
                self.assertIn(fl["stage"], ("input", "extraction", "evidence", "rule", "display"))

    def test_claims_match_evidence(self):
        run = _load("run")
        with open(os.path.join(EVIDENCE, "claims.json"), encoding="utf-8") as f:
            claims = json.load(f)
        self.assertTrue(claims)
        self.assertEqual(run.validate_claims(claims), [])

    def test_measurable_targets_met(self):
        """Gating targets must be met; held-out and real-document recall and values are reported, never gated."""
        run = _load("run")
        evs = []
        for b in BATCHES:
            with open(os.path.join(EVIDENCE, b + ".json"), encoding="utf-8") as f:
                evs.append(json.load(f))
        gating, reported = run.unmet_targets(evs)
        self.assertEqual(gating, [])
        for name in reported:
            batch, key = name.split(".")
            self.assertIn(key, run.REPORTED_NOT_GATED[batch])

    def test_reported_misses_are_listed(self):
        """A held-out or real-document miss is published with its failures, not hidden."""
        for b in ("heldout-v1", "real-v1"):
            with open(os.path.join(EVIDENCE, b + ".json"), encoding="utf-8") as f:
                ev = json.load(f)
            if False in ev["met"].values():
                self.assertTrue(ev["failures"], b)
        with open(os.path.join(ROOT, "docs", "fineprint", "test-report.md"), encoding="utf-8") as f:
            report = f.read()
        self.assertIn("Held-out misses", report)

    def test_negation_exception_injections(self):
        with open(os.path.join(EVIDENCE, "injections-v1.json"), encoding="utf-8") as f:
            ev = json.load(f)
        self.assertGreaterEqual(ev["measured"]["negation_exception_cases"], 3)
        self.assertEqual(ev["measured"]["negation_exception_handled"], ev["measured"]["negation_exception_cases"])

    def test_evidence_describes_the_rules_alone(self):
        for name in os.listdir(EVIDENCE):
            with open(os.path.join(EVIDENCE, name), encoding="utf-8") as f:
                self.assertNotRegex(f.read(), r"(?i)simulated model|SimModel|prompt only|simulated recognition", name)
        self.assertFalse(os.path.exists(os.path.join(EVIDENCE, "comparison-v1.json")))

    def test_no_timings_in_published_files(self):
        for name in os.listdir(EVIDENCE):
            with open(os.path.join(EVIDENCE, name), encoding="utf-8") as f:
                text = f.read()
            self.assertNotRegex(text, r'"[a-z_]*(?:time_ms|_ms|seconds|elapsed)[a-z_]*"\s*:', name)
        with open(os.path.join(ROOT, "docs", "fineprint", "test-report.md"), encoding="utf-8") as f:
            self.assertNotRegex(f.read(), r"\d+(?:\.\d+)? ms\b")


class FreezeTests(unittest.TestCase):
    def sha(self, *parts):
        with open(os.path.join(ROOT, *parts), "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()

    def test_heldout_and_frozen_rule_copies_match_the_freeze(self):
        with open(os.path.join(EVAL_DIR, "heldout", "freeze.json"), encoding="utf-8") as f:
            fr = json.load(f)
        self.assertEqual(self.sha("eval", "fineprint", "heldout", "sentences.json"), fr["heldout_sentences_sha256"])
        for path, digest in fr["rule_files_sha256"].items():
            self.assertEqual(self.sha("eval", "fineprint", "heldout", "frozen_rules", os.path.basename(path)), digest, path)

    def test_real_labels_cover_every_file_and_type(self):
        with open(os.path.join(REAL, "labels.json"), encoding="utf-8") as f:
            labels = json.load(f)
        with open(os.path.join(REAL, "manifest.json"), encoding="utf-8") as f:
            files = [m["file"] for m in json.load(f)]
        self.assertEqual(sorted(labels["documents"]), sorted(files))
        for doc in labels["documents"].values():
            self.assertEqual(sorted(doc), sorted(labels["types"]))
            for v in doc.values():
                self.assertEqual(v["present"], bool(v["instances"]))
        for k in ("annotator", "order", "reading", "guide", "scoring"):
            self.assertIn(k, labels["method"])


if __name__ == "__main__":
    unittest.main()
