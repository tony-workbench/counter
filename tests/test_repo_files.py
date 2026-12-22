"""Repository files that guard the checks themselves: the workflows, the pull request template, the list of
environment variables, and the two small scripts verify.sh runs (a skipped test fails; English only in every text file)."""
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"
USES = re.compile(r"^\s*(?:-\s*)?uses:\s*(\S+?)@(\S+)", re.M)


def text(*parts) -> str:
    return ROOT.joinpath(*parts).read_text(encoding="utf-8")


def top_key(doc: str, key: str) -> str:
    """The block under one top-level key of a workflow file, as text."""
    m = re.search(rf"^{key}:[^\n]*\n((?:[ \t]+[^\n]*\n|\n)*)", doc, re.M)
    return (m.group(0) if m else "")


class Workflows(unittest.TestCase):
    def test_ci_runs_verify_on_pull_requests_only(self):
        ci = text(".github", "workflows", "ci.yml")
        on = top_key(ci, "on")
        self.assertEqual(re.findall(r"^  (\w+):", on, re.M), ["pull_request"], on)
        self.assertNotIn("pull_request_target", ci)
        self.assertRegex(ci, r"(?m)^\s+- run: \./verify\.sh\s*$")

    def test_ci_has_read_only_permissions_and_a_time_limit(self):
        ci = text(".github", "workflows", "ci.yml")
        self.assertEqual(top_key(ci, "permissions").split(), ["permissions:", "contents:", "read"])
        self.assertNotRegex(ci, r":\s*write\b")
        self.assertRegex(ci, r"(?m)^\s+timeout-minutes: 15\s*$")

    def test_every_checkout_drops_its_credentials(self):
        for name in ("ci.yml", "pages.yml"):
            doc = text(".github", "workflows", name)
            steps = re.findall(r"uses: actions/checkout@[^\n]*\n((?:\s{8,}[^\n]*\n)*)", doc)
            self.assertTrue(steps, name)
            for block in steps:
                self.assertRegex(block, r"persist-credentials: false", name)

    def test_every_action_is_pinned_to_a_commit_and_the_same_one_everywhere(self):
        seen = {}
        for path in sorted(WORKFLOWS.glob("*.yml")):
            found = USES.findall(path.read_text(encoding="utf-8"))
            self.assertTrue(found, path.name)
            for action, ref in found:
                self.assertRegex(ref, r"^[0-9a-f]{40}$", f"{path.name}: {action} is not pinned to a commit")
                seen.setdefault(action, set()).add(ref)
        self.assertIn("actions/checkout", seen)
        for action, refs in seen.items():
            self.assertEqual(len(refs), 1, f"{action} is pinned to different commits in different workflows")

    def test_pages_workflow_still_runs_the_checks_before_it_publishes(self):
        pages = text(".github", "workflows", "pages.yml")
        self.assertLess(pages.index("./verify.sh"), pages.index("build_pages.py"))


class PullRequestTemplate(unittest.TestCase):
    def test_it_has_the_four_sections_in_order(self):
        doc = text(".github", "PULL_REQUEST_TEMPLATE.md")
        self.assertEqual(re.findall(r"^## (.+)$", doc, re.M), ["What changed", "Why", "How it was checked", "What is not covered"])


class EnvExample(unittest.TestCase):
    def test_it_names_every_variable_the_configuration_module_reads_and_gives_no_value(self):
        names = set(re.findall(r"\b(COUNTER_[A-Z][A-Z_]*[A-Z]|FAL_KEY)\b", text("counter", "config.py")))
        self.assertIn("COUNTER_HOME", names)
        self.assertIn("FAL_KEY", names)
        example = text(".env.example")
        listed = dict(re.findall(r"^#?\s*([A-Z][A-Z0-9_]*)=(.*)$", example, re.M))
        self.assertEqual(sorted(names - set(listed)), [], "variables missing from .env.example")
        self.assertEqual({k: v for k, v in listed.items() if v.strip()}, {}, ".env.example must not carry values")


class SkippedTestsFail(unittest.TestCase):
    def run_in(self, body: str):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "test_one.py").write_text("import unittest\n\n\nclass T(unittest.TestCase):\n" + body, encoding="utf-8")
            return subprocess.run([sys.executable, str(ROOT / "scripts" / "run_tests.py"), "-s", tmp], capture_output=True, text=True, timeout=120)

    def test_a_passing_run_exits_zero(self):
        self.assertEqual(self.run_in("    def test_a(self):\n        self.assertTrue(True)\n").returncode, 0)

    def test_a_skipped_test_exits_non_zero_and_is_named(self):
        done = self.run_in("    def test_a(self):\n        self.assertTrue(True)\n\n    def test_b(self):\n        self.skipTest('evidence missing')\n")
        self.assertEqual(done.returncode, 1)
        self.assertIn("test_b", done.stderr)
        self.assertIn("evidence missing", done.stderr)

    def test_a_failing_test_and_an_empty_folder_exit_non_zero(self):
        self.assertEqual(self.run_in("    def test_a(self):\n        self.assertTrue(False)\n").returncode, 1)
        with tempfile.TemporaryDirectory() as tmp:
            done = subprocess.run([sys.executable, str(ROOT / "scripts" / "run_tests.py"), "-s", tmp], capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 1)

    def test_verify_runs_every_unit_test_step_through_it(self):
        script = text("verify.sh")
        self.assertNotIn("-m unittest", script)
        self.assertIn("scripts/run_tests.py", script)
        self.assertEqual(len(re.findall(r'^step "[^"]+" tests ', script, re.M)), 3)


class EnglishOnly(unittest.TestCase):
    HAN = chr(0x4E2D) + chr(0x6587)

    def scan(self, files: dict):
        with tempfile.TemporaryDirectory() as tmp:
            for name, data in files.items():
                path = Path(tmp, name)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))
            done = subprocess.run([sys.executable, str(ROOT / "scripts" / "english_only.py"), tmp], capture_output=True, text=True, timeout=120)
        return done.returncode, done.stdout

    def test_clean_files_pass(self):
        code, out = self.scan({"a.yml": "name: checks\n", "LICENSE": "plain words\n", "pic.svg": "<svg><text>ok</text></svg>\n"})
        self.assertEqual((code, out.strip()), (0, "no CJK characters"))

    def test_each_newly_covered_kind_of_file_is_scanned(self):
        for name in ("flow.yml", "flow.yaml", "pic.svg", "rows.jsonl", "NOTES", "deep/folder/Makefile"):
            code, out = self.scan({name: "first line\nsecond " + self.HAN + "\n"})
            self.assertEqual(code, 1, name)
            self.assertIn(f"{name}:2", out)

    def test_an_escaped_character_in_json_lines_counts(self):
        code, out = self.scan({"rows.jsonl": '{"a": "\\u4e2d"}\n'})
        self.assertEqual(code, 1)
        self.assertIn("rows.jsonl:1", out)

    def test_binary_files_and_data_folders_are_left_out(self):
        code, _ = self.scan({"blob": b"\x00\x01" + self.HAN.encode("utf-8"), "latin": b"\xff\xfe\xfa",
                             ".git/HEAD": self.HAN, ".counter-data/note": self.HAN})
        self.assertEqual(code, 0)

    def test_verify_uses_it(self):
        self.assertIn("scripts/english_only.py", text("verify.sh"))


if __name__ == "__main__":
    unittest.main()
