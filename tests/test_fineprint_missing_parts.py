"""Parts of a contract the text points to but that were not pasted: a stated page count ("Page 1 of 3", a "1/3"
footer) and sections it refers to ("fees in Section 7"). Either makes the answer partial, never no_flags."""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from counter.core.envelope import check_envelope
from counter.core.kit import Toolkit
from counter.fineprint import cli, engine, service, textdoc

ONE_OF_THREE = "Gym membership terms\n\nYou may use the gym during opening hours.\n\nPage 1 of 3"
SECTION_7 = "Gym membership terms\n\n1. Use\nYou may use the gym during opening hours. Members pay the fees in Section 7."


def review(pages):
    return engine.review(textdoc.build([{"page": i + 1, "kind": "text", "text": t} for i, t in enumerate(pages)]))


class EngineTest(unittest.TestCase):
    def test_page_one_of_three_is_partial(self):
        r = review([ONE_OF_THREE])
        self.assertEqual(r["status"], "partial")
        self.assertEqual(r["unread_pages"], [2, 3])
        self.assertEqual(r["stated_page_count"], 3)
        self.assertIn("The document says it has 3 pages, but page 2 was not given; please paste it.", [q["question"] for q in r["questions"]])

    def test_slash_footer_counts_pages(self):
        r = review(["You may use the gym during opening hours.\n\n1/2"])
        self.assertEqual((r["status"], r["unread_pages"]), ("partial", [2]))

    def test_all_stated_pages_given_is_not_partial(self):
        r = review(["You may use the gym.\nPage 1 of 2", "Opening hours are posted at the door.\nPage 2 of 2"])
        self.assertEqual((r["status"], r["unread_pages"]), ("no_flags", []))

    def test_auto_split_pages_count_by_their_labels(self):
        d = textdoc.build([{"page": 1, "kind": "text", "text": "Opening hours are posted.", "note": "page break added every ~3000 characters"},
                           {"page": 2, "kind": "text", "text": "More text.\nPage 1 of 2", "note": "page break added every ~3000 characters"}])
        self.assertEqual(engine.review(d)["unread_pages"], [2])

    def test_section_referred_to_but_not_given_is_partial(self):
        r = review([SECTION_7])
        self.assertEqual(r["status"], "partial")
        self.assertEqual([m["section"] for m in r["missing_sections"]], ["7"])
        m = r["missing_sections"][0]
        a, b = r["evidence"][m["references"][0]["evidence"]]["text_range"]
        self.assertIn("Section 7", textdoc.build([{"page": 1, "kind": "text", "text": SECTION_7}]).text[a:b])
        self.assertIn("Please paste Section 7; the text refers to it but it was not given.", [q["question"] for q in r["questions"]])

    def test_section_given_or_a_law_is_not_missing(self):
        r = review(["1. Use\nYou may use the gym. Fees are in Section 2.\n\n2. Fees\nThe fee is on the price sheet."])
        self.assertEqual((r["status"], r["missing_sections"]), ("no_flags", []))
        r = review(["We follow Section 1692 of the Fair Debt Collection Practices Act and 15 U.S.C. \u00a7 1681."])
        self.assertEqual((r["status"], r["missing_sections"]), ("no_flags", []))

    def test_questions_file_lists_missing_sections(self):
        md = engine.questions_markdown("Gym", review([SECTION_7]), "doc_x", "doc_x@v1")
        self.assertIn("**Sections not given:** 7.", md)


class ApiAndCliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fp-missing-")
        self.kit = Toolkit(self.tmp)
        self.kit.register(service.PRODUCT)
        self.tok = self.kit.anonymous()["token"]

    def tearDown(self):
        self.kit.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_api_page_one_of_three(self):
        r = self.kit.call(self.tok, "POST", "/clauses/review", {"text": ONE_OF_THREE, "title": "Gym"}, "review_clauses")
        self.assertEqual(check_envelope(r), [])
        self.assertEqual(r["status"], "partial")
        self.assertEqual(r["data"]["unread_pages"], [2, 3])
        self.assertIn("pages not read: 2, 3", r["data"]["summary"])
        self.assertIn("page_3", [m["field"] for m in r["missing"]])
        self.assertTrue(all(m["blocking"] for m in r["missing"] if m["field"].startswith("page_")))

    def test_api_section_not_given(self):
        r = self.kit.call(self.tok, "POST", "/clauses/review", {"text": SECTION_7, "title": "Gym"}, "review_clauses")
        self.assertEqual(check_envelope(r), [])
        self.assertEqual(r["status"], "partial")
        self.assertEqual([m["section"] for m in r["data"]["missing_sections"]], ["7"])
        self.assertIn("sections not given: 7", r["data"]["summary"])
        self.assertIn("section_7", [m["field"] for m in r["missing"]])

    def test_cli_lists_missing_pages_and_sections(self):
        for text, key, want in ((ONE_OF_THREE, "pages_not_read", [2, 3]), (SECTION_7, "sections_not_read", ["7"])):
            path = os.path.join(self.tmp, "c.txt")
            Path(path).write_text(text, encoding="utf-8")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertEqual(cli.main(["--home", os.path.join(self.tmp, "cli"), "review", path]), 0)
            out = json.loads(buf.getvalue())
            self.assertEqual(out["status"], "partial")
            self.assertEqual(out[key], want)


class PageShowsMissingPartsTest(unittest.TestCase):
    def test_page_script_shows_missing_sections_and_stated_count(self):
        js = (Path(__file__).resolve().parents[1] / "site" / "fineprint" / "fineprint.js").read_text(encoding="utf-8")
        self.assertIn("Sections referred to but not given", js)
        self.assertIn("stated_page_count", js)
        self.assertNotIn('d.unread_pages.length ? "Nothing flagged in the pages read"', js)


if __name__ == "__main__":
    unittest.main()
