"""Haggle views of what a workspace holds: receipts, the overview, product metrics, the list of purchase orders with
their quotes, and deleting one purchase order or one quote with everything made from it.
"""
from __future__ import annotations

import copy
import csv
import io
import json
import sqlite3

from ..core import ledger
from ..core.db import Database
from ..core.kit import Context, InputError
from . import engine, store
from .support import SANDBOX, _public_po

# ---------------------------------------------------------------- receipts, overview, metrics

CSV_FIELDS = ("order_id", "request_key", "state", "seller_id", "payee_ref", "item_title", "product_version", "quantity", "amount",
              "currency", "approval_id", "quote_digest", "receipt_id", "charged_at", "delivery_state", "sandbox")


def receipt_rows(db: Database, ws: str, po_id: str | None = None) -> list:
    rows = []
    for o in store.all_of(db, ws, "order"):
        if po_id and o["po_id"] != po_id:
            continue
        rec = o.get("receipt") or {}
        rows.append({"order_id": o["order_id"], "request_key": o["request_key"], "state": o["state"], "seller_id": o["seller_id"],
                     "payee_ref": o["payee_ref"], "item_title": o["item"].get("title"), "product_version": o["item"].get("product_version"),
                     "quantity": o["item"].get("quantity"), "amount": f"{o['amount_minor'] // 100}.{o['amount_minor'] % 100:02d}",
                     "currency": o["currency"], "approval_id": o["approval_id"], "quote_digest": o["quote_digest"],
                     "receipt_id": rec.get("receipt_id", ""), "charged_at": rec.get("at", ""), "delivery_state": o["state"],
                     "sandbox": "yes, no real money"})
    return rows


def h_export(ctx: Context, payload: dict) -> dict:
    fmt = payload.get("format", "both")
    if fmt not in ("csv", "json", "both"):
        raise InputError("format must be csv, json or both")
    rows = receipt_rows(ctx.db, ctx.workspace_id, payload.get("po_id"))
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=CSV_FIELDS, lineterminator="\n")
    w.writeheader()
    for r in rows:
        w.writerow(r)
    out = {"label": SANDBOX, "count": len(rows), "note": "Sandbox receipts. No real money moved."}
    if fmt in ("csv", "both"):
        out["csv"] = buf.getvalue()
    if fmt in ("json", "both"):
        out["json"] = rows
    return out


def h_overview(ctx: Context, payload: dict) -> dict:
    ws = ctx.workspace_id
    pos = {}
    for p in store.all_of(ctx.db, ws, "po_version"):
        pos.setdefault(p["po_id"], []).append(_public_po(p))
    threads = []
    for t in store.all_of(ctx.db, ws, "thread"):
        vs = store.quote_versions(ctx.db, ws, t["thread_id"])
        threads.append({**t, "versions": [{k: v.get(k) for k in ("version", "digest", "total_minor", "currency", "status", "valid_until",
                                                                  "seller_id", "display_name", "product_version", "eval_result_id", "received_at")}
                                          for v in vs]})
    return {"purchase_orders": {k: sorted(v, key=lambda p: p["version"]) for k, v in pos.items()}, "threads": threads,
            "approvals": store.all_of(ctx.db, ws, "approval"), "orders": store.all_of(ctx.db, ws, "order"),
            "sandbox_ledger": store.all_of(ctx.db, ws, "sandbox_charge"), "label": SANDBOX}


def h_metrics(ctx: Context, payload: dict) -> dict:
    """This workspace's Haggle product metrics: counts per metric, and the counted savings."""
    rows = ctx.db.query("SELECT name, value_json FROM metrics WHERE workspace_id=? AND product='haggle' ORDER BY rowid", (ctx.workspace_id,))
    counts = {n: 0 for n in ledger.METRIC_NAMES}
    saved = {}
    for r in rows:
        counts[r["name"]] = counts.get(r["name"], 0) + 1
        if r["name"] == "saving":
            v = json.loads(r["value_json"])
            saved[v.get("currency") or "USD"] = saved.get(v.get("currency") or "USD", 0) + int(v.get("amount_minor") or 0)
    return {"counts": counts, "savings": {c: engine.money(m, c) for c, m in sorted(saved.items())}, "label": SANDBOX,
            "definitions": {"task_completed": "a quote evaluated, quotes compared, a quote approved, or an order accepted after delivery",
                            "next_use": "this workspace started another purchase order after its first",
                            "payment": "a sandbox charge (no real money)", "refund": "a refund you confirmed",
                            "saving": "a traceable same-spec, same-fee-basis price drop from the first valid quote; rejected or "
                                      "expired quotes and list prices never count"}}


# ---------------------------------------------------------------- your purchases: list, delete, save to a file, load a file

FORMAT = "haggle/1"
PO_FIELDS = ("po_id", "title", "currency", "quantity", "must_haves", "preferences", "renewal_acceptable", "max_rounds",
             "authority", "acceptance")
MAX_IMPORT = 50


def po_entry(po: dict) -> dict:
    """A purchase order as the buyer entered it, with the budget as text."""
    out = {k: copy.deepcopy(po[k]) for k in PO_FIELDS if po.get(k) not in (None, "", [], {})}
    if po.get("renewal_acceptable") is not None:
        out["renewal_acceptable"] = po["renewal_acceptable"]
    if po.get("budget_minor") is not None:
        out["budget"] = engine.fmt(po["budget_minor"], po.get("currency") or "USD")
    return out


def _latest_quotes(db: Database, ws: str, po_id: str) -> list:
    """The newest version of every quote thread of one purchase order."""
    by_thread = {}
    for v in store.all_of(db, ws, "quote_version"):
        if v.get("po_id") == po_id and (v["thread_id"] not in by_thread or v["version"] >= by_thread[v["thread_id"]]["version"]):
            by_thread[v["thread_id"]] = v
    return sorted(by_thread.values(), key=lambda v: v.get("received_at") or "")


def _current_result(db: Database, ws: str, result_id: str | None) -> sqlite3.Row | None:
    """The newest result that replaced `result_id` through corrections (or itself)."""
    rid = result_id
    for _ in range(50):
        nxt = db.one("SELECT result_id FROM results WHERE workspace_id=? AND supersedes=?", (ws, rid))
        if nxt is None:
            break
        rid = nxt["result_id"]
    row = db.one("SELECT result_id, status, body_json, checked_at FROM results WHERE workspace_id=? AND result_id=?", (ws, rid))
    return row


def h_purchases(ctx: Context, payload: dict) -> dict:
    ws = ctx.workspace_id
    pos = {}
    for p in store.all_of(ctx.db, ws, "po_version"):
        if p["po_id"] not in pos or p["version"] > pos[p["po_id"]]["version"]:
            pos[p["po_id"]] = p
    out = []
    for po in sorted(pos.values(), key=lambda p: p.get("created_at") or ""):
        quotes = []
        for v in _latest_quotes(ctx.db, ws, po["po_id"]):
            row = _current_result(ctx.db, ws, v.get("eval_result_id"))
            d = json.loads(row["body_json"])["data"] if row else {}
            quotes.append({"thread_id": v["thread_id"], "version": v["version"], "seller": v.get("display_name") or "",
                           "status": row["status"] if row else v.get("status"),
                           "status_label": d.get("status_label") or engine.STATUS_LABELS.get(v.get("status"), v.get("status")),
                           "total": d.get("total") if d.get("total_known") else None,
                           "result_id": row["result_id"] if row else None, "checked_at": row["checked_at"] if row else None,
                           "entry": v.get("entry") or {"text": v.get("text", "")}})
        out.append({"po_id": po["po_id"], "title": po.get("title"), "budget": engine.money(po["budget_minor"], po["currency"]),
                    "state": po.get("state", "open"), "purchase_order": po_entry(po), "quotes": quotes})
    return {"purchases": out}


def _needles(db: Database, ws: str, po_id: str | None, thread_id: str | None) -> list:
    """Ids whose records and results belong to one purchase order, or to one quote thread."""
    threads = {thread_id} if thread_id else {v["thread_id"] for v in store.all_of(db, ws, "quote_version") if v.get("po_id") == po_id} | \
        {t["thread_id"] for t in store.all_of(db, ws, "thread") if t.get("po_id") == po_id}
    ids = set(threads) | ({po_id} if po_id and not thread_id else set())
    for a in store.all_of(db, ws, "approval"):
        if a["binding"].get("thread_id") in threads:
            ids.add(a["approval_id"])
    for o in store.all_of(db, ws, "order"):
        if o.get("approval_id") in ids:
            ids |= {o["order_id"], o["request_key"]}
    return sorted(ids)


def h_delete(ctx: Context, payload: dict) -> dict:
    """Delete one purchase order (po_id) or one quote (thread_id) and everything made from it: quote versions, checks,
    approvals, sandbox orders and charges, results, evidence, to-dos and links."""
    po_id, thread_id = payload.get("po_id"), payload.get("thread_id")
    if not po_id and not thread_id:
        raise InputError("send po_id or thread_id")
    ws = ctx.workspace_id
    if po_id and not store.current_po(ctx.db, ws, str(po_id)):
        raise InputError("no such purchase order in this workspace")
    if thread_id and not store.quote_versions(ctx.db, ws, str(thread_id)) and not store.get(ctx.db, ws, "thread", str(thread_id)):
        raise InputError("no such quote in this workspace")
    needles = _needles(ctx.db, ws, str(po_id) if po_id else None, str(thread_id) if thread_id else None)
    quoted = [json.dumps(n) for n in needles]
    records = [r["record_id"] for r in ctx.db.query("SELECT record_id, kind, dedup_key, body_json FROM records WHERE workspace_id=? AND product='haggle'", (ws,))
               if (r["kind"] == "po_version" and po_id and not thread_id and r["dedup_key"].startswith(f"{po_id}:"))
               or (r["kind"] != "po_version" and any(q in r["body_json"] for q in quoted))]
    results = [r["result_id"] for r in ctx.db.query("SELECT result_id, body_json FROM results WHERE workspace_id=? AND product='haggle'", (ws,))
               if any(q in r["body_json"] for q in quoted)]
    ctx.kit.lifecycle.purge_items(ws, result_ids=results, record_ids=records, refs=needles, drop_reminders=True)
    return {"deleted": po_id or thread_id, "records_deleted": len(records), "results_deleted": len(results)}
