"""The product ships with no contract, company or clause data: what it answers from is the text a buyer pasted.

Made-up contracts live in tests/fixtures and eval only. This fails when the package, the site or the skill names one of
them, quotes one of their sentences, uses an `.example` address, or reads those folders."""
from __future__ import annotations

import ast
import importlib.util
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

from counter.core.kit import InputError
from counter.sdk import Client
from fixtures import contracts as fx

ROOT = Path(__file__).resolve().parents[1]
SHIPPED = ("counter", "site", "skills")
# The one place a made-up name may ship: the marked examples behind each tool's "Try an example" button. Every name there
# ends in "(example)" and every address is a ".example" one; the fixture names stay forbidden in it like anywhere else.
PAGE_EXAMPLES = ROOT / "site" / "assets" / "examples.js"
MADE_UP = ("page4-demo", "page4-demo-page6", "gym", "service-plan-v1", "service-plan-v2", "long")


def shipped_files():
    return [p for d in SHIPPED for p in sorted((ROOT / d).rglob("*")) if p.is_file() and "__pycache__" not in p.parts]


def eval_module(name: str):
    key = "fineprint_eval_" + name
    if key not in sys.modules:
        sys.path.insert(0, str(ROOT / "eval" / "fineprint"))
        spec = importlib.util.spec_from_file_location(key, ROOT / "eval" / "fineprint" / f"{name}.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        sys.modules[key] = mod
    return sys.modules[key]


def fixture_names() -> set:
    """Every company, contract title, address and longer sentence of the made-up contracts of the tests and the evaluation."""
    names = {fx.DEMO_TITLE, fx.GYM_TITLE, fx.PLAN_V1_TITLE, fx.PLAN_V2_TITLE, fx.LONG_TITLE}
    for t in list(names):
        names |= set(re.findall(r"\b[A-Z][a-z]+(?: [A-Z][a-z]+)+\b", t.split(":")[0].split("(")[0]))
    text = "\n".join(p.get("text") or "" for n in MADE_UP for p in fx.build(n)["pages"])
    names |= {s.strip() for line in text.splitlines() for s in re.split(r"(?<=[.;])\s+", line) if len(s.strip()) > 30}
    names |= set(re.findall(r"[\w.+-]+@[\w-]+\.example", text))
    providers = list(eval_module("spec").PROVIDERS) + [tuple(p) for p in json.loads((ROOT / "eval/fineprint/heldout/sentences.json").read_text())["providers"]]
    for name, mail in providers:
        names |= {name, mail}
    return {n for n in names if len(n) >= 5}


from counter import SHIPPED_DATA as REFERENCE_DATA  # noqa: E402  (declared public reference lists)


class NoShippedData(unittest.TestCase):
    def test_no_example_domain(self):
        hits = [f"{p.relative_to(ROOT)}:{n}" for p in shipped_files()
                for n, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1)
                if re.search(r"\w\.example\b", line) and p != PAGE_EXAMPLES]
        self.assertEqual(hits, [])

    def test_no_fixture_record_is_named(self):
        names = fixture_names()
        self.assertGreater(len(names), 60)
        self.assertIn("Harborline Home Services Agreement", names)
        self.assertIn("Cancel in writing at least 30 days before renewal.", names)
        hits = []
        for p in shipped_files():
            text = p.read_text(encoding="utf-8", errors="replace").lower()
            hits += [f"{p.relative_to(ROOT)}: {n}" for n in names if re.search(r"(?<!\w)" + re.escape(n.lower()) + r"(?!\w)", text)]
        self.assertEqual(sorted(hits), [])

    def test_no_data_file_ships(self):
        data = {".json", ".csv", ".tsv", ".sqlite3", ".db", ".eml", ".txt", ".png", ".jpg", ".jpeg", ".pdf"}
        self.assertEqual([str(p.relative_to(ROOT)) for p in shipped_files() if p.suffix.lower() in data and str(p.relative_to(ROOT)) not in REFERENCE_DATA], [])

    def test_the_package_reads_no_test_or_evaluation_folder(self):
        hits = []
        for p in shipped_files():
            if p.suffix != ".py":
                continue
            for node in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
                mods = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""] if isinstance(node, ast.ImportFrom) else []
                hits += [f"{p.relative_to(ROOT)}: {m}" for m in mods if m.split(".")[0] in ("tests", "eval", "fixtures")]
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and re.fullmatch(r"(tests|eval|fixtures)(/.*)?", node.value):
                    hits.append(f"{p.relative_to(ROOT)}: {node.value!r}")
        self.assertEqual(hits, [])

    def test_a_new_workspace_is_empty_and_no_call_offers_a_sample(self):
        with tempfile.TemporaryDirectory() as home:
            c = Client(home=home)
            self.assertEqual((c.documents(), c.results()), ([], []))
            self.assertEqual(c.export_fineprint(), {"format": "fineprint/1", "documents": []})
            self.assertEqual(c.kit.db.one("SELECT COUNT(*) n FROM records")["n"], 0)
            self.assertEqual([p for (_, p), (pr, _) in c.kit.routes.items() if pr.name == "fineprint" and
                              ("sample" in p or "demo" in p or "evaluation" in p)], [])
            with self.assertRaises(InputError):
                c.call("POST", "/clauses/review", {"sample": "page4-demo"})
            c.kit.db.close()

    def test_site_has_no_sample_page_or_button(self):
        for p in (ROOT / "site").rglob("*"):
            if p.suffix in (".html", ".js"):
                self.assertIsNone(re.search(r"\bsample\b|\bdemo\b|simulated|fictional", p.read_text(encoding="utf-8"), re.I), p.name)

    def test_no_image_is_read(self):
        with tempfile.TemporaryDirectory() as home:
            c = Client(home=home)
            png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
            for body in ({"file_base64": png, "filename": "page.png"}, {"pages": [{"page": 1, "kind": "scan", "png_base64": png}]}):
                with self.subTest(body=list(body)), self.assertRaises(InputError) as cm:
                    c.call("POST", "/clauses/review", body)
                self.assertIn("text", str(cm.exception))
            c.kit.db.close()

    def test_an_empty_form_is_refused_and_stores_nothing(self):
        with tempfile.TemporaryDirectory() as home:
            c = Client(home=home)
            blank = ({}, {"text": ""}, {"text": "   \n\t "}, {"text": "--- page break ---\n--- page break ---"},
                     {"text": "\f\f"}, {"pages": []}, {"pages": [{"page": 1, "kind": "missing"}]}, {"title": "Gym"})
            for body in blank:
                with self.subTest(body=body), self.assertRaises(InputError) as cm:
                    c.call("POST", "/clauses/review", body)
                self.assertIn("paste the contract text", str(cm.exception))
            self.assertEqual((c.documents(), c.results()), ([], []))
            c.kit.db.close()

    def test_wrong_types_are_input_errors_not_crashes(self):
        from counter.core.kit import InputError
        with tempfile.TemporaryDirectory() as home:
            c = Client(home=home)
            for body in ({"text": 123}, {"pages": 5}, {"pages": [{"page": "a", "text": "x"}]}, {"pages": [{"page": 1, "text": 7}]},
                         {"document": 5}, {"document_ref": ["x"]}):
                with self.subTest(body=body), self.assertRaises(InputError):
                    c.call("POST", "/clauses/review", body)
            c.kit.db.close()


if __name__ == "__main__":
    unittest.main()
