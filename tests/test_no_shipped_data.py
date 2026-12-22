"""The product ships with no seller, quote, item or price data: what it answers from is what a buyer entered.

Made-up records live in tests/fixtures and eval only. This fails when the package, the site or the skill names one of
them, uses an `.example` address, or reads those folders."""
from __future__ import annotations

import ast
import importlib.util
import re
import sys
import tempfile
import unittest
from pathlib import Path

from counter.sdk import Client
from fixtures import quotes as fx

ROOT = Path(__file__).resolve().parents[1]
SHIPPED = ("counter", "site", "skills")
# The one place a made-up name may ship: the marked examples behind each tool's "Try an example" button. Every name there
# ends in "(example)" and every address is a ".example" one; the fixture names stay forbidden in it like anywhere else.
PAGE_EXAMPLES = ROOT / "site" / "assets" / "examples.js"


def shipped_files():
    return [p for d in SHIPPED for p in sorted((ROOT / d).rglob("*")) if p.is_file() and "__pycache__" not in p.parts]


def eval_generator():
    spec = importlib.util.spec_from_file_location("haggle_eval_gen", ROOT / "eval" / "haggle" / "gen.py")
    mod = sys.modules.get("haggle_eval_gen") or importlib.util.module_from_spec(spec)
    sys.modules["haggle_eval_gen"] = mod
    if not hasattr(mod, "SELLERS"):
        spec.loader.exec_module(mod)
    return mod


def fixture_names() -> set:
    """Every seller, item, model, quote number and quote sentence of the fixtures and of the evaluation."""
    g = eval_generator()
    names = {fx.SELLER["seller_id"], fx.SELLER["display_name"], fx.ITEM["title"], fx.ITEM["product_version"], fx.PURCHASE_ORDER["title"],
             fx.PURCHASE_ORDER["po_id"]}
    for q in fx.compare_quotes() + [fx.quote_v1(), fx.quote_v2(), fx.quote_v3()]:
        names |= {q["quote_id"], q["seller"]["seller_id"], q["seller"]["display_name"]}
        names |= {s.strip() for s in q["text"].splitlines() if len(s.strip()) > 30 and not re.search(r"\d{4}-\d\d-\d\d", s)}
    for sid, name in g.SELLERS:
        names |= {sid, name}
    for title, sku, v1, v2 in g.ITEMS:
        names |= {title, v1, v2}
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
        self.assertGreater(len(names), 30)
        self.assertIn("Brightwater Resale", names)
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
            self.assertEqual((c.purchases(), c.results()), ([], []))
            self.assertEqual(c.export_haggle(), {"format": "haggle/1", "purchases": []})
            self.assertEqual(c.kit.db.one("SELECT COUNT(*) n FROM records")["n"], 0)
            self.assertEqual([p for _, p in c.kit.routes if "sample" in p or "demo" in p], [])
            c.kit.db.close()

    def test_the_page_examples_are_marked_and_only_used_when_asked_for(self):
        """Every made-up name in the examples file says "(example)", every address is a ".example" one, and a tool's page
        reads its example in one place only: the click of its "Try an example" button."""
        text = PAGE_EXAMPLES.read_text(encoding="utf-8")
        for address in re.findall(r"[\w.-]+@[\w.-]+|https?://[\w.-]+", text):
            self.assertRegex(address, r"\.example$", address)
        for field in ("seller", "name", "r_store", "brand"):
            for value in re.findall(r"(?<![\w_])" + field + r': "([^"]*)"', text):
                self.assertTrue(value.endswith("(example)"), f"{field}: {value}")
        for tool in ("haggle", "fineprint", "policybook", "returnby", "recallcheck"):
            js = (ROOT / "site" / tool / f"{tool}.js").read_text(encoding="utf-8")
            self.assertEqual(js.count("CounterExamples."), 1, tool)
            self.assertRegex(js, r'\$\("example"\)\.addEventListener\("click"[^\n]*\n(?:[^\n]*\n){0,3}[^\n]*CounterExamples\.' + tool, tool)
        for p in (ROOT / "site").rglob("*"):
            if p.suffix in (".html", ".js") and p != PAGE_EXAMPLES and p.parent.name not in ("haggle", "fineprint", "policybook", "returnby", "recallcheck"):
                self.assertNotIn("CounterExamples", p.read_text(encoding="utf-8"), p.name)

    def test_site_has_no_sample_page_or_button(self):
        for p in (ROOT / "site").rglob("*"):
            if p.suffix in (".html", ".js"):
                self.assertIsNone(re.search(r"\bsample\b|\bdemo\b|simulated", p.read_text(encoding="utf-8"), re.I), p.name)


if __name__ == "__main__":
    unittest.main()
