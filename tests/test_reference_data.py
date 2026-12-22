"""The only data that ships beside the code is the declared list of public reference lists, and each one says where it
comes from."""
from __future__ import annotations

import json
import unittest
from pathlib import Path

import counter

ROOT = Path(__file__).resolve().parents[1]
DATA = {".json", ".csv", ".tsv", ".txt", ".sqlite3", ".db", ".png", ".jpg", ".jpeg", ".pdf", ".xml", ".yaml", ".yml"}


class ReferenceData(unittest.TestCase):
    def test_every_data_file_in_the_package_is_declared(self):
        found = sorted(str(p.relative_to(ROOT)) for p in (ROOT / "counter").rglob("*") if p.is_file() and p.suffix.lower() in DATA)
        self.assertEqual(found, sorted(counter.REFERENCE_DATA))

    def test_each_file_states_its_source_and_is_listed_in_the_docs(self):
        doc = (ROOT / "docs" / "reference-data.md").read_text(encoding="utf-8")
        for rel in counter.REFERENCE_DATA:
            body = json.loads((ROOT / rel).read_text(encoding="utf-8"))
            self.assertIsInstance(body, dict, rel)
            src = body.get("source") or body.get("sources") or (body.get("meta") or {}).get("source")
            self.assertTrue(src, f"{rel} does not state its source")
            self.assertIn("`" + rel + "`", doc, f"{rel} is not listed in docs/reference-data.md")

    def test_no_reference_list_names_a_private_person_or_an_address(self):
        for rel in counter.REFERENCE_DATA:
            text = (ROOT / rel).read_text(encoding="utf-8")
            self.assertNotRegex(text, r"[\w.+-]+@[\w-]+\.[a-z]{2,}", rel)


if __name__ == "__main__":
    unittest.main()
