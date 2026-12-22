"""One configuration module: nothing else reads the environment, and every setting is read when it is asked for."""
import os
import re
import unittest
from pathlib import Path
from unittest import mock

from counter import config

ROOT = Path(__file__).resolve().parent.parent
READS = re.compile(r"\bos\.environ\b|\bos\.getenv\b|\bfrom os import [^\n]*\b(environ|getenv)\b|\bos\.putenv\b")


class OnlyOneModuleReadsTheEnvironment(unittest.TestCase):
    def test_no_other_module_of_the_package_touches_it(self):
        found = [str(p.relative_to(ROOT)) for p in sorted((ROOT / "counter").rglob("*.py"))
                 if p.name != "config.py" and READS.search(p.read_text(encoding="utf-8"))]
        self.assertEqual(found, [])
        self.assertTrue(READS.search((ROOT / "counter" / "config.py").read_text(encoding="utf-8")))

    def test_every_variable_the_package_names_is_defined_here(self):
        defined = set(re.findall(r'"((?:COUNTER_[A-Z_]+)|FAL_KEY)"', (ROOT / "counter" / "config.py").read_text(encoding="utf-8")))
        for name in ("COUNTER_HOME", "COUNTER_DEBUG", "COUNTER_HTTP_LOG", "COUNTER_WORKER_SECONDS", "COUNTER_HOST_NAME", "COUNTER_LIVE_RECALLS",
                     "COUNTER_LIVE_LINKS", "COUNTER_LIVE_LABELS", "COUNTER_TESTPACK_SETS", "FAL_KEY"):
            self.assertIn(name, defined)
        used = set()
        for p in (ROOT / "counter").rglob("*.py"):
            used |= set(re.findall(r"\bCOUNTER_[A-Z][A-Z_]*[A-Z]\b", p.read_text(encoding="utf-8")))
        self.assertEqual(sorted(used - defined), [])


class ReadWhenAsked(unittest.TestCase):
    def test_a_variable_set_after_import_is_heard(self):
        with mock.patch.dict(os.environ, {"COUNTER_HOME": "/tmp/somewhere-else", "COUNTER_LIVE_LINKS": "1", "FAL_KEY": "  k  ",
                                          "COUNTER_HOST_NAME": " Shop.Test "}):
            self.assertEqual(config.home(), Path("/tmp/somewhere-else").resolve())
            self.assertEqual((config.live_links(), config.reader_key(), config.host_name()), (True, "k", "shop.test"))
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(config.home(), Path(".counter-data").resolve())
            self.assertEqual((config.live_links(), config.live_recalls(), config.live_labels(), config.debug(), config.http_log()),
                             (False, False, False, False, False))
            self.assertEqual((config.reader_key(), config.host_name(), config.testpack_sets(), config.recall_failures()), ("", "", None, set()))

    def test_values_are_typed(self):
        for raw, want in (("", 3.0), ("0.5", 0.5), ("abc", 3.0), ("-1", 3.0), ("0", 3.0), ("nan", 3.0), ("inf", 3.0), ("0.0001", 0.05)):
            with mock.patch.dict(os.environ, {"COUNTER_WORKER_SECONDS": raw}):
                self.assertEqual(config.worker_seconds(), want, raw)
        with mock.patch.dict(os.environ, {"COUNTER_LIVE_RECALLS": "true", "COUNTER_RECALL_FAIL": "a, b,,", "COUNTER_NOTIFY_FAIL": "yes"}):
            self.assertEqual((config.live_recalls(), config.recall_failures(), config.notify_fails()), (False, {"a", "b"}, True))
        with mock.patch.dict(os.environ, {"COUNTER_TESTPACK_SETS": str(ROOT / "no-such-folder")}):
            self.assertIsNone(config.testpack_sets())
        with mock.patch.dict(os.environ, {"COUNTER_TESTPACK_SETS": str(ROOT / "tests")}):
            self.assertEqual(config.testpack_sets(), ROOT / "tests")


if __name__ == "__main__":
    unittest.main()
