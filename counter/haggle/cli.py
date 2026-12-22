"""python3 -m counter.haggle <command>

  check --item TEXT --budget AMOUNT --quote FILE|- [--seller NAME] [--quantity N] [--valid-until DATE] [--check-by HOW]
                         check a seller's quote (pasted text in a file, or - for stdin) against your all-in budget
  check FILE|-           the same from JSON {"purchase_order": {...}, "quote": {...}}
  compare FILE|-         compare quotes: JSON {"purchase_order": {...}, "quotes": [...]}
  list                   your purchase orders and the newest version of each quote
  delete --po ID | --quote THREAD_ID
                         delete a purchase order or one quote and everything made from it
  export | import FILE   one JSON file with everything you entered
  receipts [--format csv|json]
                         receipts of sandbox orders (no real money)

Data stays in --home (default: COUNTER_HOME or ./.counter-data) on this computer, in one private workspace. --json prints the
whole answer. Haggle never contacts a seller and never pays.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from typing import Any, Sequence

from ..core.kit import InputError, Toolkit

TOKEN_FILE = "cli-session"


class Session:
    """The toolkit on this computer plus the workspace the command line uses, kept between commands."""

    def __init__(self, home: str | os.PathLike | None = None) -> None:
        from .service import PRODUCT
        self.kit = Toolkit(home)
        self.kit.register(PRODUCT)
        self.file = self.kit.home / TOKEN_FILE
        self.token = self.file.read_text(encoding="utf-8").strip() if self.file.is_file() else ""
        try:
            self.kit.session(self.token)
        except (PermissionError, ValueError):
            self._keep(self.kit.anonymous()["token"])

    def _keep(self, token: str) -> None:
        self.token = token
        fd = os.open(self.file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(token)

    def call(self, method: str, path: str, payload: dict | None = None) -> dict:
        purpose = self.kit.routes[(method, path)][1].purpose
        return self.kit.call(self.token, method, path, payload or {}, purpose=purpose)

    def close(self) -> None:
        self.kit.db.close()


def _read(path: str) -> str:
    return sys.stdin.read() if path == "-" else open(path, encoding="utf-8").read()


def seller_id(name: str) -> str:
    """An id made from the seller's name, so a name alone identifies the seller (the page does the same)."""
    return re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")


def from_flags(a: argparse.Namespace) -> dict:
    po = {"title": a.item, "currency": a.currency, "quantity": a.quantity, "budget": a.budget}
    if a.check_by:
        po["acceptance"] = {"method": {"inspection": "inspection_on_delivery", "first_delivery": "delivery_sample", "trial": "trial_call"}[a.check_by]}
    quote = {"text": _read(a.quote), "currency": a.currency, "item": {"title": a.item, "quantity": a.quantity}}
    if a.seller:
        quote["seller"] = {"seller_id": seller_id(a.seller), "display_name": a.seller}
    if a.valid_until:
        quote["valid_until"] = a.valid_until
    return {"purchase_order": po, "quote": quote}


def brief(r: dict) -> dict:
    """The parts of an answer a person needs, with the quote's own words behind each price line."""
    d = r.get("data", {})
    ev = r.get("evidence", [])
    lines = []
    for ln in d.get("lines") or []:
        e = ev[ln["evidence_index"]] if ln.get("evidence_index") is not None and ln["evidence_index"] < len(ev) else {}
        lines.append({"line": ln["label"], "amount": ln["amount"]["display"], "counted": ln["counted_in_total"],
                      "from": "entered by you" if e.get("kind") == "user_input" else "quote text", "words": e.get("quote")})
    return {"result_id": r.get("result_id"), "status": r.get("status"), "summary": d.get("summary"),
            "total": d["total"]["display"] if d.get("total_known") else "not known yet",
            "budget": (d.get("budget") or {}).get("display"), "over_by": (d.get("over_by") or {}).get("display"),
            "counter_offer": (d.get("counter_offer") or {}).get("text"), "lines": lines,
            "ask_the_seller": [p["ask"] for p in d.get("pause_reasons", []) if p.get("ask")],
            "blocked_because": [b["detail"] for b in d.get("block_reasons", [])],
            "before_approving": [p["detail"] for p in d.get("pending_approval", []) if p.get("blocking")],
            "rule_version": r.get("rule_version")}


def _print(obj: Any) -> None:
    print(json.dumps(obj, indent=2, default=str))


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python3 -m counter.haggle", description="Haggle: check a seller's quote against your budget.")
    p.add_argument("--home", default=None, help="data folder (default: COUNTER_HOME or ./.counter-data)")
    p.add_argument("--json", action="store_true", help="print the whole answer")
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check", help="check a quote against your budget")
    c.add_argument("file", nargs="?", help="JSON with purchase_order and quote (instead of the flags)")
    c.add_argument("--item", help="what you need")
    c.add_argument("--budget", help="the most you will pay in total, every fee, shipping and tax included")
    c.add_argument("--quote", help="file with the seller's quote text, or - for stdin")
    c.add_argument("--seller", help="the seller's name")
    c.add_argument("--quantity", type=int, default=1)
    c.add_argument("--currency", default="USD")
    c.add_argument("--valid-until", help="the date the quote holds until (YYYY-MM-DD)")
    c.add_argument("--check-by", choices=("inspection", "first_delivery", "trial"),
                   help="how you will check what you receive: inspect it on delivery, a first small delivery, or a trial")
    s = sub.add_parser("compare", help="compare several quotes for one purchase order")
    s.add_argument("file")
    sub.add_parser("list", help="your purchase orders and quotes")
    d = sub.add_parser("delete", help="delete a purchase order or one quote")
    d.add_argument("--po")
    d.add_argument("--quote")
    sub.add_parser("export", help="print everything you entered as one JSON file")
    i = sub.add_parser("import", help="load a file written by export")
    i.add_argument("file")
    r = sub.add_parser("receipts", help="receipts of sandbox orders")
    r.add_argument("--format", choices=("csv", "json"), default="csv")
    return p


def _check(p: argparse.ArgumentParser, s: Session, a: argparse.Namespace) -> None:
    if a.file:
        payload = json.loads(_read(a.file))
    elif a.item and a.budget and a.quote:
        payload = from_flags(a)
    else:
        p.error("check needs FILE, or --item, --budget and --quote")
    res = s.call("POST", "/quotes/evaluate", payload)
    _print(res if a.json else brief(res))


def _compare(p: argparse.ArgumentParser, s: Session, a: argparse.Namespace) -> None:
    res = s.call("POST", "/haggle/quotes/compare", json.loads(_read(a.file)))
    _print(res if a.json else {"status": res["status"], "summary": res["data"]["summary"],
                               "ranking": [{"seller": (q.get("seller") or {}).get("display_name"), "status": q["status_label"],
                                            "total": q["total"]["display"], "summary": q["summary"]} for q in res["data"]["ranking"]]})


def _list(p: argparse.ArgumentParser, s: Session, a: argparse.Namespace) -> None:
    _print(s.call("GET", "/haggle/purchases")["purchases"])


def _delete(p: argparse.ArgumentParser, s: Session, a: argparse.Namespace) -> None:
    if not (a.po or a.quote):
        p.error("delete needs --po or --quote")
    _print(s.call("POST", "/haggle/purchases/delete", {"po_id": a.po} if a.po else {"thread_id": a.quote}))


def _export(p: argparse.ArgumentParser, s: Session, a: argparse.Namespace) -> None:
    _print(s.call("GET", "/haggle/data/export"))


def _import(p: argparse.ArgumentParser, s: Session, a: argparse.Namespace) -> None:
    _print(s.call("POST", "/haggle/data/import", {"data": json.loads(_read(a.file))}))


def _receipts(p: argparse.ArgumentParser, s: Session, a: argparse.Namespace) -> None:
    out = s.call("POST", "/haggle/receipts/export", {"format": "both"})
    if a.format == "json":
        _print({"label": out["label"], "receipts": out["json"]})
    else:
        sys.stdout.write(out["csv"])


_COMMANDS = {"check": _check, "compare": _compare, "list": _list, "delete": _delete, "export": _export, "import": _import,
             "receipts": _receipts}


def main(argv: Sequence[str] | None = None) -> int:
    p = _parser()
    a = p.parse_args(argv)

    s = Session(a.home)
    try:
        _COMMANDS[a.cmd](p, s, a)
    except (InputError, OSError, ValueError, LookupError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        s.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
