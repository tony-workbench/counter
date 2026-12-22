"""The product ships with no store, policy, order or product data. Made-up records live under tests/ and eval/ only."""
import ast
import json
import re
import sys
import unittest
from pathlib import Path

import fixture_store

ROOT = Path(__file__).resolve().parents[1]
SHIPPED = ("counter", "site", "skills")
DOCS = ("README.md", "docs")
# the marked examples behind "Try an example" may use ".example" addresses; made-up stores of tests/ and eval/ stay forbidden there too
PAGE_EXAMPLES = "site/assets/examples.js"
DATA_FILES = {".json", ".csv", ".txt", ".jsonl", ".sqlite3", ".db", ".png", ".jpg", ".pdf", ".xml", ".yaml", ".yml"}


def files(*roots):
    for r in roots:
        p = ROOT / r
        yield from [p] if p.is_file() else (f for f in sorted(p.rglob("*")) if f.is_file() and "__pycache__" not in f.parts)


def fixture_words() -> set:
    """Names, ids and links of every made-up store in tests/ and eval/."""
    pages = json.loads((ROOT / "eval" / "policybook" / "data" / "pages.json").read_text(encoding="utf-8"))["pages"]
    words = {fixture_store.NAME, fixture_store.OTHER, fixture_store.ENTRY["url"]}
    for p in pages:
        words |= {p["merchant_id"], p["name"], p["url"]}
    return {w.lower() for w in words}


def problems(texts: dict) -> list:
    words, out = fixture_words(), []
    for name, text in texts.items():
        low = text.lower()
        if re.search(r"[a-z0-9-]\.example\b", low) and name != PAGE_EXAMPLES:
            out.append(f"{name}: a .example address")
        out += [f"{name}: {w}" for w in words if w in low]
    return out


class NoShippedData(unittest.TestCase):
    def test_no_made_up_store_or_address(self):
        shipped = {str(f.relative_to(ROOT)): f.read_text(encoding="utf-8", errors="replace") for f in files(*SHIPPED, *DOCS)}
        self.assertGreater(len(shipped), 30)
        self.assertEqual(problems(shipped), [])

    def test_no_data_file_beside_the_code(self):
        from counter import SHIPPED_DATA as REFERENCE_DATA
        self.assertEqual([str(f.relative_to(ROOT)) for f in files(*SHIPPED) if f.suffix in DATA_FILES and str(f.relative_to(ROOT)) not in REFERENCE_DATA], [])

    def test_the_package_never_loads_the_fixtures(self):
        bad = []
        for f in files("counter", "skills"):
            if f.suffix != ".py":
                continue
            text = f.read_text(encoding="utf-8")
            for n in ast.walk(ast.parse(text)):
                names = [a.name for a in n.names] if isinstance(n, ast.Import) else [n.module or ""] if isinstance(n, ast.ImportFrom) else []
                bad += [f"{f.name}: {x}" for x in names if x.split(".")[0] in ("tests", "eval", "fixture_store", "sample_call", "errors", "gen")]
            if re.search(r"""["'/](eval|tests)/""", text):
                bad.append(f"{f.name}: a path into eval/ or tests/")
        self.assertEqual(bad, [])

    def test_a_planted_record_is_found(self):
        pages = json.loads((ROOT / "eval" / "policybook" / "data" / "pages.json").read_text(encoding="utf-8"))["pages"]
        for text in (pages[0]["name"], f'x = "{pages[-1]["merchant_id"]}"', "see https://shop.example/returns", fixture_store.NAME):
            self.assertTrue(problems({"x.py": text}), text)
        self.assertEqual(problems({"x.py": "for example. example@"}), [])


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    unittest.main()
