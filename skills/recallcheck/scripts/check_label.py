#!/usr/bin/env python3
"""Compare one label with the recall notices in a file (POST /recalls/check, purpose check_recalls)."""
from __future__ import annotations

import argparse
import json

from _client import run

FIELDS = ["brand", "product_name", "model", "serial", "lot", "production_date", "best_by", "upc", "make", "model_year", "vin"]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--notices", help="JSON file with the recall notices to compare with")
    ap.add_argument("--json", help="full request body as JSON")
    ap.add_argument("--category", default="consumer_product", help="consumer_product, child_product, vehicle, child_car_seat, food or drug")
    for f in FIELDS:
        ap.add_argument("--" + f.replace("_", "-"), dest=f)
    a = ap.parse_args()
    return run(lambda c: c.check_recalls(json.loads(a.json) if a.json else {
        "category": a.category, "identifiers": {f: getattr(a, f) for f in FIELDS if getattr(a, f)}}), a.notices)


if __name__ == "__main__":
    raise SystemExit(main())
