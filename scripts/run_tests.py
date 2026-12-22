"""Run unit tests the way `python3 -m unittest discover` does, and also fail when any test was skipped.

A skipped test checks nothing, so a run with a skip is not a pass. Usage:
  python3 scripts/run_tests.py [-s START_DIR] [-p PATTERN] [-t TOP_DIR]
Exit code: 0 when every test ran and passed; 1 on a failure, an error, an unexpected success, a skip, or no tests at all.
"""
from __future__ import annotations

import argparse
import pathlib
import sys
import unittest
from typing import Optional

ROOT = str(pathlib.Path(__file__).resolve().parents[1])
if ROOT not in sys.path:  # so `import counter` works without PYTHONPATH
    sys.path.insert(0, ROOT)


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="unittest discovery where a skipped test is a failure")
    ap.add_argument("-s", "--start", default="tests")
    ap.add_argument("-p", "--pattern", default="test*.py")
    ap.add_argument("-t", "--top", default=None)
    a = ap.parse_args(argv)
    suite = unittest.defaultTestLoader.discover(a.start, pattern=a.pattern, top_level_dir=a.top)
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    for test, why in result.skipped:
        print(f"SKIPPED (counts as a failure): {test}: {why}", file=sys.stderr)
    if result.skipped:
        print(f"{len(result.skipped)} test(s) were skipped; a skipped test checks nothing", file=sys.stderr)
    if result.testsRun == 0:
        print("no tests were found", file=sys.stderr)
    ok = result.wasSuccessful() and not result.skipped and not result.unexpectedSuccesses and result.testsRun > 0
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
