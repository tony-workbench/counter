"""python3 -m counter.fineprint <command>

  review FILE|- [--title TEXT] [--pages 1-10] [--renewal-date DATE]
                         read your contract (a text file, or - for stdin; form feeds separate pages)
  compare FILE_A FILE_B  compare two versions of a contract clause by clause
  questions RESULT_ID [--format markdown|json]
                         the questions to ask before signing
  remind RESULT_ID --date DATE [--card CARD_ID] [--confirm]
                         a notice reminder from your renewal or anniversary date, and an .ics file
  list                   your documents and their latest review
  delete DOCUMENT_REF    delete a document and everything made from it
  export | import FILE   one JSON file with everything you entered

Data stays in --home (default: COUNTER_HOME or ./.counter-data) on this computer, in one private workspace. --json prints the
whole answer. Fine Print only flags clauses to check; it never signs or cancels anything for you.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Callable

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
    return sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")


def _doc(path: str, title: str | None = None) -> dict:
    return {"text": _read(path), "title": title or ("Pasted contract" if path == "-" else Path(path).name)}


def brief(r: dict) -> dict:
    """The parts of a review a person needs: each clause with its page and the contract's own words."""
    d = r.get("data", {})
    cards = [{"card_id": c["card_id"], "clause": c["type_label"], "status": c["status"].replace("_", " "),
              "where": f"page {c['page']}" + (f"-{c['page_end']}" if c["page_end"] != c["page"] else "")
              + (f", section {c['section']}" if c.get("section") else ""),
              "words": c["quote"], "says": c["summary"], "to_confirm": c["ask_next"]} for c in d.get("cards", [])]
    return {"result_id": r.get("result_id"), "status": r.get("status"), "document_ref": d.get("document_ref"),
            "summary": d.get("summary"), "pages_not_read": d.get("unread_pages", []),
            "sections_not_read": [m["section"] for m in d.get("missing_sections", [])],
            "missing": [m["note"] for m in d.get("missing_sections", []) + d.get("missing_attachments", [])],
            "both_passages_shown": [c["detail"] for c in d.get("conflicts", [])], "clauses": cards,
            "disclaimer": d.get("disclaimer"), "rule_version": r.get("rule_version")}


def _print(obj: object) -> None:
    print(json.dumps(obj, indent=2, default=str))


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python3 -m counter.fineprint",
                                description="Fine Print: flags contract clauses to check, each with its page and exact words.")
    p.add_argument("--home", default=None, help="data folder (default: COUNTER_HOME or ./.counter-data)")
    p.add_argument("--json", action="store_true", help="print the whole answer")
    sub = p.add_subparsers(dest="cmd", required=True)
    rv = sub.add_parser("review", help="read your contract")
    rv.add_argument("file", help="a text file with the contract, or - for stdin")
    rv.add_argument("--title", help="a name for this document")
    rv.add_argument("--pages", help="page range, e.g. 1-10")
    rv.add_argument("--renewal-date", help="YYYY-MM-DD, if you know it")
    cp = sub.add_parser("compare", help="compare two versions clause by clause")
    cp.add_argument("a")
    cp.add_argument("b")
    q = sub.add_parser("questions", help="the questions to ask before signing")
    q.add_argument("result_id")
    q.add_argument("--format", default="markdown", choices=("markdown", "json"))
    rm = sub.add_parser("remind", help="a notice reminder from your date")
    rm.add_argument("result_id")
    rm.add_argument("--date", required=True, help="the renewal or anniversary date (YYYY-MM-DD)")
    rm.add_argument("--card", help="the clause card (default: the first notice clause)")
    rm.add_argument("--confirm", action="store_true", help="you checked the date; schedule the reminder")
    sub.add_parser("list", help="your documents")
    d = sub.add_parser("delete", help="delete a document and everything made from it")
    d.add_argument("document_ref")
    sub.add_parser("export", help="print everything you entered as one JSON file")
    i = sub.add_parser("import", help="load a file written by export")
    i.add_argument("file")
    return p


def _review(s: Session, a: argparse.Namespace) -> None:
    payload = _doc(a.file, a.title)
    if a.pages:
        payload["page_range"] = a.pages
    if a.renewal_date:
        payload["renewal_date"] = a.renewal_date
    r = s.call("POST", "/clauses/review", payload)
    _print(r if a.json else brief(r))


def _compare(s: Session, a: argparse.Namespace) -> None:
    r = s.call("POST", "/fineprint/compare", {"a": _doc(a.a), "b": _doc(a.b)})
    _print(r if a.json else {"result_id": r["result_id"], "headline": r["data"]["headline"],
                             "clauses": [f"{row['change']}: {row['detail']}" for row in r["data"]["clauses"]],
                             "next_step": r["data"]["next_step"]})


def _questions(s: Session, a: argparse.Namespace) -> None:
    e = s.call("POST", "/fineprint/questions/export", {"result_id": a.result_id, "format": a.format})
    print(e["markdown"] if a.format == "markdown" else json.dumps(e["json"], indent=2))


def _remind(s: Session, a: argparse.Namespace) -> None:
    r = s.call("POST", "/fineprint/reminders", {"result_id": a.result_id, "anchor_date": a.date, "confirm": a.confirm,
                                                **({"card_id": a.card} if a.card else {})})
    dd = r["data"]
    _print(r if a.json else {"status": r["status"], "clause": dd["card_summary"], "plan": dd.get("plan"),
                             "reminder": dd.get("reminder"), "ics_filename": dd.get("ics_filename")})


def _list(s: Session, a: argparse.Namespace) -> None:
    _print(s.call("GET", "/fineprint/documents")["documents"])


def _delete(s: Session, a: argparse.Namespace) -> None:
    _print(s.call("POST", "/fineprint/purge", {"document_ref": a.document_ref, "confirm": "purge"}))


def _export(s: Session, a: argparse.Namespace) -> None:
    _print(s.call("GET", "/fineprint/data/export"))


def _import(s: Session, a: argparse.Namespace) -> None:
    _print(s.call("POST", "/fineprint/data/import", {"data": json.loads(_read(a.file))}))


COMMANDS: dict[str, Callable[[Session, argparse.Namespace], None]] = {
    "review": _review, "compare": _compare, "questions": _questions, "remind": _remind, "list": _list, "delete": _delete,
    "export": _export, "import": _import,
}


def main(argv: list[str] | None = None) -> int:
    a = _parser().parse_args(argv)
    s = Session(a.home)
    try:
        run = COMMANDS.get(a.cmd)
        if run:
            run(s, a)
    except (InputError, OSError, ValueError, LookupError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        s.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
