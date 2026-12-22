"""Set an independent seller's own return note for one order beside the store's saved policy.

python3 skills/policybook/scripts/seller_note.py "STORE NAME" "NOTE TEXT" [--date YYYY-MM-DD] [--channel online|store] [--order-ref REF]
"""
from __future__ import annotations

import argparse
import sys

from _client import run


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("store")
    p.add_argument("note_text")
    p.add_argument("--date")
    p.add_argument("--channel", default="online", choices=["online", "store"])
    p.add_argument("--order-ref", default="")
    a = p.parse_args()

    def go(c):
        r = c.call("POST", "/policies/seller-note", {"merchant": a.store, "note_text": a.note_text, "date": a.date, "channel": a.channel,
                                                     "order_ref": a.order_ref})
        d = r["data"]
        return {"status": r["status"], "order_specific": d["order_specific"], "general_rule": d["general_rule"], "missing": r["missing"],
                "result_id": r["result_id"]}
    return run(go)


if __name__ == "__main__":
    sys.exit(main())
