"""Run the Return By unit tests and store the counts in evidence/returnby/tests.json (so published test counts
come from a script). No run time or timestamp is stored, so the file is byte-reproducible.
Run: python3 eval/returnby/run_tests.py"""
from __future__ import annotations

import io
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

COMMAND = "python3 -m unittest discover -s tests -p 'test_returnby_*.py'"


def main() -> int:
    suite = unittest.defaultTestLoader.discover(str(ROOT / "tests"), pattern="test_returnby_*.py", top_level_dir=str(ROOT / "tests"))
    buf = io.StringIO()
    res = unittest.TextTestRunner(stream=buf, verbosity=1).run(suite)
    out = {"product": "returnby", "generated_by": "eval/returnby/run_tests.py", "command": COMMAND,
           "ran": res.testsRun, "failures": len(res.failures), "errors": len(res.errors), "skipped": len(res.skipped),
           "ok": res.wasSuccessful(),
           "files": sorted(p.name for p in (ROOT / "tests").glob("test_returnby_*.py")),
           # the shape every evidence file shares (counter/validate.py)
           "denominator": res.testsRun,
           "measured": {"passed": res.testsRun - len(res.failures) - len(res.errors) - len(res.skipped), "ran": res.testsRun,
                        "failures": len(res.failures), "errors": len(res.errors), "skipped": len(res.skipped)},
           "sample_source": "unit tests in tests/test_returnby_*.py over made-up stores and orders"}
    path = ROOT / "evidence" / "returnby" / "tests.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, indent=1) + "\n")
    print(json.dumps(out, indent=1))
    if not res.wasSuccessful():
        print(buf.getvalue(), file=sys.stderr)
    return 0 if res.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
