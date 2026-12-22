"""The saved policy in force for a store, date, channel and seller; without a store, the stores in the user's book.

python3 skills/policybook/scripts/lookup.py ["STORE NAME"] [--date YYYY-MM-DD] [--channel online|store] [--seller third_party]
"""
from __future__ import annotations

import argparse
import sys

from _client import field_view, run


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("store", nargs="?")
    p.add_argument("--date")
    p.add_argument("--channel", default="online", choices=["online", "store"])
    p.add_argument("--seller", default="first_party", choices=["first_party", "third_party"])
    a = p.parse_args()

    def go(c):
        if not a.store:
            return c.call("GET", "/policies/stores", {})
        r = c.policies(merchant=a.store, date=a.date, channel=a.channel, seller=a.seller)
        d = r["data"]
        return {"status": r["status"], "status_text": d["status_text"], "missing": r["missing"],
                **{k: d.get(k) for k in ("query", "merchant_id", "merchant_name", "record_version", "version_id", "effective_from",
                                         "effective_to", "effective_from_basis", "source_url", "added_at", "suggestions")},
                "fields": [field_view(f) for f in d["fields"]], "result_id": r["result_id"], "rule_version": r["rule_version"]}
    return run(go)


if __name__ == "__main__":
    sys.exit(main())
