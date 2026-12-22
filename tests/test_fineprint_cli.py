"""Fine Print command line, Skill script, web page files and content rules."""
from __future__ import annotations

import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from fixtures import contracts

ROOT = Path(__file__).resolve().parents[1]
FILES = [p for d in ("counter/fineprint", "site", "skills/fineprint", "eval/fineprint", "docs/fineprint", "evidence/fineprint")
         for p in (ROOT / d).rglob("*") if p.is_file() and p.suffix in (".py", ".md", ".html", ".js", ".json", ".sh", ".txt")
         and "real" not in p.parts and "__pycache__" not in p.parts]


def contract_file(name: str) -> str:
    """A made-up contract of tests/fixtures written to a text file, pages separated by form feeds."""
    pages = contracts.build(name)["pages"]
    path = os.path.join(tempfile.mkdtemp(prefix="fp-cli-"), name + ".txt")
    Path(path).write_text("\f".join(p.get("text") or "" for p in pages), encoding="utf-8")
    return path


class CliTest(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="fp-cli-")

    def run_cli(self, *argv):
        from counter.fineprint import cli
        buf, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):
            code = cli.main(["--home", self.home, *argv])
        return code, buf.getvalue() + err.getvalue()

    def test_review_your_own_file(self):
        code, out = self.run_cli("review", contract_file("page4-demo"), "--title", "Home service")
        self.assertEqual(code, 0)
        r = json.loads(out)
        card = next(c for c in r["clauses"] if c["clause"] == "Cancellation requirement")
        self.assertEqual(card["words"], "Cancel in writing at least 30 days before renewal.")
        self.assertEqual(card["where"], "page 4, section 6")
        self.assertIn("Which page has the renewal date?", card["to_confirm"])
        self.assertEqual(r["pages_not_read"], [6])
        self.assertEqual(r["status"], "partial")

    def test_the_other_commands_keep_one_workspace(self):
        r = json.loads(self.run_cli("review", contract_file("gym"))[1])
        self.assertIn("# Questions to ask before signing", self.run_cli("questions", r["result_id"])[1])
        rem = json.loads(self.run_cli("remind", r["result_id"], "--date", "2027-06-15", "--confirm")[1])
        self.assertEqual(rem["reminder"]["status"], "scheduled")
        self.assertIn("removed", self.run_cli("compare", contract_file("service-plan-v1"), contract_file("service-plan-v2"))[1])
        docs = json.loads(self.run_cli("list")[1])
        self.assertEqual(len(docs), 3)
        exported = self.run_cli("export")[1]
        self.assertEqual(json.loads(self.run_cli("delete", r["document_ref"])[1])["complete"], True)
        self.assertEqual(len(json.loads(self.run_cli("list")[1])), 2)
        path = os.path.join(self.home, "mine.json")
        Path(path).write_text(exported)
        self.home = tempfile.mkdtemp(prefix="fp-cli-")
        self.assertEqual(len(json.loads(self.run_cli("import", path)[1])["documents_reviewed"]), 3)

    def test_help_and_errors(self):
        r = subprocess.run([sys.executable, "-m", "counter.fineprint", "--help"], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0)
        for cmd in ("review", "compare", "questions", "remind", "list", "delete", "export", "import"):
            self.assertIn(cmd, r.stdout)
        code, out = self.run_cli("review", contract_file("long"), "--pages", "bad")
        self.assertEqual(code, 1)
        self.assertIn("error:", out)
        code, out = self.run_cli("questions", "res_nothing")
        self.assertEqual(code, 1)


class SkillTest(unittest.TestCase):
    def test_frontmatter(self):
        text = (ROOT / "skills/fineprint/SKILL.md").read_text()
        m = re.match(r"---\nname: ([a-z0-9-]+)\ndescription: (.+?)\n---\n", text, re.S)
        self.assertIsNotNone(m)
        self.assertEqual(m.group(1), "fineprint")

    def test_script_reads_a_contract_from_stdin(self):
        env = dict(os.environ, COUNTER_HOME=tempfile.mkdtemp(prefix="fp-skill-"))
        text = Path(contract_file("gym")).read_text()
        r = subprocess.run([sys.executable, str(ROOT / "skills/fineprint/scripts/fineprint.py"), "review", "-", "--title", "Gym"],
                           input=text, capture_output=True, text=True, env=env, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertTrue(any(c["clause"] == "Cancellation requirement" and "written notice" in c["words"] for c in out["clauses"]))
        for k in ("result_id", "status", "rule_version", "disclaimer"):
            self.assertIn(k, out)

    def test_script_missing_file_is_an_input_error(self):
        env = dict(os.environ, COUNTER_HOME=tempfile.mkdtemp(prefix="fp-skill-"))
        missing = os.path.join(tempfile.mkdtemp(prefix="fp-skill-"), "no-such-contract.txt")
        r = subprocess.run([sys.executable, str(ROOT / "skills/fineprint/scripts/fineprint.py"), "review", missing],
                           capture_output=True, text=True, env=env, timeout=120)
        self.assertEqual(r.returncode, 1)
        self.assertIn("error:", r.stderr)
        self.assertNotIn("Traceback", r.stderr)


class PageTest(unittest.TestCase):
    def test_first_screen_is_your_contract(self):
        html = (ROOT / "site/fineprint/index.html").read_text()
        js = (ROOT / "site/fineprint/fineprint.js").read_text()
        for needle in ('id="text"', 'id="title"', 'id="go"', 'id="docs"', 'id="file-box"', "/fineprint/fineprint.js", "Images and PDFs are not read"):
            self.assertIn(needle, html)
        self.assertNotIn('type="file" id="file"', html)
        for needle in ("DK.confirmDelete", "/fineprint/purge", "/fineprint/questions/export", "/correct", "drafts.bind", "envelopeFooter",
                       "scrollIntoView", '"/fineprint/documents"', "/fineprint/data/export", "/fineprint/data/import", '"/results/"',
                       "/fineprint/compare", "/fineprint/subscriptions/import"):
            self.assertIn(needle, js)


class ContentRulesTest(unittest.TestCase):
    def test_english_only_and_no_validity_claims(self):
        cjk = re.compile("[\u3000-\u9fff\uac00-\ud7af\uff00-\uffef]")
        banned = re.compile(r"\b(?:this contract is valid|valid contract|is enforceable|is unenforceable|never recalled)\b", re.I)
        for p in FILES:
            text = p.read_text(encoding="utf-8", errors="replace")
            self.assertIsNone(cjk.search(text), str(p))
            for m in banned.finditer(text):
                window = text[max(0, m.start() - 40):m.end()]
                self.assertRegex(window, r"(?i)not|never|whether|does not|no ", f"{p}: {m.group(0)}")


if __name__ == "__main__":
    unittest.main()
