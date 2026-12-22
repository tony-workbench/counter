"""The online version is built from the same pages and program (scripts/build_pages.py); the two downloads are replaced here."""
import importlib.util
import io
import re
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("build_pages", ROOT / "scripts" / "build_pages.py")
build_pages = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build_pages)
ZONES = {"tzdata/__init__.py": b"", "tzdata/zoneinfo/UTC": b"TZif"}


class OnlineBuild(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.out = Path(cls.tmp.name) / "site"
        with mock.patch.object(build_pages, "runtime", lambda tgz: {n: b"x" for n in build_pages.RUNTIME}), \
                mock.patch.object(build_pages, "zones", lambda whl: dict(ZONES)), mock.patch("builtins.print"):
            build_pages.build(cls.out, "/some-folder", None)
        cls.pages = {p.relative_to(cls.out).as_posix(): p.read_text(encoding="utf-8") for p in cls.out.rglob("*.html")}
        cls.program = zipfile.ZipFile(io.BytesIO((cls.out / "engine" / "program.zip").read_bytes()))

    @classmethod
    def tearDownClass(cls):
        cls.program.close()
        cls.tmp.cleanup()

    def test_every_page_is_built_and_points_inside_its_folder(self):
        self.assertEqual(sorted(self.pages), sorted(p.relative_to(ROOT / "site").as_posix() for p in (ROOT / "site").rglob("*.html")))
        for name, text in self.pages.items():
            for target in re.findall(r'\b(?:href|src)="(/[^"]*)"', text):
                self.assertTrue(target.startswith("/some-folder/"), (name, target))
                path = self.out / target[len("/some-folder/"):].split("#")[0]
                self.assertTrue(path.is_file() or (path / "index.html").is_file(), (name, target))

    def test_the_browser_engine_loads_before_every_script_of_a_page(self):
        for name, text in self.pages.items():
            scripts = re.findall(r'<script src="([^"]*)"', text)
            self.assertEqual(scripts[0], "/some-folder/engine/browser.js", name)
            self.assertEqual(scripts.count(scripts[0]), 1, name)
            self.assertIn("default-src 'self'", text)

    def test_no_page_script_writes_an_address_that_skips_the_folder(self):
        """Every address a script makes goes through the helper that adds the folder, or names it itself."""
        skips = re.compile(r'''fetch\(\s*["']/|\.(?:href|src)\s*=\s*["']/|location\.(?:href|pathname)\s*=\s*["']/|location\.(?:assign|replace)\(\s*["']/''')
        for p in sorted((ROOT / "site").rglob("*.js")) + sorted((ROOT / "site").rglob("*.html")):
            self.assertIsNone(skips.search(p.read_text(encoding="utf-8")), p.relative_to(ROOT).as_posix())
        for name in ("assets/app.js", "assets/counter.js", "assets/route.js"):         # the three helpers that make an element
            self.assertIn("place(k, v)", (ROOT / "site" / name).read_text(encoding="utf-8"), name)
        self.assertIn('fetch(BASE + "/replay/purchase.json")', (ROOT / "site" / "assets" / "counter.js").read_text(encoding="utf-8"))
        self.assertTrue((self.out / "replay" / "purchase.json").is_file())

    def test_every_api_call_of_a_page_can_be_answered_in_the_browser(self):
        for p in sorted((ROOT / "site").rglob("*.js")):
            for call in re.findall(r'\b(\w+(?:\.\w+)?)\("/api" \+ path', p.read_text(encoding="utf-8")):
                self.assertIn(call, ("ask", "DK.ask", "Counter.ask"), p.relative_to(ROOT).as_posix())
        engine = (self.out / "engine" / "browser.js").read_text(encoding="utf-8")
        self.assertIn('window.COUNTER_BASE = "/some-folder"', engine)
        self.assertIn("window.COUNTER_FETCH", engine)
        self.assertNotIn("__", (self.out / "engine" / "worker.js").read_text(encoding="utf-8").replace("__init__", ""))

    def test_help_offers_no_form_that_reaches_nobody(self):
        text = self.pages["help.html"]
        self.assertNotIn('id="support"', text)
        self.assertIn("Where this page runs", text)
        self.assertIn("The online version has no model", text)
        self.assertNotRegex(text, r"(local|online):(start|end)|__[A-Z_]+__")
        self.assertIn('id="support"', (ROOT / "site" / "help.html").read_text(encoding="utf-8"))

    def test_the_program_is_the_package_its_lists_the_measurements_and_the_time_zones(self):
        names = self.program.namelist()
        code = sorted(p.relative_to(ROOT).as_posix() for p in (ROOT / "counter").rglob("*.py"))
        evidence = sorted(p.relative_to(ROOT).as_posix() for p in (ROOT / "evidence" / "purchase").glob("*.json"))
        from counter import REFERENCE_DATA
        self.assertEqual(sorted(names), sorted([*code, *REFERENCE_DATA, *evidence, *ZONES]))
        self.assertTrue(evidence)
        self.assertFalse([n for n in names if n.startswith(("eval/", "tests/", "docs/", "scripts/", "site/"))])
        self.assertEqual(self.program.read(evidence[0]), (ROOT / evidence[0]).read_bytes())

    def test_the_browser_answers_through_the_same_function_as_the_server(self):
        worker = (ROOT / "pages" / "worker.js").read_text(encoding="utf-8")
        self.assertIn("platform.respond(method, path, token, raw, purpose, key)", worker)
        self.assertIn("self.fetch = self.XMLHttpRequest = self.WebSocket = self.EventSource = undefined", worker)

    def test_a_changed_download_is_refused(self):
        for fetch in (build_pages.runtime, build_pages.zones):
            with tempfile.NamedTemporaryFile() as f, self.assertRaises(SystemExit):
                f.write(b"not what was pinned")
                f.flush()
                fetch(f.name)


class OneFunctionAnswers(unittest.TestCase):
    """Platform.respond is the whole API: the HTTP handler and the browser build pass it the same six things."""

    def setUp(self):
        from counter import server
        self.tmp = tempfile.TemporaryDirectory()
        self.kit, self.platform = server.build(self.tmp.name)

    def tearDown(self):
        self.kit.db.close()
        self.tmp.cleanup()

    def test_status_codes_and_answers_for_each_kind_of_route(self):
        r = self.platform.respond
        code, s = r("POST", "/session/anonymous", "", "{}")
        token = s["token"]
        self.assertEqual((code, r("GET", "/session", token)[0], r("GET", "/session/", token)[0]), (200, 200, 200))
        self.assertEqual(r("GET", "/reader", ""), (200, {"on": False, "sent_to": None}))
        self.assertEqual(r("GET", "/outbound", token)[1]["left_this_computer"], 0)
        self.assertEqual(r("POST", "/outbound/ask-first", token, '{"on": true}')[0], 200)
        self.assertTrue(r("GET", "/evidence/purchase")[1]["sets"])
        self.assertEqual(r("GET", "/todos", token)[0], 200)                                  # a platform route
        code, opened = r("POST", "/deal/counters/open", token, b'{"title": "Shop"}', "open_counter")   # a tool's route, body as bytes
        self.assertEqual((code, bool(opened["code"])), (200, True))
        self.assertEqual(r("GET", "/deal/list?purpose=list_deals", token)[0], 200)            # the purpose in the address
        self.assertEqual(r("POST", "/agents/buyer/recall", token, "{}")[1]["known"], {})
        self.assertEqual(r("GET", "/results/none", token)[0], 403)                           # a route with a part that changes
        self.assertEqual([r(*a)[0] for a in (("GET", "/session", "wrong"), ("POST", "/route", token, "not json"), ("POST", "/route", token, "[]"),
                                             ("GET", "/nowhere", token), ("POST", "/me/delete", token, "{}"))], [401, 400, 400, 404, 400])
        self.assertEqual(r("POST", "/me/delete", token, '{"confirm": "delete everything"}')[0], 200)
        self.assertEqual(r("GET", "/session", token)[0], 401)


if __name__ == "__main__":
    unittest.main()
