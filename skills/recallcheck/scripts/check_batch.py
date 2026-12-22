#!/usr/bin/env python3
"""Compare many labels with the recall notices in a file (POST /recalls/batch, purpose check_recalls_batch). Nothing is saved."""
from __future__ import annotations

import argparse
import json

from _client import run


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--file", required=True, help="JSON file: a list of {ref, category, identifiers} or {\"items\": [...]}")
    ap.add_argument("--notices", help="JSON file with the recall notices to compare with")
    a = ap.parse_args()

    def check(c):
        with open(a.file, encoding="utf-8") as fh:
            data = json.load(fh)
        return c.call("POST", "/recalls/batch", {"items": data.get("items") if isinstance(data, dict) else data}, purpose="check_recalls_batch")
    return run(check, a.notices)


if __name__ == "__main__":
    raise SystemExit(main())
