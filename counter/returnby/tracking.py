"""Return By tracking: what the buyer records on a saved order after the date is known.

A return and its refund are followed per item (requested, shipped back, received, refunded), and the words of a
receipt or a seller's note can be added to a saved order. Everything here is recorded for the buyer only.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from typing import Any

from ..core import reminders
from ..core.envelope import Evidence, Missing, Result
from ..core.ids import digest, now_iso
from ..core.kit import Context, InputError
from ..core.money import Money, MoneyError
from . import dates, engine
from .orders import PRODUCT_NAME, RULE_VERSION, _order_for, _today, order_link, reminder_key

REFUND_STAGES = ("requested", "shipped_back", "received", "refunded_partial", "refunded_full")
STAGE_DONE_ACTION = {"request": "requested", "ship": "shipped_back", "deliver": "received"}


def _money(v: Any, field: str) -> Money | None:
    if v in (None, ""):
        return None
    try:
        return Money.from_json(v) if isinstance(v, dict) else Money.parse(str(v), "USD")
    except MoneyError as exc:
        raise InputError(f"{field}: {exc}") from exc


@dataclass
class _RefundNote:
    """One recorded stage of a return, with what it means for the item's reminder and to-do."""
    okey: str
    line: str
    stage: str
    on: str
    item: dict
    track: dict
    follow_up: list
    finished: bool
    got: Money | None
    proof: dict
    closes: str | None


def _refund_track(body: dict, line: str, stage: str) -> dict:
    """The stages recorded so far for this item; a stage that comes before the last one recorded is refused."""
    track = dict((body.get("refunds") or {}).get(line) or {"stages": []})
    done = [s["stage"] for s in track["stages"]]
    if done and REFUND_STAGES.index(stage) < REFUND_STAGES.index(done[-1]) and stage not in done:
        raise InputError(f"stage {stage} comes before {done[-1]}")
    return track


def _refund_entry(payload: dict, stage: str, on: str) -> tuple[dict, Money | None]:
    """(the entry for this stage, the refund amount when one was given)."""
    entry = {"stage": stage, "date": on, "recorded_at": now_iso()}
    for k in ("return_code", "tracking_number", "carrier", "note"):
        if payload.get(k):
            entry[k] = str(payload[k])[:120]
    refund = _money(payload.get("refund_amount"), "refund_amount")
    fees = []
    for f in payload.get("fees") or []:
        m = _money(f.get("amount"), "fee amount")
        if m:
            fees.append({"label": str(f.get("label", "fee"))[:60], "amount": m.to_json()})
    if refund:
        entry["refund_amount"] = refund.to_json()
    if fees:
        entry["fees"] = fees
    if stage.startswith("refunded"):
        entry["user_confirmed"] = bool(payload.get("user_confirmed"))
    return entry, refund


def _refund_sums(track: dict, item: dict) -> tuple[Money | None, Money | None, Money | None]:
    """(the refund to expect, the fees listed, the refund recorded last)."""
    price = _money(item.get("price"), "price")
    expected = price.times(item.get("qty", 1)) if price else None
    fee_total = None
    for s in track["stages"]:
        for f in s.get("fees", []):
            fee_total = Money.from_json(f["amount"]) if fee_total is None else fee_total + Money.from_json(f["amount"])
    got = None
    for s in track["stages"]:
        if s.get("refund_amount"):
            got = Money.from_json(s["refund_amount"])
    return expected, fee_total, got


def _refund_follow_up(line: str, stage: str, confirmed: bool, track: dict, summary: dict,
                      sums: tuple[Money | None, Money | None, Money | None]) -> list:
    """What the buyer still has to do about this refund; a refund short of the price minus fees is said in `summary`."""
    expected, fee_total, got = sums
    follow_up = []
    if got is not None and expected is not None:
        short = expected - got - (fee_total or Money(0, expected.currency))
        summary["unexplained_difference"] = short.to_json()
        if short.minor > 0:
            follow_up.append({"line_key": line, "what": f"Refund is {short.fmt()} less than the item price minus listed fees",
                              "ask": "Ask the merchant to explain or correct the refund."})
    if stage == "received" and not any(s["stage"].startswith("refunded") for s in track["stages"]):
        follow_up.append({"line_key": line, "what": "Waiting for the refund", "ask": "Mark the refund when it arrives in your account."})
    if stage.startswith("refunded") and not confirmed:
        follow_up.append({"line_key": line, "what": "Refund reported but not confirmed by you",
                          "ask": "Confirm once the money is in your account; only confirmed refunds are counted."})
    return follow_up


def _refund_todo(ctx: Context, n: _RefundNote, conn: sqlite3.Connection, res: Result) -> None:
    """The to-do that says where this return stands."""
    key, title, link = f"rbrefund:{n.okey}:{n.line}", n.item["title"], f"{order_link(n.okey)}#proof-{n.line}"
    if n.finished:
        reminders.upsert_todo(conn, ctx.workspace_id, PRODUCT_NAME, key, f"{title}: refund received",
                              f"Refund confirmed: {n.got.fmt() if n.got else ''}", "View proof", link, "handled", res.result_id)
    elif n.follow_up and n.stage.startswith("refunded"):
        reminders.upsert_todo(conn, ctx.workspace_id, PRODUCT_NAME, key, f"{title}: refund follow-up",
                              n.follow_up[0]["what"], "View proof", link, "today", res.result_id)
    elif any(s["stage"] in ("shipped_back", "received") for s in n.track["stages"]):
        reminders.upsert_todo(conn, ctx.workspace_id, PRODUCT_NAME, key, f"{title}: return shipped, waiting for refund",
                              "Tracking " + n.proof.get("tracking_number", "not recorded"), "View proof", link, "handled", res.result_id)
    elif n.stage == "requested":
        reminders.upsert_todo(conn, ctx.workspace_id, PRODUCT_NAME, key, f"{title}: return requested",
                              "Record the tracking number when you ship it back.", "Add tracking", link, "today", res.result_id)


def _write_refund(ctx: Context, n: _RefundNote, conn: sqlite3.Connection, res: Result) -> None:
    """Write the stage to the saved order, close the reminder the stage answers, and set the to-do."""
    rec = conn.execute("SELECT body_json FROM records WHERE workspace_id=? AND product=? AND kind='order' AND dedup_key=?",
                       (ctx.workspace_id, PRODUCT_NAME, n.okey)).fetchone()
    b = json.loads(rec["body_json"])
    b.setdefault("refunds", {})[n.line] = n.track
    ctx.save_record(conn, "order", b, n.okey)
    closed = 0
    if n.closes and any(s["stage"] in REFUND_STAGES[REFUND_STAGES.index(n.closes):] for s in n.track["stages"]):
        closed = reminders.close(conn, ctx.workspace_id, reminder_key(n.okey, n.line), f"return {n.closes.replace('_', ' ')} on {n.on}")
        conn.execute("UPDATE todos SET state='handled', updated_at=? WHERE workspace_id=? AND dedup_key=?",
                     (now_iso(), ctx.workspace_id, f"rbtodo:{n.okey}:{n.line}"))
    res.data["closed_reminders"] = closed
    _refund_todo(ctx, n, conn, res)


def _refund_result(n: _RefundNote, entry: dict, refund: Money | None, summary: dict) -> Result:
    """The answer for a recorded stage, quoting what the buyer recorded."""
    canon = "; ".join(f"{k}: {v}" for k, v in entry.items() if k not in ("recorded_at", "fees", "refund_amount"))
    if refund:
        canon += f"; refund: {refund.fmt()}"
    ev = Evidence(source="user", kind="user_input", quote=canon, version=entry["recorded_at"], text_range=[0, len(canon)],
                  permitted_use="user_private", locator={"field": "refund_tracking", "line_key": n.line}, note="recorded by the user")
    res = Result(PRODUCT_NAME, "ok" if not n.follow_up else "to_confirm",
                 {"order_key": n.okey, "refund": summary, "follow_up": n.follow_up, "closed": n.finished,
                  "submitted_for_user": False, "note": "Recorded for your tracking only; nothing was sent to the merchant."},
                 RULE_VERSION, evidence=[ev])
    for f in n.follow_up:
        res.missing.append(Missing(f"{n.line}.refund", f["what"], f["ask"], blocking=False))
    return res


def _refund_item(body: dict, payload: dict) -> tuple[str, str, dict]:
    """(line key, stage, the item) of the stage being recorded, checked against the saved order."""
    line = payload.get("line_key")
    stage = payload.get("stage")
    if stage not in REFUND_STAGES:
        raise InputError(f"stage must be one of {', '.join(REFUND_STAGES)}")
    items = {i["line_key"]: i for i in body["order"]["items"]}
    if line not in items:
        raise InputError("unknown line_key for this order")
    return line, stage, items[line]


def h_refund(ctx: Context, payload: dict) -> Result:
    """Refund tracking per item: requested -> shipped back -> received -> partial or full refund."""
    okey, saved = _order_for(ctx, payload)
    body = saved["body"]
    line, stage, item = _refund_item(body, payload)
    decision = (body.get("decisions") or {}).get(line, {})
    track = _refund_track(body, line, stage)
    on = payload.get("date") or _today(body["order"].get("time_zone")).isoformat()
    dates.parse_iso(on)
    entry, refund = _refund_entry(payload, stage, on)
    confirmed = bool(payload.get("user_confirmed"))
    track["stages"] = [s for s in track["stages"] if s["stage"] != stage] + [entry]
    track["stages"].sort(key=lambda s: REFUND_STAGES.index(s["stage"]))
    expected, fee_total, got = _refund_sums(track, item)
    closes = STAGE_DONE_ACTION.get(decision.get("final_action") or "request")
    proof = {k: v for s in track["stages"] for k, v in s.items() if k in ("return_code", "tracking_number", "carrier")}
    summary = {"line_key": line, "title": item["title"], "stages": track["stages"], "expected_refund": expected.to_json() if expected else None,
               "fees": fee_total.to_json() if fee_total else None, "refunded": got.to_json() if got else None, "proof": proof}
    follow_up = _refund_follow_up(line, stage, confirmed, track, summary, (expected, fee_total, got))
    track["follow_up"] = follow_up
    finished = stage == "refunded_full" and confirmed and not follow_up
    track["closed"] = finished
    note = _RefundNote(okey, line, stage, on, item, track, follow_up, finished, got, proof, closes)
    ctx.after(lambda conn, res: _write_refund(ctx, note, conn, res))
    if stage.startswith("refunded") and confirmed and got is not None:
        ctx.metric("refund", {"order_key": okey, "line_key": line, "amount_minor": got.minor, "currency": got.currency,
                              "full": stage == "refunded_full", "user_confirmed": True})
        ctx.metric("saving", {"basis": "user_confirmed_refund", "user_confirmed": True, "amount_minor": got.minor, "currency": got.currency,
                              "order_key": okey, "line_key": line})
    return _refund_result(note, entry, refund, summary)


def h_evidence(ctx: Context, payload: dict) -> Result:
    """Add the words of a receipt or a seller's note to a saved order. Works while the rules cannot be read."""
    okey, saved = _order_for(ctx, payload)
    kind = payload.get("kind", "seller_note")
    if kind not in ("seller_note", "receipt", "other"):
        raise InputError("kind must be seller_note, receipt or other")
    text = str(payload.get("text") or "")
    label = "Text you added"
    text = text.strip()
    if not text:
        raise InputError("add the words of the note or receipt")
    evid = digest(text)
    entry = {"evidence_id": evid, "kind": kind, "text": text, "label": label, "added_at": now_iso(),
             "line_key": payload.get("line_key")}

    def _do(conn: sqlite3.Connection, res: Result) -> None:
        rec = conn.execute("SELECT body_json FROM records WHERE workspace_id=? AND product=? AND kind='order' AND dedup_key=?",
                           (ctx.workspace_id, PRODUCT_NAME, okey)).fetchone()
        b = json.loads(rec["body_json"])
        if evid not in {e["evidence_id"] for e in b.get("added_evidence", [])}:
            b.setdefault("added_evidence", []).append(entry)
        o = b["order"]
        o.setdefault("_sources", {})[evid] = {"text": text, "kind": "seller_note" if kind == "seller_note" else kind, "label": label}
        if kind in ("seller_note", "receipt") and text not in {t["text"] for t in o.get("order_terms", [])}:
            if engine.parse_terms(text)["days"] or engine.parse_terms(text)["no_returns"]:
                o.setdefault("order_terms", []).append({"text": text, "span": [0, len(text)], "source": evid, "line_key": payload.get("line_key")})
        b["needs_rematch"] = True
        ctx.save_record(conn, "order", b, okey)
    ctx.after(_do)
    ev = Evidence(source=f"user-evidence:{evid[7:23]}", kind="seller_claim" if kind == "seller_note" else "user_input", quote=text,
                  version=evid, text_range=[0, len(text)], permitted_use="seller_claim" if kind == "seller_note" else "user_private",
                  locator={"field": kind}, note=label)
    parsed = engine.parse_terms(text)
    return Result(PRODUCT_NAME, "ok", {"order_key": okey, "evidence_id": evid, "kind": kind, "label": label, "parsed_terms": parsed,
                                       "next": "Resolve the order again (POST /returns/resolve with order_key) to apply it."},
                  RULE_VERSION, evidence=[ev])
