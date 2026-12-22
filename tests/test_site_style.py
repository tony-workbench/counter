"""Text size, spacing, colours and the head of the pages, checked without a browser.

The Mac check measures text size in real Chrome; this scan catches the same mistake in the cloud: every
font size written in the site's CSS, inline styles and scripts must come to 12 px or more (with the 16 px
page base), and the elements browsers draw smaller by default (small, sub, sup) need a stated size.

Spacing and corners come from the tokens of site/assets/app.css (--s-1 to --s-6, --r-sm to --r-pill) and colours
from the colour tokens: a margin, padding, gap or border-radius written in px, or a hex colour outside a :root
block, is a mistake; the stylesheets the online build adds (pages/*.css) follow the same tokens and draw no
shadow. There is one stylesheet for every page (a tool's page adds a small file of its own), one
"Delete ...?" dialog and never the browser's own (no alert, confirm or prompt), and every page has a title, a description and the icon.
"""

import re
import unittest
from pathlib import Path

SITE = Path(__file__).resolve().parent.parent / "site"
ONLINE = SITE.parent / "pages"          # what the online build adds to the same pages
BASE_PX = 16.0
MIN_PX = 12.0
SIZE = re.compile(r"(?:font-size\s*:\s*|fontSize\s*[:=]\s*[\"']?|font\s*:\s*(?:(?:italic|bold|normal|[1-9]00)\s+)*)"
                  r"(\d*\.?\d+)\s*(px|rem|em|pt|%)", re.I)
KEYWORD = re.compile(r"font-size\s*:\s*(xx-small|x-small|small|smaller)\b", re.I)
SMALL_TAGS = re.compile(r"<(small|sub|sup)\b|el\(\s*[\"'](small|sub|sup)[\"']", re.I)


def px(value, unit):
    v = float(value)
    return {"px": v, "pt": v * 4 / 3, "rem": v * BASE_PX, "em": v * BASE_PX, "%": v * BASE_PX / 100}[unit.lower()]


def scan(root=SITE, kinds=(".css", ".html", ".js")):
    """[(file:line, what)] for every text size under 12 px."""
    hits = []
    for p in sorted(root.rglob("*")):
        if not p.is_file() or p.suffix not in kinds:
            continue
        for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            where = "%s:%d" % (p.relative_to(root), i)
            for m in SIZE.finditer(line):
                if px(m.group(1), m.group(2)) < MIN_PX:
                    hits.append((where, m.group(0).strip()))
            for m in KEYWORD.finditer(line):
                hits.append((where, m.group(0).strip()))
            for m in SMALL_TAGS.finditer(line):
                hits.append((where, "default-size <%s> element" % (m.group(1) or m.group(2)).lower()))
    return hits


SPACING = re.compile(r"(?<![\w-])((?:margin|padding)(?:-[a-z-]+)?|(?:row-|column-)?gap|border(?:-[a-z-]+)?-radius)\s*:\s*([^;{}\"']*)", re.I)
RAW_PX = re.compile(r"(?<![\w.])-?\d*\.?\d+px\b")
HEX = re.compile(r"#(?:[0-9a-f]{8}|[0-9a-f]{6}|[0-9a-f]{3,4})(?![\w-])", re.I)     # "#add-form" is an id, not a colour
ROOT_BLOCK = re.compile(r":root\s*\{[^}]*\}")
STYLE_TEXT = re.compile(r"(?:style\s*[=:]\s*|cssText\s*=\s*)([\"'])(.*?)\1|<style[^>]*>(.*?)</style>", re.I | re.S)


def tokens(root=SITE, kinds=(".css", ".html", ".js")):
    """[(file:line, what)] for every spacing or corner written in px, and every colour written as hex outside :root."""
    hits = []
    for p in sorted(root.rglob("*")):
        if not p.is_file() or p.suffix not in kinds:
            continue
        text = p.read_text(encoding="utf-8")
        # the token blocks are where the px and hex values live: blanked out, with their line breaks kept
        text = ROOT_BLOCK.sub(lambda m: re.sub(r"[^\n]", " ", m.group(0)), text)
        line_of = lambda at: "%s:%d" % (p.relative_to(root), text.count("\n", 0, at) + 1)
        for m in SPACING.finditer(text):
            for raw in RAW_PX.finditer(m.group(2)):
                hits.append((line_of(m.start()), "%s: %s" % (m.group(1), raw.group(0))))
        # a colour: anywhere in a stylesheet; in a page or a script only inside a style (an address like "#add" is not one)
        parts = [(0, text)] if p.suffix == ".css" else [(m.start(), m.group(2) or m.group(3) or "") for m in STYLE_TEXT.finditer(text)]
        for at, part in parts:
            for m in HEX.finditer(part):
                hits.append((line_of(at + m.start() if p.suffix == ".css" else at), "colour " + m.group(0)))
    return hits


class Tokens(unittest.TestCase):
    def test_spacing_corners_and_colours_come_from_the_tokens(self):
        self.assertEqual(tokens(), [], "raw px spacing or radius, or a hex colour outside :root")

    def test_the_online_build_stylesheets_use_the_same_tokens(self):
        sheets = sorted(ONLINE.glob("*.css"))
        self.assertTrue(sheets, "pages/ holds at least one stylesheet")
        self.assertEqual(tokens(ONLINE, (".css",)), [], "raw px spacing or radius, or a hex colour, in pages/*.css")
        self.assertEqual(scan(ONLINE, (".css",)), [], "text under %d px in pages/*.css" % MIN_PX)
        known = set(re.findall(r"(--[\w-]+)\s*:", (SITE / "assets" / "app.css").read_text(encoding="utf-8")))
        for p in sheets:
            css = p.read_text(encoding="utf-8")
            rest = re.sub(r"(?<![\w-])(?:min-|max-)?width\s*:[^;{}]*", "", css)     # a width is the one length that is not a token
            self.assertEqual(RAW_PX.findall(rest), [], p.name + ": every other length is a token")
            self.assertNotIn("box-shadow", css, p.name)
            self.assertEqual(sorted(set(re.findall(r"var\((--[\w-]+)", css)) - known), [], p.name + ": tokens of site/assets/app.css only")

    def test_the_scan_finds_raw_values(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "a.css").write_text(":root { --s-1: 4px; --ink: #1c1a14; }\n@media (prefers-color-scheme: dark) {\n  :root { --ink: #f3efe2; }\n}\n"
                                        ".a { margin: 0 auto var(--s-1); padding: calc(var(--s-1) * 2); border: 1px solid var(--ink); width: 12px; }\n"
                                        ".b { margin-top: 6px; }\n.c { gap: var(--s-1) 3px; }\n.d { border-radius: 10px; }\n.e { color: #fff; }\n"
                                        ".f { padding: 0 2px; background: #1c1a14; }\n")
            (root / "b.html").write_text('<a href="#add">x</a>\n<p style="padding: 5px">y</p>\n<style>.k { color: #abc }</style>\n')
            (root / "c.js").write_text('el("a", { href: "#fee" });\nel("span", { style: "margin:-6px 0; color:#000" }, "x");\n')
            found = sorted(w for w, _ in tokens(root))
            self.assertEqual(found, sorted(["a.css:6", "a.css:7", "a.css:8", "a.css:9", "a.css:10", "a.css:10", "b.html:2", "b.html:3", "c.js:2", "c.js:2"]))


PAGES = sorted(p for p in SITE.rglob("*.html"))
TOOLS = ("haggle", "fineprint", "policybook", "returnby", "recallcheck")


class OneOfEach(unittest.TestCase):
    def test_every_page_has_a_title_a_description_and_the_icon(self):
        self.assertEqual(len(PAGES), 13)
        for p in PAGES:
            html, name = p.read_text(encoding="utf-8"), str(p.relative_to(SITE))
            title = re.findall(r"<title>([^<]*)</title>", html)
            self.assertEqual(len(title), 1, name)
            # "<Page> \u2014 <what it answers> | Counter"; the first page is the product itself
            self.assertRegex(title[0], r"^Counter \u2014 \S.+$" if name == "index.html" else r"^\S.+ \u2014 \S.+ \| Counter$", name)
            said = re.findall(r'<meta name="description" content="([^"]+)">', html)
            self.assertEqual(len(said), 1, name)
            self.assertTrue(40 <= len(said[0]) <= 160 and said[0].endswith(".") and said[0].count(". ") == 0, name + ": one sentence")
            self.assertIn('<link rel="icon" type="image/svg+xml" href="/assets/counter.svg">', html, name)
        self.assertTrue((SITE / "assets" / "counter.svg").is_file())

    def test_one_stylesheet_and_a_small_file_for_a_tool(self):
        self.assertEqual(sorted(str(p.relative_to(SITE)) for p in SITE.rglob("app.css")), ["assets/app.css"])
        shared = len((SITE / "assets" / "app.css").read_text(encoding="utf-8").splitlines())
        for tool in TOOLS:
            html = (SITE / tool / "index.html").read_text(encoding="utf-8")
            self.assertEqual(re.findall(r'<link rel="stylesheet" href="([^"]+)">', html), ["/assets/app.css", "/%s/%s.css" % (tool, tool)], tool)
            self.assertNotIn("<style", html, tool)
            own = len((SITE / tool / (tool + ".css")).read_text(encoding="utf-8").splitlines())
            self.assertLess(own, shared // 4, tool + ": the page's own file stays small")

    def test_deleting_asks_in_the_page_never_in_the_browsers_own_box(self):
        for p in sorted(SITE.rglob("*.js")):
            js = p.read_text(encoding="utf-8")
            self.assertIsNone(re.search(r"(?<![\w.])(?:window\.)?(?:alert|confirm|prompt)\(", js), str(p.relative_to(SITE)))
        app = (SITE / "assets" / "app.js").read_text(encoding="utf-8")
        for needle in ('role: "alertdialog"', '"Keep it"', '"Delete " + (o.button || o.thing)', "showModal()", "function busy(button, label)", '"aria-busy"', '"Try again"'):
            self.assertIn(needle, app)
        for tool in TOOLS:
            self.assertIn("DK.confirmDelete(", (SITE / tool / (tool + ".js")).read_text(encoding="utf-8"), tool)
            self.assertIn("DK.run(", (SITE / tool / (tool + ".js")).read_text(encoding="utf-8"), tool)

    def test_money_is_written_by_currency_in_one_place(self):
        import sys
        sys.path.insert(0, str(SITE.parent))
        from counter.core.money import MINOR_DIGITS
        app = (SITE / "assets" / "app.js").read_text(encoding="utf-8")
        table = re.search(r"const MINOR_DIGITS = \{([^}]*)\}", app).group(1)
        self.assertEqual({k: int(v) for k, v in re.findall(r"(\w+): (\d)", table)}, MINOR_DIGITS)     # the server's own table
        for p in sorted(SITE.rglob("*.js")):
            js = p.read_text(encoding="utf-8")
            self.assertIsNone(re.search(r"(?:minor\w*|total|amount)\)?\s*/\s*100\b|\*\s*100\)|toFixed\(2\)", js), str(p.relative_to(SITE)) + " divides money by 100 on its own")


class TextSize(unittest.TestCase):
    def test_no_text_under_12_px(self):
        self.assertEqual(scan(), [], "text sizes under %d px" % MIN_PX)

    def test_the_scan_finds_small_sizes(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "a.css").write_text(".x { font-size: 11px }\n.y { font: bold 0.6rem sans-serif }\n.z { font-size: 12px }\n")
            (root / "b.html").write_text('<style>.k { font-size: x-small }</style><p>a<small>b</small></p>\n')
            (root / "c.js").write_text('el("span", { style: "font-size: 8pt" }, "x");\n')
            found = sorted(w for w, _ in scan(root))
            self.assertEqual(found, ["a.css:1", "a.css:2", "b.html:1", "b.html:1", "c.js:1"])


if __name__ == "__main__":
    unittest.main()
