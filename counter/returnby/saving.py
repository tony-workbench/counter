"""Return By saving: the saved order, its reminders and its to-dos, all in the buyer's own workspace.

The order is written in the same transaction as its result. A corrected order revokes the live reminders of the
result it replaces; an order whose store was named moves to its new key and leaves nothing behind under the old one.
"""
from __future__ import annotations

import sqlite3
from typing import Any

from ..core import ledger, reminders
from ..core.envelope import Result
from ..core.ids import now_iso
from ..core.kit import Context
from . import engine
from .orders import PRODUCT_NAME, order_link, reminder_key


def _save(ctx: Context, order: dict, okey: str, settings: dict, data: dict, saved: dict | None, payload: dict,
          old_key: str | None = None) -> None:
    body = {"order": order, "settings": settings, "status": None, "added_evidence": (saved or {}).get("body", {}).get("added_evidence", []),
            "refunds": (saved or {}).get("body", {}).get("refunds", {}), "reviews": (saved or {}).get("body", {}).get("reviews", []),
            "past_keys": [k for k in (saved or {}).get("body", {}).get("past_keys", []) + ([old_key] if old_key else []) if k != okey]}
    data["saved"] = True
    prompted = bool(payload.get("prompted"))

    def _do(conn: sqlite3.Connection, res: Result) -> None:
        body["status"] = res.status
        body["last_result_id"] = res.result_id
        body["decisions"] = {i["line_key"]: {k: i.get(k) for k in ("status", "final_action", "last_date", "certainty", "policy_version")}
                             for i in res.data["items"]}
        if old_key:
            move_order(conn, ctx.workspace_id, old_key, okey)
        rid, created = ctx.save_record(conn, "order", body, okey)
        if created:
            n = conn.execute("SELECT COUNT(*) n FROM records WHERE workspace_id=? AND product=? AND kind='order' AND state='current'",
                             (ctx.workspace_id, PRODUCT_NAME)).fetchone()["n"]
            if n >= 2:
                ledger.record_metric(conn, ctx.workspace_id, PRODUCT_NAME, "next_use",
                                     {"orders_saved": n, "prompted": prompted, "unprompted": not prompted, "order_key": okey,
                                      "note": "a second or later order imported" + (" after a prompt" if prompted else " without a prompt")},
                                     result_id=res.result_id)
    ctx.after(_do)


def move_order(conn: sqlite3.Connection, ws: str, old_key: str, new_key: str) -> None:
    """Give a saved order its new key. Its old reminders and to-dos go; an order already under the new key stays."""
    if conn.execute("SELECT 1 FROM records WHERE workspace_id=? AND product=? AND kind='order' AND dedup_key=?",
                    (ws, PRODUCT_NAME, new_key)).fetchone():
        conn.execute("DELETE FROM records WHERE workspace_id=? AND product=? AND kind='order' AND dedup_key=?", (ws, PRODUCT_NAME, old_key))
    else:
        conn.execute("UPDATE records SET dedup_key=? WHERE workspace_id=? AND product=? AND kind='order' AND dedup_key=?",
                     (new_key, ws, PRODUCT_NAME, old_key))
    _revoke_order(conn, ws, old_key, "the order's store changed")
    for pre in ("rbtodo:", "rbrefund:", "rem:rb:"):
        conn.execute("DELETE FROM todos WHERE workspace_id=? AND substr(dedup_key, 1, ?)=?",
                     (ws, len(pre + old_key) + 1, f"{pre}{old_key}:"))


def _schedule(ctx: Context, okey: str, items: list, settings: dict, data: dict) -> None:
    off = set(settings.get("off") or [])
    for d in items:
        plan = d.get("reminder_plan")
        if not plan or d["line_key"] in off:
            continue
        note = ""
        if d.get("ship_by_estimate"):
            note = f"Must arrive by {d['last_date']}; estimated ship-by {d['ship_by_estimate']['date']} ({d['ship_by_estimate']['note']})"
        ctx.reminder(reminder_key(okey, d["line_key"]), plan["title"], plan["due_date"], plan["remind_on"], plan["certainty"],
                           link=d.get("policy_url") or "", note=note)
        data["reminders"].append({"line_key": d["line_key"], "title": plan["title"], "due_date": plan["due_date"], "remind_on": plan["remind_on"],
                                  "certainty": plan["certainty"], "label": reminders.LABELS[plan["certainty"]], "link": d.get("policy_url"),
                                  "days_before": settings.get("days_before", engine.DEFAULT_DAYS_BEFORE)})


def _todos(ctx: Context, okey: str, items: list, settings: dict) -> None:
    for d in items:
        key = f"rbtodo:{okey}:{d['line_key']}"
        link = d.get("policy_url") or order_link(okey)
        if settings.get("remind") and d.get("reminder_plan"):
            ctx.todo(key, f"{d['title']}: reminder on", f"{d['certainty_label']}. See the reminder.", "Open policy", link, "handled")
        elif d["status"] == "open":
            act = {"request": "request", "ship": "ship", "deliver": "arrival"}[d["final_action"]]
            ctx.todo(key, f"{d['title']}: confirm last {act} date", f"{d['last_date']} - {d['certainty_label']}.", "Open policy", link, "today")
        elif d["status"] in ("to_confirm", "maybe_closed"):
            ctx.todo(key, f"{d['title']}: confirm the return deadline", d["missing"][0]["reason"] if d["missing"] else "",
                     "Add evidence" if d.get("policy_state") != "service_unavailable" else "Open order", order_link(okey), "today")


def _revoke_order(conn: sqlite3.Connection, ws: str, okey: str, reason: str, lines: Any = None) -> list:
    rows = conn.execute("SELECT reminder_id, dedup_key FROM reminders WHERE workspace_id=? AND dedup_key LIKE ? AND state IN ('scheduled','sent','in_app')",
                        (ws, f"rb:{okey}:%")).fetchall()
    out = []
    for r in rows:
        if lines is not None and r["dedup_key"].split(":", 3)[-1] not in lines:
            continue
        conn.execute("UPDATE reminders SET state='revoked', note=? WHERE reminder_id=?", (reason, r["reminder_id"]))
        conn.execute("UPDATE todos SET state='handled', detail=?, updated_at=? WHERE workspace_id=? AND dedup_key=?",
                     (f"Reminder removed: {reason}", now_iso(), ws, "rem:" + r["dedup_key"]))
        out.append(r["reminder_id"])
    return out


def on_superseded(ctx: Context, conn: sqlite3.Connection, old_body: dict, new_result: Result) -> None:
    """A corrected order revokes every live reminder of that order; the new result schedules fresh ones."""
    okey = (old_body.get("data") or {}).get("order_key")
    if okey:
        _revoke_order(conn, ctx.workspace_id, okey, f"replaced by {new_result.result_id}")
