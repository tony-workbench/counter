"""python3 -m counter.returnby <command>

  store add NAME [--policy FILE|-] [--days N ...]   add a store's return rules: its policy text, typed values, or both
  store list | store delete RULE_ID                 the stores you entered
  order FILE|-                                      read an order email, receipt text or .eml file and give the last days
  order --store NAME --ordered DATE --item "Title; delivered DATE; kind"
                                                    the same for an order you type (--item can be repeated)
  orders | orders delete ORDER_KEY                  the orders you entered
  fix RESULT_ID [--store NAME] [--line KEY --delivered DATE --kind KIND]
                                                    change a date, the kind of an item or the store, and see what changed
  refund ORDER_KEY LINE STAGE                       record a return and its refund
  import FILE | export                              one JSON file with your stores and orders

Data stays in --home (default: COUNTER_HOME or ./.counter-data) on this computer, in one private workspace. --json prints the
whole answer. Nothing is submitted to any store.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from ..core.ids import pin_clock
from ..core.kit import InputError, Toolkit

START = {"order": "purchase", "purchase": "purchase", "delivery": "delivery", "shipment": "shipment"}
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


def brief(r: dict) -> dict:
    """The parts of an answer a person needs, with the exact policy words behind each item."""
    d, items = r.get("data", {}), []
    for i in d.get("items", []):
        ids = set(i.get("evidence_ids") or [])
        quotes = [{"quote": e["quote"], "from": "entered by you" if e["kind"] == "user_input" else "policy text"} for e in r.get("evidence", [])
                  if e.get("digest") in ids and str(e.get("source", "")).startswith("store-rules:")]
        items.append({**{k: i.get(k) for k in ("title", "line_key", "status", "final_action", "last_date", "certainty", "certainty_label",
                                               "rule_basis", "ship_by_estimate", "policy_url", "policy_version", "missing")},
                      "check_date": i.get("check_date") if i["status"] == "to_confirm" else None, "rules_used": quotes})
    o = d.get("order", {})
    return {"result_id": r.get("result_id"), "status": r.get("status"), "order_key": d.get("order_key"), "store": d.get("store"),
            "order": {k: o.get(k) for k in ("merchant_name", "order_number", "order_date")}, "answers": d.get("answers"), "items": items,
            "what_changed": d.get("what_changed"), "reminders": d.get("reminders"), "missing": r.get("missing"),
            "rule_version": r.get("rule_version"), "submitted_for_user": d.get("submitted_for_user", False)}


def table(r: dict) -> str:
    """An answer as plain text: one line per item, how sure each date is in words, and the words behind it."""
    b = brief(r)
    store = b["store"] or {}
    lines = [f"{b['order']['merchant_name'] or store.get('seen') or 'Store not known'}" +
             (f", order {b['order']['order_number']}" if b["order"]["order_number"] else "")]
    said = {a.get("line_key"): a["answer"] for a in b["answers"] or []}
    for n, i in enumerate(b["items"]):
        lines.append(f"  {i['title']} ({i['line_key']}): {said.get(i['line_key']) or (b['answers'] or [{}])[n].get('answer', '')}")
        lines.append(f"      {i['certainty_label']}")
        for q in {x["quote"]: x for x in i["rules_used"]}.values():
            lines.append(f"      \"{q['quote']}\" ({q['from']})")
    if store.get("state") == "ask":
        lines.append(f"  {store['question']} Use: fix {b['result_id']} --store NAME")
    for m in {(m["reason"], m.get("ask") or "") for m in b["missing"] or [] if m.get("blocking", True)}:
        lines.append(f"  to add: {m[0]}" + (f". {m[1]}" if m[1] else ""))
    for c in (b["what_changed"] or {}).get("items", []):
        for k, v in (c.get("fields") or {}).items():
            lines.append(f"  changed: {c['title']}: {k} {v['before']} -> {v['after']}")
    if b["result_id"]:
        lines.append(f"  result {b['result_id']}, order key {b['order_key']}")
    return "\n".join(lines)


def _read(path: str) -> str:
    return sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8", errors="replace")


def _item(text: str) -> dict:
    """"Title; delivered 2026-12-03; electronics" -> an item."""
    parts = [x.strip() for x in text.split(";") if x.strip()]
    if not parts:
        raise InputError("an item needs a title")
    it = {"title": parts[0]}
    for x in parts[1:]:
        low = x.lower()
        if low.startswith("delivered"):
            it["delivered_on"] = low.replace("delivered", "", 1).strip(" :")
        elif low in ("final sale", "opened", "custom"):
            it[low.replace(" ", "_")] = True
        else:
            it["category"] = low
    return it


def _store_entry(a: argparse.Namespace) -> dict:
    e = {"store": a.name, "website": a.website, "effective_from": a.since, "days": a.days, "final_sale": a.final_sale,
         "start_event": START.get(a.counted_from), "day_type": a.day_type, "final_action": a.by_then,
         "not_returnable": a.not_returnable, "categories": []}
    if a.policy:
        e["policy_text"] = _read(a.policy)
    for x in a.exception:
        kind, _, days = x.rpartition("=")
        if not kind or not days.strip().isdigit():
            raise InputError('write an exception as KIND=DAYS, for example --exception "electronics=15"')
        e["categories"].append({"category": kind.strip(), "days": int(days)})
    if a.holiday:
        parts = a.holiday.replace(",", " ").split()
        if len(parts) != 3:
            raise InputError('write the holiday rule as "FIRST LAST DEADLINE", each MM-DD')
        e["holiday"] = dict(zip(("purchase_from", "purchase_to", "fixed_deadline"), parts))
    return {k: v for k, v in e.items() if v not in (None, "", [], False)}


def _parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--home", default=argparse.SUPPRESS, help="data folder (default: COUNTER_HOME or ./.counter-data)")
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="print the answer as JSON")
    common.add_argument("--today", default=argparse.SUPPRESS, help="answer as of this date (YYYY-MM-DD)")
    p = argparse.ArgumentParser(prog="python3 -m counter.returnby", parents=[common],
                                description="Return By: enter an order and the store's return rules, get the last day for each item.")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("store", help="your stores' return rules").add_subparsers(dest="what", required=True)
    s.add_parser("list", parents=[common])
    s.add_parser("delete", parents=[common]).add_argument("rule_id")
    x = s.add_parser("add", parents=[common])
    x.add_argument("name")
    x.add_argument("--policy", help="file with the store's return policy text, or - for stdin")
    x.add_argument("--days", type=int, help="return window in days")
    x.add_argument("--from", dest="counted_from", choices=sorted(START), help="what the days are counted from")
    x.add_argument("--day-type", choices=("calendar", "business"))
    x.add_argument("--by-then", choices=("request", "ship", "deliver"), help="what must be done by the last day")
    x.add_argument("--exception", action="append", default=[], metavar="KIND=DAYS")
    x.add_argument("--final-sale", action="store_true", help="final sale items cannot be returned")
    x.add_argument("--not-returnable", action="append", default=[], metavar="KIND")
    x.add_argument("--holiday", metavar="'MM-DD MM-DD MM-DD'", help="ordered from, ordered to, last day")
    x.add_argument("--since", help="date the rules took effect (YYYY-MM-DD)")
    x.add_argument("--website")
    o = sub.add_parser("order", parents=[common], help="work out the last day to return each item")
    o.add_argument("file", nargs="?", help="order email or receipt text, a .eml file, or - for stdin")
    o.add_argument("--store")
    o.add_argument("--ordered", help="order date (YYYY-MM-DD)")
    o.add_argument("--item", action="append", default=[], metavar="'TITLE; delivered DATE; KIND'")
    o.add_argument("--membership", help="a membership you hold at the store")
    o.add_argument("--note", action="append", default=[], help="a seller's own return note")
    q = sub.add_parser("orders", parents=[common], help="your orders")
    q.add_argument("what", nargs="?", choices=("list", "delete"), default="list")
    q.add_argument("order_key", nargs="?")
    f = sub.add_parser("fix", parents=[common], help="change a date, an item's kind or the store of a result")
    f.add_argument("result_id")
    f.add_argument("--store", help="which of your stores the order is from")
    f.add_argument("--line", help="item key from the answer; without it the date applies to every item")
    f.add_argument("--delivered")
    f.add_argument("--kind")
    t = sub.add_parser("refund", parents=[common], help="record a return and its refund for one item")
    t.add_argument("order_key")
    t.add_argument("line")
    t.add_argument("stage", choices=("requested", "shipped_back", "received", "refunded_partial", "refunded_full"))
    t.add_argument("--amount")
    t.add_argument("--tracking")
    t.add_argument("--confirmed", action="store_true", help="you saw the money arrive")
    sub.add_parser("import", parents=[common]).add_argument("file")
    sub.add_parser("export", parents=[common])
    return p


def _run_store(a: argparse.Namespace, s: Session) -> tuple[dict, str]:
    if a.what == "add":
        out = s.call("POST", "/returns/stores", _store_entry(a))
        return out, _store_text(out["saved"]) + f"\n  {len(out['orders_checked'])} saved order(s) checked again"
    if a.what == "delete":
        out = s.call("POST", "/returns/stores/delete", {"rule_id": a.rule_id})
        return out, f"Deleted, with {out['results_deleted']} result(s) made from it."
    out = s.call("GET", "/returns/stores")
    return out, "\n".join(map(_store_text, out["stores"])) or "No stores yet. Add one with: store add NAME --policy FILE"


def _run_orders(a: argparse.Namespace, s: Session) -> tuple[dict, str]:
    if a.what == "delete":
        out = s.call("POST", "/returns/orders/delete", {"order_key": a.order_key or ""})
        return out, "Deleted, with everything made from it."
    out = s.call("GET", "/returns/orders")
    return out, "\n".join(
        f"{o['merchant'] or o['store_seen'] or 'Store not known'}, {o['items']} item(s), " +
        (f"next: {o['next']['last_date']}" if (o["next"] or {}).get("last_date") else "no date yet") + f"\n  order key {o['order_key']}" for o in out["orders"]) or "No orders yet. Add one with: order FILE"


def _run_export(a: argparse.Namespace, s: Session) -> tuple[dict, str]:
    out = s.call("GET", "/returns/data/export")
    return out, json.dumps(out, indent=1)


def _run_import(a: argparse.Namespace, s: Session) -> tuple[dict, str]:
    try:
        data = json.loads(_read(a.file))
    except ValueError as exc:
        raise InputError(f"the file is not JSON: {exc}") from None
    out = s.call("POST", "/returns/data/import", {"data": data})
    return out, f"{len(out['stores_added'])} store(s) and {len(out['orders_added'])} order(s) added" + \
        "".join(f"\n  {x['what']}: {x['problem']}" for x in out["problems"])


def _run_refund(a: argparse.Namespace, s: Session) -> tuple[dict, str]:
    out = s.call("POST", "/returns/refund", {k: v for k, v in (
        ("order_key", a.order_key), ("line_key", a.line), ("stage", a.stage), ("refund_amount", a.amount),
        ("tracking_number", a.tracking), ("user_confirmed", a.confirmed)) if v is not None})
    return out, f"Recorded: {a.stage}. {out['data'].get('note') or ''}".strip()


def _run_fix(a: argparse.Namespace, s: Session) -> tuple[dict, str]:
    ov = {}
    if a.store:
        mine = {x["store"].lower(): x["merchant_id"] for x in s.call("GET", "/returns/stores")["stores"]}
        if a.store.lower() not in mine:
            raise InputError(f"no rules entered for {a.store}. Your stores: {', '.join(sorted(mine)) or 'none yet'}")
        ov["overrides.merchant_id"] = mine[a.store.lower()]
    if a.kind and not a.line:
        raise InputError("--kind needs --line")
    where = f"overrides.items.{a.line}." if a.line else "overrides."
    if a.delivered:
        ov[where + "delivered_on"] = a.delivered
    if a.kind:
        ov[where + "category"] = a.kind
    if not ov:
        raise InputError("say what to change: --store, --delivered or --kind")
    out = s.kit.correct(s.token, a.result_id, ov)["result"]
    return out, table(out)


def _run_order(a: argparse.Namespace, s: Session) -> tuple[dict, str]:
    if a.file:
        payload = {"source": {"kind": "eml" if a.file.lower().endswith(".eml") else "paste", "text": _read(a.file)}}
        if a.store or a.ordered or a.item:
            raise InputError("give a file or type the order, not both")
    elif a.item:
        payload = {"order": {"store": a.store, "order_date": a.ordered, "items": [_item(x) for x in a.item]}}
    else:
        raise InputError("give a file, - for stdin, or --store with --item")
    if a.membership:
        payload["membership"] = a.membership
    if a.note:
        payload["terms"] = a.note
    out = s.call("POST", "/returns/resolve", payload)
    return out, table(out)


COMMANDS = {"store": _run_store, "orders": _run_orders, "export": _run_export, "import": _run_import, "refund": _run_refund,
            "fix": _run_fix}


def _run(a: argparse.Namespace, s: Session) -> tuple[dict, str]:
    """(answer, the same as plain text)"""
    return COMMANDS.get(a.cmd, _run_order)(a, s)


def _store_text(x: dict) -> str:
    return "\n".join([f"{x['store']}" + (f", since {x['effective_from']}" if x["effective_from"] else "") + f" ({x['rule_id']})"] +
                     [f"  {r['label']}: {r['text']}" if isinstance(r, dict) else f"  {r}" for r in x["rules"]] +
                     [f"  note: {n}" for n in x["notes"]])


def main(argv: list[str] | None = None) -> int:
    a = _parser().parse_args(argv)
    if getattr(a, "today", None):
        pin_clock(f"{a.today}T20:00:00Z")
    s = None
    try:
        s = Session(getattr(a, "home", None))
        out, text = _run(a, s)
        if getattr(a, "json", False):
            out = brief(out) if "data" in out and "items" in out["data"] else out
            text = json.dumps(out, indent=1, default=str)
        print(text)
        return 0
    except (ValueError, PermissionError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    finally:
        pin_clock(None)
        if s is not None:
            s.close()
