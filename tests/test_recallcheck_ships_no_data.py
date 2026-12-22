"""The package, the site and the skill ship no store, order, notice or label: no ".example" address and no record of the
evaluation's fictional notices. Those live in eval/ and tests/ only."""
from __future__ import annotations

import ast
import re
import unittest
from pathlib import Path

from sample_recallcheck import NOTICE, entered, fixture_specs

ROOT = Path(__file__).resolve().parents[1]
SHIPPED = ("counter", "site", "skills")
# the marked examples behind "Try an example" may use ".example" addresses; the fictional records stay forbidden there too
PAGE_EXAMPLES = ROOT / "site" / "assets" / "examples.js"


def shipped_files():
    return [p for d in SHIPPED for p in sorted((ROOT / d).rglob("*")) if p.is_file() and "__pycache__" not in p.parts and p.name != ".DS_Store"]


def fixture_words() -> set:
    """Brands, firms, models, notice numbers and titles of the fictional records."""
    out = {NOTICE["brand"], NOTICE["models"], NOTICE["number"], "FICT-", "Fictora"}
    for source in entered.SOURCES:
        for r in entered.records(source):
            out |= {str(r.get(k) or "") for k in ("RecallNumber", "Title", "NHTSACampaignNumber", "Make", "Model", "recall_number", "recalling_firm")}
            out |= {str(x.get(k) or "") for field in ("Products", "Manufacturers") for x in r.get(field) or [] for k in ("Name", "Model")}
    for spec in fixture_specs.CPSC:
        out |= {str(spec.get("brand") or "")} | set(spec.get("models") or [])
    return {w for w in out if len(w) >= 5}


class ShipsNoData(unittest.TestCase):
    def test_the_lists_are_not_empty(self):
        self.assertGreater(len(shipped_files()), 30)
        self.assertGreater(len(fixture_words()), 40)

    def test_no_example_address_and_no_fixture_record(self):
        words, bad = fixture_words(), []
        for p in shipped_files():
            text = p.read_bytes().decode("utf-8", "replace")
            addresses = [] if p == PAGE_EXAMPLES else re.findall(r"[\w.-]*(?<!\\)\.example\b", text)
            hits = addresses + [w for w in words if re.search(r"(?<![A-Za-z0-9])" + re.escape(w), text)]
            bad += [f"{p.relative_to(ROOT)}: {h}" for h in sorted(set(hits))]
        self.assertEqual(bad, [])

    def test_no_data_file_or_picture(self):
        from counter import SHIPPED_DATA as REFERENCE_DATA
        kinds = {p.suffix for p in shipped_files() if str(p.relative_to(ROOT)) not in REFERENCE_DATA}
        self.assertFalse(kinds & {".json", ".csv", ".png", ".jpg", ".jpeg", ".pdf", ".db", ".sqlite"}, kinds)

    def test_the_package_never_reads_eval_or_tests(self):
        for p in (ROOT / "counter").rglob("*.py"):
            for node in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
                names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""] if isinstance(node, ast.ImportFrom) else []
                for n in names:
                    self.assertNotIn(n.split(".")[0], {"eval", "tests", "entered", "fixture_specs", "build_fixtures", "gen", "sample_call"}, p.name)


if __name__ == "__main__":
    unittest.main()
