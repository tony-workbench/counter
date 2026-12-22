"""Read a store's policy text, or save it to the user's book.

python3 skills/policybook/scripts/add_store.py "STORE NAME" --text-file policy.txt [--url LINK] [--effective YYYY-MM-DD]
       [--channel online|store|both] [--set GROUP=VALUE ...] [--replace VERSION_ID] [--save]

Without --save it only shows what the text says. --set enters or corrects a value the user gave you: GROUP=JSON,
GROUP=none (the store does not offer it) or GROUP=not-said. It is stored as "entered by you", never as a quote.
"""
from __future__ import annotations

import argparse
import sys

from _client import field_view, run


def main() -> int:
    from counter.policybook.cli import entry_args, entry_of, fields_from
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    entry_args(p)
    p.add_argument("--set", action="append", default=[], metavar="GROUP=VALUE")
    p.add_argument("--replace", metavar="VERSION_ID")
    p.add_argument("--save", action="store_true")
    a = p.parse_args()

    def go(c):
        if not a.save:
            r = c.read_policy(**entry_of(a))
            return {"saved": False, "effective": r["effective"], "to_fill": r["to_fill"], "fields": [field_view(f) for f in r["fields"]]}
        r = c.save_policy(**entry_of(a), fields=fields_from(a.set), **({"version_id": a.replace} if a.replace else {}))
        return {k: r[k] for k in ("saved", "merchant_id", "merchant_name", "version_id", "version", "effective_from",
                                  "effective_from_basis", "channel_scope")} | {"fields": [field_view(f) for f in r["fields"]]}
    return run(go)


if __name__ == "__main__":
    sys.exit(main())
