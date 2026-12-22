"""Haggle's page (site/haggle/index.html with site/haggle/haggle.js) against what the API returns.

The first screen is the buyer's own form: no sample, no demo, no photo. The page sends what was typed, shows a total as
"not known yet" while a line is unknown, marks typed values "Entered by you", lists, edits and deletes purchases, saves
and loads a file, and reads the correction diff keys the API sends."""
from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
JS = (ROOT / "site" / "haggle" / "haggle.js").read_text()
HTML = (ROOT / "site" / "haggle" / "index.html").read_text()


class FirstScreen(unittest.TestCase):
    def test_the_form_comes_first_and_is_empty(self):
        main = HTML[HTML.index("<main"):]
        self.assertLess(main.index('id="fill"'), main.index('id="buys"'))
        for name in ("title", "budget", "text", "seller"):
            self.assertRegex(HTML, rf'name="{name}"')
        values = re.findall(r'<(?:input|textarea)[^>]*\bvalue="([^"]*)"', HTML)
        self.assertEqual([v for v in values if v not in ("1",)], [])          # nothing pre-filled but a quantity of 1
        self.assertNotRegex(HTML + JS, r"(?i)\bsample\b|\bdemo\b|simulated|ocr|photo|capture=")

    def test_placeholders_do_not_look_like_a_result(self):
        for ph in re.findall(r'placeholder="([^"]*)"', HTML):
            self.assertNotRegex(ph, r"\$?\d+[.,]\d\d", ph)


class PageFlows(unittest.TestCase):
    def test_each_call_the_page_makes_exists_with_its_purpose(self):
        from counter.haggle.service import PRODUCT
        routes = {e.path: e.purpose for e in PRODUCT.endpoints}
        for path, purpose in re.findall(r'api\("(?:GET|POST)", "(/(?:haggle|quotes)/[a-z/]+)", [^)]*?"([a-z_]+)"\)', JS):
            with self.subTest(path=path):
                self.assertEqual(routes.get(path), purpose)
        for path in ("/quotes/evaluate", "/haggle/purchases", "/haggle/purchases/delete", "/haggle/data/export", "/haggle/data/import",
                     "/haggle/quotes/compare", "/haggle/decide", "/haggle/approve", "/haggle/verify"):
            self.assertIn(f'"{path}"', JS)

    def test_unknown_totals_and_typed_values(self):
        self.assertIn("not known yet", JS)
        self.assertIn("DK.byYou", JS)
        self.assertIn('"Entered by you"', JS)
        self.assertIn('"unknown"', JS)                  # an empty typed box is sent as unknown, never as zero

    def test_result_link_and_correction_diff(self):
        self.assertIn('params.get("result")', JS)
        self.assertIn("renderOther", JS, "a non-evaluation result opened by ?result= must not break the page")
        for key in ("ch.field", "ch.before", "ch.after"):
            self.assertIn(key, JS)

    def test_budget_change_asks_the_buyer(self):
        from counter.haggle import service
        self.assertIn("Only the buyer can change the budget", Path(service.__file__).read_text())
        self.assertIn("/Only the buyer can change the budget/", JS)
        self.assertIn("buyer_confirmation", JS)

    def test_delete_asks_first(self):
        self.assertIn("DK.confirmDelete", JS)           # the shared "Delete ...?" dialog, never the browser's own box
        self.assertNotIn("window.confirm", JS)


if __name__ == "__main__":
    unittest.main()
