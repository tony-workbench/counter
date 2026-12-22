"""python3 -m counter.policybook <command>: your own book of store policies, kept in COUNTER_HOME or ./.counter-data.

Every command prints JSON. A value the text did not give can be entered with --set, for example
  --set return_window='{"days": 30, "start_event": "delivery"}'   or   --set price_adjustment=none   (not offered)
"""
from __future__ import annotations

import argparse
import json
import sys
from typing import TYPE_CHECKING, Any, Sequence

from counter.core.kit import Conflict, InputError

if TYPE_CHECKING:
    from counter.sdk import Client


def _read_file(path: str) -> str:
    if path == "-":
        return sys.stdin.read()
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def fields_from(pairs: list[str]) -> dict:
    """GROUP=JSON, GROUP=none (the store does not offer it) or GROUP=not-said, as the fields of a save call."""
    out = {}
    for pair in pairs:
        group, sep, raw = pair.partition("=")
        if not sep:
            raise InputError(f"--set needs GROUP=VALUE, got {pair!r}")
        if raw == "none":
            out[group] = {"status": "explicitly_not_offered"}
        elif raw == "not-said":
            out[group] = {"status": "not_stated"}
        else:
            try:
                out[group] = {"status": "stated", "value": json.loads(raw)}
            except json.JSONDecodeError as exc:
                raise InputError(f"--set {group}: the value is not JSON ({exc.msg})") from exc
    return out


def entry_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("name", help="the store's name")
    p.add_argument("--text-file", help="file with the pasted policy text (- reads standard input)")
    p.add_argument("--url", default="", help="link to the policy page")
    p.add_argument("--effective", default="", help="YYYY-MM-DD, when the text gives no date")
    p.add_argument("--channel", default="both", choices=["online", "store", "both"])


def entry_of(a: argparse.Namespace) -> dict:
    return {"name": a.name, "text": _read_file(a.text_file) if a.text_file else "", "url": a.url, "effective_date": a.effective, "channel": a.channel}


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python3 -m counter.policybook", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    entry_args(sub.add_parser("read", help="show what the text says, save nothing"))
    add = sub.add_parser("add", help="save a store's policy as a new version")
    entry_args(add)
    add.add_argument("--set", action="append", default=[], metavar="GROUP=VALUE", help="enter or correct a value by hand")
    add.add_argument("--replace", metavar="VERSION_ID", help="edit this saved version instead")
    sub.add_parser("stores", help="list your stores")
    lk = sub.add_parser("lookup", help="the version in force for a date and channel")
    lk.add_argument("store")
    lk.add_argument("--date")
    lk.add_argument("--channel", default="online", choices=["online", "store"])
    lk.add_argument("--seller", default="first_party", choices=["first_party", "third_party"])
    sub.add_parser("versions", help="saved versions of a store").add_argument("store")
    d = sub.add_parser("diff", help="what changed between two versions (the newest two by default)")
    d.add_argument("store")
    d.add_argument("--from", dest="frm")
    d.add_argument("--to")
    w = sub.add_parser("warranty", help="who handles a warranty claim")
    w.add_argument("store", nargs="?")
    e = sub.add_parser("export", help="JSON, CSV or schema.org JSON-LD")
    e.add_argument("--format", default="json", choices=["json", "csv", "jsonld"])
    e.add_argument("--store")
    e.add_argument("--out")
    sub.add_parser("import", help="add the versions of a JSON file").add_argument("file")
    sub.add_parser("validate", help="check a record file; exit 1 when refused").add_argument("file")
    rm = sub.add_parser("delete", help="delete a store or one version, and everything derived from it")
    rm.add_argument("store", nargs="?")
    rm.add_argument("--version-id")
    return p


def run(a: argparse.Namespace, c: Client) -> tuple[dict[str, Any] | str, int]:
    """One command on a Client. Returns (output, exit code)."""
    if a.cmd == "read":
        return c.read_policy(**entry_of(a)), 0
    if a.cmd == "add":
        return c.save_policy(**entry_of(a), fields=fields_from(a.set), **({"version_id": a.replace} if a.replace else {})), 0
    if a.cmd == "stores":
        return c.call("GET", "/policies/stores", {}), 0
    if a.cmd == "lookup":
        r = c.policies(merchant=a.store, date=a.date, channel=a.channel, seller=a.seller)
        return r, 0
    if a.cmd == "versions":
        return c.call("GET", "/policies/versions", {"merchant": a.store}), 0
    if a.cmd == "diff":
        return c.call("GET", "/policies/diff", {k: v for k, v in (("merchant", a.store), ("from", a.frm), ("to", a.to)) if v}), 0
    if a.cmd == "warranty":
        return c.call("GET", "/policies/warranty", {"merchant": a.store} if a.store else {}), 0
    if a.cmd == "delete":
        return c.delete_policy(**({"version_id": a.version_id} if a.version_id else {"merchant": a.store})), 0
    if a.cmd == "export":
        out = c.call("GET", "/policies/export", {"format": a.format, **({"merchant": a.store} if a.store else {})})
        if not a.out:
            return out["content"], 0
        with open(a.out, "w", encoding="utf-8") as fh:
            fh.write(out["content"])
        return {"wrote": a.out, "count": out["count"], "format": out["format"]}, 0
    try:
        doc = json.loads(_read_file(a.file))
    except json.JSONDecodeError as exc:
        raise InputError(f"{a.file} is not JSON: {exc.msg}") from exc
    if a.cmd == "import":
        return c.call("POST", "/policies/import", {"file": doc}), 0
    out = c.call("POST", "/policies/validate", {"records": doc})
    return out, 0 if out["valid"] else 1


def main(argv: Sequence[str] | None = None) -> int:
    a = parser().parse_args(argv)
    from counter.sdk import Client
    c = Client(remember=True)
    try:
        out, code = run(a, c)
    except (InputError, Conflict, PermissionError, OSError) as exc:
        out, code = {"error": str(exc)}, 2
    finally:
        c.kit.db.close()
    print(out.rstrip("\n") if isinstance(out, str) else json.dumps(out, indent=1, default=str))
    return code


if __name__ == "__main__":
    sys.exit(main())
