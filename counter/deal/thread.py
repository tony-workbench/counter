"""The counter between a buyer and a shop: one thread of typed messages for one purchase.

A buyer's workspace and a shop's workspace never read each other. The only thing that crosses between them is a
message on a deal both joined, and a message is a small record of a fixed kind:

- Each kind lists who may send it and which fields it may carry (`KINDS`). A field that is not on the list is refused,
  so nothing else of a workspace can leave with a message.
- The order of a purchase is checked in code (`_check_order`): a counter-offer or an acceptance must name the newest
  version of the quote, an acceptance is refused after the quote's valid-until date, and the shop's order and invoice
  must carry exactly the total and the currency the buyer accepted. Money on a deal is in one of the currencies a whole
  purchase can use (`CURRENCIES`); a quote, an offer or an invoice in any other is refused when it is sent. A time is offered, picked and booked only after
  the order, and a deal has one booked time. Text inside a message never changes these rules.
- Every message keeps a digest chained to the one before it, so a thread copied elsewhere shows any later change.

A shop opens a counter and gets a code to hand out. A buyer who has the code starts a deal there. Either side can
leave: its own messages are then erased from the thread and the deal is closed.
"""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import sqlite3
from datetime import date
from typing import Any, Callable, Optional

from counter.core.db import Database
from counter.core.ids import canonical, new_id, now, now_iso
from counter.core.money import PURCHASE_CURRENCIES, not_for_a_purchase

SIDES = ("buyer", "shop")
MAX_MESSAGES = 400
MAX_BYTES = 24 * 1024
CURRENCIES = PURCHASE_CURRENCIES       # a message with money in any other currency is refused: the buyer's check could not read it

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS deal_counters (
        counter_id TEXT PRIMARY KEY, shop_ws TEXT NOT NULL, code_digest TEXT NOT NULL UNIQUE, title TEXT NOT NULL,
        state TEXT NOT NULL, created_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS deals (
        deal_id TEXT PRIMARY KEY, counter_id TEXT NOT NULL, shop_ws TEXT, buyer_ws TEXT, subject TEXT NOT NULL,
        state TEXT NOT NULL, created_at TEXT NOT NULL, closed_at TEXT, closed_by TEXT)""",
    """CREATE TABLE IF NOT EXISTS deal_messages (
        msg_id TEXT PRIMARY KEY, deal_id TEXT NOT NULL, seq INTEGER NOT NULL, from_side TEXT NOT NULL, kind TEXT NOT NULL,
        fields_json TEXT NOT NULL, reply_to INTEGER, digest TEXT NOT NULL, request_key TEXT, created_at TEXT NOT NULL,
        erased INTEGER NOT NULL DEFAULT 0, UNIQUE (deal_id, seq))""",
    "CREATE UNIQUE INDEX IF NOT EXISTS deal_messages_key ON deal_messages (deal_id, from_side, request_key) WHERE request_key IS NOT NULL",
    # which of its own saved results one side checked a message with; never shown to the other side
    """CREATE TABLE IF NOT EXISTS deal_checks (
        workspace_id TEXT NOT NULL, deal_id TEXT NOT NULL, seq INTEGER NOT NULL, tool TEXT NOT NULL, result_id TEXT NOT NULL,
        created_at TEXT NOT NULL, PRIMARY KEY (workspace_id, deal_id, seq, tool))""",
]
# every column of a table, in the order the table was created with
DEAL_COUNTER_COLUMNS = "counter_id, shop_ws, code_digest, title, state, created_at"
DEAL_COLUMNS = "deal_id, counter_id, shop_ws, buyer_ws, subject, state, created_at, closed_at, closed_by"
MESSAGE_COLUMNS = "msg_id, deal_id, seq, from_side, kind, fields_json, reply_to, digest, request_key, created_at, erased"


class DealError(ValueError):
    """A message or a step the rules of the counter refuse. HTTP 400."""


# ---------------------------------------------------------------- field types
def _text(limit: int) -> Callable[[Any], str]:
    def check(v: Any) -> str:
        if not isinstance(v, str) or not v.strip():
            raise DealError("must be text")
        if len(v) > limit:
            raise DealError(f"longer than {limit} characters")
        return v
    return check


def _ref(v: Any) -> str:
    if not isinstance(v, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/#-]{0,79}", v):
        raise DealError("must be a short reference (letters, digits and . _ : / # -)")
    return v


def _int(lo: int, hi: int) -> Callable[[Any], int]:
    def check(v: Any) -> int:
        if type(v) is not int or not lo <= v <= hi:
            raise DealError(f"must be a whole number from {lo} to {hi}")
        return v
    return check


def _date(v: Any) -> str:
    try:
        return date.fromisoformat(v).isoformat()
    except (TypeError, ValueError):
        raise DealError("must be a date written YYYY-MM-DD") from None


def _currency(v: Any) -> str:
    why = not_for_a_purchase(v)
    if why:
        raise DealError(why)
    return v


def _list(spec: dict[str, Callable[[Any], Any]], most: int, required: tuple[str, ...] = ()) -> Callable[[Any], list[dict[str, Any]]]:
    def check(v: Any) -> list[dict[str, Any]]:
        if not isinstance(v, list) or not 1 <= len(v) <= most:
            raise DealError(f"must be a list of 1 to {most} entries")
        return [_clean(item, spec, required) for item in v]
    return check


def _obj(spec: dict[str, Callable[[Any], Any]], required: tuple[str, ...] = ()) -> Callable[[Any], dict[str, Any]]:
    return lambda v: _clean(v, spec, required)


MONEY = _int(0, 10 ** 12)
# what the shop says the item is; the buyer's tools treat every part of it as the seller's claim
ITEM = {"title": _text(200), "sku": _ref, "product_version": _text(80), "condition": _text(40), "quantity": _int(1, 100000), "color": _text(40)}

# kind -> who may send it, the fields it may carry, and which of them it must carry
KINDS = {
    "ask": {"from": "buyer", "fields": {"text": _text(2000)}, "required": ("text",)},
    "quote_request": {"from": "buyer", "required": (), "any_of": ("text", "lines"), "fields": {
        "text": _text(2000), "lines": _list({"item": _text(200), "quantity": _int(1, 100000)}, 40, ("item", "quantity")),
        "needed_by": _date}},
    "answer": {"from": "shop", "required": ("text",), "fields": {
        "text": _text(4000),
        "sentences": _list({"text": _text(600), "rule_id": _ref, "rule_version": _ref}, 20, ("text", "rule_id")),
        "sent_to_owner": _list({"text": _text(400)}, 20, ("text",)), "answered_by": _text(40)}},
    "policy": {"from": "shop", "required": ("text", "effective_date"), "fields": {
        "text": _text(12000), "effective_date": _date, "channel": _text(40), "url": _text(300), "store_name": _text(120)}},
    "quote": {"from": "shop", "required": ("quote_ref", "version", "text", "currency", "total_minor", "valid_until"), "fields": {
        "quote_ref": _ref, "version": _int(1, 99), "text": _text(6000), "currency": _currency, "total_minor": MONEY,
        "valid_until": _date, "seller_name": _text(120), "seller_id": _ref, "item": _obj(ITEM), "terms_text": _text(12000)}},
    "counter_offer": {"from": "buyer", "required": ("quote_ref", "version", "offer_total_minor", "currency"), "fields": {
        "quote_ref": _ref, "version": _int(1, 99), "offer_total_minor": MONEY, "currency": _currency, "note": _text(600)}},
    "accept": {"from": "buyer", "required": ("quote_ref", "version", "total_minor", "currency"), "fields": {
        "quote_ref": _ref, "version": _int(1, 99), "total_minor": MONEY, "currency": _currency, "approved_by": _text(80)}},
    "order": {"from": "shop", "required": ("order_ref", "quote_ref", "version", "total_minor", "currency", "order_date", "text"), "fields": {
        "order_ref": _ref, "quote_ref": _ref, "version": _int(1, 99), "total_minor": MONEY, "currency": _currency,
        "order_date": _date, "text": _text(6000), "channel": _text(40)}},
    "slot_offer": {"from": "shop", "required": ("slots",), "fields": {
        "slots": _list({"slot_ref": _ref, "local_start": _text(40), "utc_start": _text(40), "minutes": _int(5, 1440),
                        "label": _text(120)}, 30, ("slot_ref", "local_start", "minutes")),
        "for_what": _text(120)}},
    "slot_pick": {"from": "buyer", "required": ("slot_ref",), "fields": {"slot_ref": _ref, "note": _text(300)}},
    "slot_confirm": {"from": "shop", "required": ("slot_ref", "booking_ref"), "fields": {
        "slot_ref": _ref, "booking_ref": _ref, "local_start": _text(40)}},
    "invoice": {"from": "shop", "required": ("invoice_ref", "order_ref", "total_minor", "currency", "text"), "fields": {
        "invoice_ref": _ref, "order_ref": _ref, "total_minor": MONEY, "currency": _currency, "text": _text(6000)}},
    "return_request": {"from": "buyer", "required": ("order_ref", "item", "reason"), "fields": {
        "order_ref": _ref, "item": _text(200), "reason": _text(600)}},
    "return_answer": {"from": "shop", "required": ("order_ref", "text"), "fields": {
        "order_ref": _ref, "text": _text(4000), "return_ref": _ref,
        "sentences": _list({"text": _text(600), "rule_id": _ref, "rule_version": _ref}, 20, ("text", "rule_id"))}},
    "notice": {"from": "shop", "required": ("notice_ref", "text"), "fields": {
        "notice_ref": _ref, "text": _text(12000), "published": _date, "url": _text(300)}},
    "close": {"from": "either", "required": (), "fields": {"reason": _text(300)}},
}


def _clean(value: Any, spec: dict[str, Callable[[Any], Any]], required: tuple[str, ...] = ()) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise DealError("must be an object")
    extra = sorted(set(value) - set(spec))
    if extra:
        raise DealError("fields this kind of message may not carry: " + ", ".join(extra))
    out = {}
    for name, check in spec.items():
        if value.get(name) in (None, ""):
            if name in required:
                raise DealError(f"missing field: {name}")
            continue
        try:
            out[name] = check(value[name])
        except DealError as e:
            raise DealError(f"{name}: {e}") from None
    return out


def clean(kind: str, fields: Any) -> dict[str, Any]:
    """The fields of one message, checked against the list for its kind. Raises DealError."""
    if not isinstance(kind, str) or kind not in KINDS:
        raise DealError(f"unknown kind of message {str(kind)[:40]!r}; the kinds are {', '.join(KINDS)}")
    out = _clean(fields, KINDS[kind]["fields"], KINDS[kind]["required"])
    any_of = KINDS[kind].get("any_of")
    if any_of and not any(k in out for k in any_of):
        raise DealError("give at least one of: " + ", ".join(any_of))
    if len(canonical(out).encode()) > MAX_BYTES:
        raise DealError(f"this message is over {MAX_BYTES // 1024} KB; shorten its text")
    return out


def setup(db: Database) -> None:
    with db.tx() as c:
        for stmt in SCHEMA:
            c.execute(stmt)


# ---------------------------------------------------------------- counters and deals
def _digest(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode()).hexdigest()


def open_counter(db: Database, shop_ws: str, title: str) -> dict[str, Any]:
    """A shop opens a counter. The code is shown once, here; only its digest is kept."""
    if not isinstance(title, str) or not title.strip() or len(title) > 120:
        raise DealError("title: a name of up to 120 characters for this counter")
    code = "ct-" + secrets.token_urlsafe(18)
    cid = new_id("ctr")
    with db.tx() as c:
        c.execute("INSERT INTO deal_counters VALUES (?,?,?,?,'open',?)", (cid, shop_ws, _digest(code), title.strip(), now_iso()))
    return {"counter_id": cid, "title": title.strip(), "code": code, "state": "open",
            "note": "Give this code to a buyer. It is shown once; whoever has it can start a deal at this counter."}


def counters(db: Database, shop_ws: str) -> list[dict[str, Any]]:
    rows = db.query("SELECT counter_id, title, state, created_at FROM deal_counters WHERE shop_ws=? ORDER BY created_at, counter_id", (shop_ws,))
    return [dict(r) for r in rows]


def close_counter(db: Database, shop_ws: str, counter_id: str) -> dict[str, Any]:
    with db.tx() as c:
        n = c.execute("UPDATE deal_counters SET state='closed' WHERE counter_id=? AND shop_ws=?", (counter_id or "", shop_ws)).rowcount
    if not n:
        raise PermissionError("no such counter in this workspace")
    return {"counter_id": counter_id, "state": "closed", "note": "No new deal can start here. Deals already started go on."}


def start(db: Database, buyer_ws: str, code: str, subject: str) -> dict[str, Any]:
    """A buyer starts a deal at the counter this code opens."""
    if not isinstance(subject, str) or not subject.strip() or len(subject) > 200:
        raise DealError("subject: what you want to buy, in up to 200 characters")
    row = db.one(f"SELECT {DEAL_COUNTER_COLUMNS} FROM deal_counters WHERE code_digest=?", (_digest(code if isinstance(code, str) else ""),))
    if row is None or row["state"] != "open":
        raise PermissionError("this code opens no counter; ask the shop for its current code")
    if row["shop_ws"] == buyer_ws:
        raise DealError("this is your own counter; a deal needs a buyer in another workspace")
    did = new_id("deal")
    with db.tx() as c:
        c.execute("INSERT INTO deals VALUES (?,?,?,?,?,'open',?,NULL,NULL)", (did, row["counter_id"], row["shop_ws"], buyer_ws, subject.strip(), now_iso()))
    return {"deal_id": did, "side": "buyer", "subject": subject.strip(), "counter_title": row["title"], "state": "open"}


def _member(db: Database, ws: str, deal_id: str) -> tuple[sqlite3.Row, str]:
    """The deal row and this workspace's side of it. A workspace that is not on the deal learns nothing about it."""
    row = db.one(f"SELECT {DEAL_COLUMNS} FROM deals WHERE deal_id=?", (deal_id if isinstance(deal_id, str) else "",))
    if row is not None and row["buyer_ws"] == ws:
        return row, "buyer"
    if row is not None and row["shop_ws"] == ws:
        return row, "shop"
    raise PermissionError("no such deal in this workspace")


def _row_to_message(r: sqlite3.Row) -> dict[str, Any]:
    return {"seq": r["seq"], "from": r["from_side"], "kind": r["kind"], "fields": json.loads(r["fields_json"]),
            "reply_to": r["reply_to"], "digest": r["digest"], "at": r["created_at"], "erased": bool(r["erased"])}


def _messages(db: Database, deal_id: str) -> list[dict[str, Any]]:
    return [_row_to_message(r) for r in db.query(f"SELECT {MESSAGE_COLUMNS} FROM deal_messages WHERE deal_id=? ORDER BY seq", (deal_id,))]


# kinds whose newest message is kept whole, and the name it is kept under
_KEPT_WHOLE = {"accept": "accepted", "order": "order", "invoice": "invoice"}


def _note_message(seen: dict[str, Any], m: dict[str, Any]) -> None:
    """Take one message that is not erased into what was seen of the purchase so far."""
    f, k = m["fields"], m["kind"]
    if k == "quote":
        seen["quotes"][f["quote_ref"]] = m
        return
    if k in _KEPT_WHOLE:
        seen[_KEPT_WHOLE[k]] = m
        return
    if k == "slot_offer":
        seen["offered"] = {s["slot_ref"] for s in f["slots"]}
        seen["picked"] = None
        return
    if k == "slot_pick":
        seen["picked"] = f["slot_ref"]
        return
    if k == "slot_confirm":
        seen["booked"] = f


def stage(messages: list[dict[str, Any]]) -> dict[str, Any]:
    """Where the purchase stands, read from the thread alone."""
    seen: dict[str, Any] = {"quotes": {}, "accepted": None, "order": None, "invoice": None, "offered": set(), "picked": None, "booked": None}
    for m in messages:
        if not m["erased"]:
            _note_message(seen, m)
    quotes, accepted, order, invoice = seen["quotes"], seen["accepted"], seen["order"], seen["invoice"]
    offered, picked, booked = seen["offered"], seen["picked"], seen["booked"]
    latest = max(quotes.values(), key=lambda m: m["seq"]) if quotes else None
    name = ("invoiced" if invoice else "ordered" if order else "accepted" if accepted else "quoted" if latest else "talking")
    return {"name": name, "latest_quote": latest and {**{k: latest["fields"][k] for k in ("quote_ref", "version", "total_minor", "currency", "valid_until")},
                                                      "seq": latest["seq"]},
            "quotes": {ref: m["fields"]["version"] for ref, m in quotes.items()},
            "accepted": accepted and {**accepted["fields"], "seq": accepted["seq"]},
            "order": order and {"order_ref": order["fields"]["order_ref"], "total_minor": order["fields"]["total_minor"],
                                "currency": order["fields"]["currency"], "seq": order["seq"]},
            "invoice": invoice and {"invoice_ref": invoice["fields"]["invoice_ref"], "seq": invoice["seq"]},
            "slots_offered": sorted(offered), "slot_picked": picked, "booking": booked}


def _check_quote(kind: str, f: dict[str, Any], st: dict[str, Any], messages: list[dict[str, Any]]) -> None:
    """A quote is the next version of its reference, and none comes after an acceptance."""
    if st["accepted"]:
        raise DealError("a quote was already accepted on this deal; start a new deal for a new quote")
    have = st["quotes"].get(f["quote_ref"], 0)
    if f["version"] != have + 1:
        raise DealError(f"quote {f['quote_ref']} is at version {have}; the next version is {have + 1}")


def _check_reply_to_quote(kind: str, f: dict[str, Any], st: dict[str, Any], messages: list[dict[str, Any]]) -> None:
    """A counter-offer or an acceptance names the newest quote, in its currency; an acceptance also its total, in time."""
    q, acc = st["latest_quote"], st["accepted"]
    if not q:
        raise DealError("there is no quote on this deal yet; ask the shop for one first")
    if acc:
        raise DealError("a quote was already accepted on this deal; start a new deal for another offer")
    if (f["quote_ref"], f["version"]) != (q["quote_ref"], q["version"]):
        raise DealError(f"the newest quote is {q['quote_ref']} version {q['version']}; an older one cannot be answered")
    if f["currency"] != q["currency"]:
        raise DealError(f"this quote is in {q['currency']}; " + ("accept it" if kind == "accept" else "send your offer") + f" in {q['currency']}")
    if kind != "accept":
        return
    if f["total_minor"] != q["total_minor"]:
        raise DealError("the total you accept must be the total of the newest quote")
    if now().date().isoformat() > q["valid_until"]:
        raise DealError(f"this quote was valid until {q['valid_until']}; ask the shop for a new one")


def _check_order_message(kind: str, f: dict[str, Any], st: dict[str, Any], messages: list[dict[str, Any]]) -> None:
    """The one order of a deal carries exactly what the buyer accepted."""
    acc = st["accepted"]
    if not acc:
        raise DealError("an order needs a quote the buyer accepted")
    if st["order"]:
        raise DealError("this deal already has an order")
    if (f["quote_ref"], f["version"], f["total_minor"], f["currency"]) != (acc["quote_ref"], acc["version"], acc["total_minor"], acc["currency"]):
        raise DealError("the order must carry the quote, the version and the total the buyer accepted")


def _check_invoice(kind: str, f: dict[str, Any], st: dict[str, Any], messages: list[dict[str, Any]]) -> None:
    """The one invoice of a deal carries the order's reference, total and currency."""
    if not st["order"]:
        raise DealError("an invoice needs an order")
    if st["invoice"]:
        raise DealError("this deal already has an invoice")
    if f["order_ref"] != st["order"]["order_ref"] or f["total_minor"] != st["order"]["total_minor"]:
        raise DealError("the invoice must carry the order's reference and total")
    if f["currency"] != st["order"]["currency"]:
        raise DealError(f"the order is in {st['order']['currency']}; the invoice must be in {st['order']['currency']} too")


def _check_slot(kind: str, f: dict[str, Any], st: dict[str, Any], messages: list[dict[str, Any]]) -> None:
    """A time is offered, picked and booked after the order, once."""
    if not st["order"]:
        raise DealError("a time is offered, picked and booked after the order; this deal has no order yet")
    if st["booking"]:
        raise DealError("this deal already has a booked time; ask the other side to change it, or start a new deal")
    if kind == "slot_pick" and f["slot_ref"] not in st["slots_offered"]:
        raise DealError("this slot is not among the slots the shop last offered")
    if kind == "slot_confirm" and f["slot_ref"] != st["slot_picked"]:
        raise DealError("the shop can only confirm the slot the buyer picked")


def _check_return(kind: str, f: dict[str, Any], st: dict[str, Any], messages: list[dict[str, Any]]) -> None:
    """A return names this deal's order, and an answer needs a request."""
    if not st["order"] or f["order_ref"] != st["order"]["order_ref"]:
        raise DealError("a return needs this deal's order reference")
    if kind == "return_answer" and not any(m["kind"] == "return_request" and not m["erased"] for m in messages):
        raise DealError("there is no return request to answer")


# kind -> the check of where it may come in a purchase; a kind that is not listed may come at any time
_ORDER_CHECKS: dict[str, Callable[[str, dict[str, Any], dict[str, Any], list[dict[str, Any]]], None]] = {
    "quote": _check_quote, "counter_offer": _check_reply_to_quote, "accept": _check_reply_to_quote, "order": _check_order_message,
    "invoice": _check_invoice, "slot_offer": _check_slot, "slot_pick": _check_slot, "slot_confirm": _check_slot,
    "return_request": _check_return, "return_answer": _check_return,
}


def _check_order(kind: str, f: dict[str, Any], st: dict[str, Any], messages: list[dict[str, Any]]) -> None:
    """The order of a purchase. Raises DealError with the reason, in words the other side could act on."""
    check = _ORDER_CHECKS.get(kind)
    if check is not None:
        check(kind, f, st, messages)


def send(db: Database, ws: str, deal_id: str, kind: str, fields: Any, reply_to: Optional[int] = None,
         request_key: Optional[str] = None) -> dict[str, Any]:
    """Put one message on the deal. The same request_key from the same side returns the first message again."""
    deal, side = _member(db, ws, deal_id)
    body = clean(kind, fields or {})
    who = KINDS[kind]["from"]
    if who not in (side, "either"):
        raise DealError(f"only the {who} sends a message of kind {kind}")
    if request_key is not None and (not isinstance(request_key, str) or not 1 <= len(request_key) <= 80):
        raise DealError("request_key: up to 80 characters")
    with db.tx() as c:
        if request_key:
            old = c.execute(f"SELECT {MESSAGE_COLUMNS} FROM deal_messages WHERE deal_id=? AND from_side=? AND request_key=?", (deal_id, side, request_key)).fetchone()
            if old is not None:
                if old["kind"] != kind or json.loads(old["fields_json"]) != body:
                    raise DealError("this request key was used for a different message")
                return {**_row_to_message(old), "deal_id": deal_id, "repeated": True}
        state = c.execute("SELECT state FROM deals WHERE deal_id=?", (deal_id,)).fetchone()["state"]
        if state != "open":
            raise DealError("this deal is closed; start a new deal to go on")
        rows = c.execute(f"SELECT {MESSAGE_COLUMNS} FROM deal_messages WHERE deal_id=? ORDER BY seq", (deal_id,)).fetchall()
        messages = [_row_to_message(r) for r in rows]
        if len(messages) >= MAX_MESSAGES:
            raise DealError("this deal is full; close it and start a new one")
        if reply_to is not None and (type(reply_to) is not int or not any(m["seq"] == reply_to for m in messages)):
            raise DealError("reply_to must be the number of a message on this deal")
        _check_order(kind, body, stage(messages), messages)
        seq = (messages[-1]["seq"] if messages else 0) + 1
        prev = messages[-1]["digest"] if messages else _digest(deal_id)
        dig = _digest(prev + canonical({"seq": seq, "from": side, "kind": kind, "fields": body, "reply_to": reply_to}))
        mid = new_id("msg")
        c.execute("INSERT INTO deal_messages VALUES (?,?,?,?,?,?,?,?,?,?,0)",
                  (mid, deal_id, seq, side, kind, json.dumps(body, sort_keys=True), reply_to, dig, request_key, now_iso()))
        if kind == "close":
            c.execute("UPDATE deals SET state='closed', closed_at=?, closed_by=? WHERE deal_id=?", (now_iso(), side, deal_id))
    return {"deal_id": deal_id, "seq": seq, "from": side, "kind": kind, "fields": body, "reply_to": reply_to, "digest": dig, "repeated": False}


def view(db: Database, ws: str, deal_id: str, after: int = 0) -> dict[str, Any]:
    """The deal as this workspace may see it: its own side, the stage and the messages (all of them, or those after a number)."""
    deal, side = _member(db, ws, deal_id)
    messages = _messages(db, deal_id)
    return {"deal_id": deal_id, "side": side, "subject": deal["subject"], "state": deal["state"], "closed_by": deal["closed_by"],
            "stage": stage(messages), "messages": [m for m in messages if m["seq"] > (after if type(after) is int else 0)],
            "chain_ok": chain_ok(deal_id, messages), "checks": checks(db, ws, deal_id)}


def checks(db: Database, ws: str, deal_id: str) -> list[dict[str, Any]]:
    """This side's own checks of the deal's messages. The other side never sees them."""
    return [{"seq": r["seq"], "tool": r["tool"], "result_id": r["result_id"]} for r in db.query(
        "SELECT seq, tool, result_id FROM deal_checks WHERE workspace_id=? AND deal_id=? ORDER BY seq, tool", (ws, deal_id))]


def note_check(db: Database, ws: str, deal_id: str, seq: Any, tool: Any, result_id: Any) -> dict[str, Any]:
    """Remember that this side checked message `seq` with one of its tools, and which saved result holds the check.
    The first check of a message with a tool stays; a later one for the same message and tool changes nothing."""
    _member(db, ws, deal_id)
    if type(seq) is not int or not db.one("SELECT 1 FROM deal_messages WHERE deal_id=? AND seq=?", (deal_id, seq)):
        raise DealError("seq must be the number of a message on this deal")
    tool, result_id = _ref(tool), _ref(result_id)
    if not db.one("SELECT 1 FROM results WHERE result_id=? AND workspace_id=?", (result_id, ws)):
        raise DealError("result_id must be one of your own saved results")
    with db.tx() as c:
        c.execute("INSERT OR IGNORE INTO deal_checks (workspace_id, deal_id, seq, tool, result_id, created_at) VALUES (?,?,?,?,?,?)",
                  (ws, deal_id, seq, tool, result_id, now_iso()))
    kept = db.one("SELECT result_id FROM deal_checks WHERE workspace_id=? AND deal_id=? AND seq=? AND tool=?", (ws, deal_id, seq, tool))
    return {"deal_id": deal_id, "seq": seq, "tool": tool, "result_id": kept["result_id"], "kept_earlier": kept["result_id"] != result_id}


def chain_ok(deal_id: str, messages: list[dict[str, Any]]) -> Optional[bool]:
    """True when every message's digest follows from the one before it. Erased messages keep their digest but no
    fields, so a thread with an erased message reports None for "cannot be checked any more"."""
    prev = _digest(deal_id)
    for m in messages:
        if m["erased"]:
            return None
        want = _digest(prev + canonical({"seq": m["seq"], "from": m["from"], "kind": m["kind"], "fields": m["fields"], "reply_to": m["reply_to"]}))
        if want != m["digest"]:
            return False
        prev = m["digest"]
    return True


def deals(db: Database, ws: str) -> list[dict[str, Any]]:
    rows = db.query(f"SELECT {DEAL_COLUMNS} FROM deals WHERE buyer_ws=? OR shop_ws=? ORDER BY created_at, deal_id", (ws, ws))
    out = []
    for r in rows:
        n = db.one("SELECT COUNT(*) AS n, MAX(seq) AS last FROM deal_messages WHERE deal_id=?", (r["deal_id"],))
        out.append({"deal_id": r["deal_id"], "side": "buyer" if r["buyer_ws"] == ws else "shop", "subject": r["subject"], "state": r["state"],
                    "messages": n["n"], "created_at": r["created_at"]})
    return out


def leave(db: Database, ws: str, deal_id: str) -> dict[str, Any]:
    """Leave a deal: this side's messages are erased from the thread (kind and time stay, fields go) and the deal closes."""
    deal, side = _member(db, ws, deal_id)
    with db.tx() as c:
        n = _erase_side(c, deal_id, side)
        c.execute("DELETE FROM deal_checks WHERE workspace_id=? AND deal_id=?", (ws, deal_id))
    return {"deal_id": deal_id, "left_as": side, "messages_erased": n, "state": "closed"}


def _erase_side(c: sqlite3.Connection, deal_id: str, side: str) -> int:
    n = c.execute("UPDATE deal_messages SET fields_json='{}', erased=1, request_key=NULL WHERE deal_id=? AND from_side=? AND erased=0",
                  (deal_id, side)).rowcount
    if side == "buyer":     # what the buyer wanted to buy is the buyer's own words
        c.execute("UPDATE deals SET subject='(removed)' WHERE deal_id=?", (deal_id,))
    c.execute(f"UPDATE deals SET {side}_ws=NULL, state='closed', closed_at=COALESCE(closed_at, ?), closed_by=COALESCE(closed_by, ?) WHERE deal_id=?",
              (now_iso(), side, deal_id))
    c.execute("DELETE FROM deal_messages WHERE deal_id IN (SELECT deal_id FROM deals WHERE deal_id=? AND buyer_ws IS NULL AND shop_ws IS NULL)", (deal_id,))
    c.execute("DELETE FROM deals WHERE deal_id=? AND buyer_ws IS NULL AND shop_ws IS NULL", (deal_id,))
    return n


def forget_left(c: sqlite3.Connection, ws: str, keys: dict[str, Any]) -> None:
    """Erase again what a workspace erased by leaving deals, when a restored backup brings it back."""
    for deal_id in keys.get("left") or []:
        r = c.execute("SELECT buyer_ws, shop_ws FROM deals WHERE deal_id=?", (deal_id,)).fetchone()
        side = r and ("buyer" if r["buyer_ws"] == ws else "shop" if r["shop_ws"] == ws else None)
        if side:
            _erase_side(c, deal_id, side)
        c.execute("DELETE FROM deal_checks WHERE workspace_id=? AND deal_id=?", (ws, deal_id))


def forget_workspace(c: sqlite3.Connection, ws: str) -> int:
    """Everything this workspace put on any counter, for when the workspace is deleted. Runs in the caller's transaction."""
    n = 0
    for r in c.execute("SELECT deal_id, buyer_ws, shop_ws FROM deals WHERE buyer_ws=? OR shop_ws=?", (ws, ws)).fetchall():
        n += _erase_side(c, r["deal_id"], "buyer" if r["buyer_ws"] == ws else "shop")
    c.execute("DELETE FROM deal_counters WHERE shop_ws=?", (ws,))
    c.execute("DELETE FROM deal_checks WHERE workspace_id=?", (ws,))
    return n
