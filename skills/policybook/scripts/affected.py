"""Which of the user's orders does a policy change affect, and why.

python3 skills/policybook/scripts/affected.py "STORE NAME" PREVIOUS_VERSION NEW_VERSION orders.json
orders.json: [{"order_id": "...", "purchase_date": "YYYY-MM-DD", "delivery_date": "YYYY-MM-DD", "category": "..."}]
"""
from __future__ import annotations

import argparse
import json
import sys

from _client import run


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for name in ("store", "previous_version", "new_version", "orders_file"):
        p.add_argument(name)
    a = p.parse_args()

    def go(c):
        with open(a.orders_file, encoding="utf-8") as fh:
            orders = json.load(fh)
        r = c.call("POST", "/policies/affected", {"merchant": a.store, "previous_version": a.previous_version,
                                                  "new_version": a.new_version, "orders": orders})
        return {"status": r["status"], "summary": r["data"]["summary"], "orders": r["data"]["orders"], "missing": r["missing"],
                "quotes": [e["quote"] for e in r["evidence"]], "result_id": r["result_id"]}
    return run(go)


if __name__ == "__main__":
    sys.exit(main())
