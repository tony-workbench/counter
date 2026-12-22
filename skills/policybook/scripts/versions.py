"""A store's saved versions, or what changed between two of them (the newest two by default).

python3 skills/policybook/scripts/versions.py "STORE NAME" [--diff] [--from VERSION --to VERSION]
"""
from __future__ import annotations

import argparse
import sys

from _client import run


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("store")
    p.add_argument("--diff", action="store_true")
    p.add_argument("--from", dest="frm")
    p.add_argument("--to")
    a = p.parse_args()

    def go(c):
        if not (a.diff or a.frm or a.to):
            return c.call("GET", "/policies/versions", {"merchant": a.store})
        return c.call("GET", "/policies/diff", {k: v for k, v in (("merchant", a.store), ("from", a.frm), ("to", a.to)) if v})
    return run(go)


if __name__ == "__main__":
    sys.exit(main())
