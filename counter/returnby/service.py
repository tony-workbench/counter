"""Return By service: endpoints, saving, reminders, refund tracking and rematching.

Main interface: POST /returns/resolve, purpose "resolve_returns" (item lines, time events, policy version ->
final action, date, certainty per item). The return rules are the ones entered in the same workspace (stores.py):
an order whose store matches none of them gets a question and no date. Orders, rules, reminders and refund
notes are kept in that workspace. Nothing is ever submitted to a merchant.
"""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import date  # noqa: F401
from typing import Callable
from urllib.parse import quote  # noqa: F401

from ..core import ledger, reminders  # noqa: F401
from ..core.db import Database
from ..core.envelope import Evidence, Missing, Result, verify_quote  # noqa: F401
from ..core.ids import digest, now, now_iso  # noqa: F401
from ..core.kit import Context, Endpoint, InputError, Product, Toolkit
from ..core.money import Money, MoneyError  # noqa: F401
from . import dates, engine, parse, policies, rules, stores  # noqa: F401
# The parts of the service live in sibling modules; every name stays reachable here.
from .orders import (HANDOFF_USED, PRODUCT_NAME, RULE_VERSION, _apply_handoff, _apply_overrides, _find_saved, _iso_day,  # noqa: F401
                     _load_saved, _match_again, _merge_saved, _normalize_structured, _order_for, _replaced_record, _sources_map,
                     _store_name, _structured_text, _today, accepted_handoff_fields, build_order, order_key, order_link, reminder_key)
from .resolve import (BY_YOU, LIVE, _decide, _decide_items, _first_quote, _kind_in_doubt, _label, _link_proposal,  # noqa: F401
                      _order_evidence, _policy_evidence, _public_order, _say_what_to_add, _store_state, _without_window,
                      display_guard, resolve_core, what_changed)
from .saving import _revoke_order, _save, _schedule, _todos, move_order, on_superseded  # noqa: F401
from .tracking import REFUND_STAGES, STAGE_DONE_ACTION, _money, h_evidence, h_refund  # noqa: F401




# ------------------------------------------------------------------ handlers
def h_resolve(ctx: Context, payload: dict) -> Result:
    return resolve_core(ctx, payload)


def h_import(ctx: Context, payload: dict) -> Result:
    """Recognition only: what was read, where, before any policy is applied (confirm item, seller, delivery date)."""
    try:
        directory = parse.directory_from_index(policies.index_for(ctx.kit, ctx.workspace_id))
    except policies.PolicyServiceDown:
        directory = []
    built = build_order(ctx, {**payload, "save": False}, directory)
    order = built["order"]
    evidence, missing = [], []
    sources = order.get("_sources") or {}
    use = "user_private"
    src = next((it.get("src") for it in order["items"] if it.get("src")), None) or next(iter(sources), None)
    if src in sources:
        text, typed = sources[src]["text"], sources[src]["kind"] == "structured"
        for f, rng in (order.get("evidence") or {}).items():
            ev = _order_evidence(text, src, rng, f, use, typed=typed)
            if ev:
                evidence.append(ev)
        for it in order["items"]:
            for f, rng in (it.get("evidence") or {}).items():
                ev = _order_evidence(text, src, rng, f, use, it.get("line_id"), typed)
                if ev:
                    evidence.append(ev)
    for k, ask in (("merchant_id", "Which store is this order from?"), ("order_date", "Add the order date."),
                   ("region", "Where was it shipped?")):
        if not order.get(k):
            missing.append(Missing(k, f"{k.replace('_', ' ')} not recognized", ask, blocking=(k == "merchant_id")))
    for it in order["items"]:
        if not it.get("delivered_on"):
            missing.append(Missing(f"{it['line_id']}.delivered_on", "no delivery date for this item" +
                                   (f" (expected {it['expected_on']})" if it.get("expected_on") else ""), "Confirm the delivery date.", False))
    items = [{k: it.get(k) for k in ("line_id", "line_key", "title", "category", "category_guessed", "qty", "price", "seller", "seller_name",
                                    "final_sale", "custom", "opened", "delivered_on", "delivered_how", "expected_on", "package")}
             for it in order["items"]]
    status = "to_confirm" if items else "needs_input"
    uniq = {e.digest: e for e in evidence}
    return Result(PRODUCT_NAME, status, {"order": _public_order(order, built["recognition"]), "items": items, "order_key": order_key(order),
                                         "warnings": order.get("warnings", []), "suspicious": order.get("suspicious", []),
                                         "next": ["Confirm each item, the actual seller and the delivery date", "Turn on the reminder"]},
                  RULE_VERSION, evidence=list(uniq.values()), missing=missing)


def h_reminders(ctx: Context, payload: dict) -> Result:
    """Turn reminders on or off and change how many days ahead (default 3)."""
    okey, saved = _order_for(ctx, payload)
    on = bool(payload.get("on", True))
    body = saved["body"]
    settings = dict(body.get("settings") or {})
    if payload.get("days_before") is not None:
        n = int(payload["days_before"])
        if not 0 <= n <= 30:
            raise InputError("days_before must be between 0 and 30")
        settings["days_before"] = n
    lines = payload.get("lines")
    if lines:
        off = set(settings.get("off") or [])
        off = (off - set(lines)) if on else (off | set(lines))
        settings["off"] = sorted(off)
        settings["remind"] = True if on else settings.get("remind", False)
    else:
        settings["remind"] = on
        settings["off"] = [] if on else settings.get("off", [])
    last = body.get("last_result_id")
    if not on:
        ctx.after(lambda conn, res: res.data.__setitem__("revoked", _revoke_order(conn, ctx.workspace_id, okey, "turned off by the user", lines)))
    ctx.supersedes = last
    if last:
        ctx.after(lambda conn, res: conn.execute("UPDATE results SET stale=1, stale_reason=? WHERE result_id=? AND stale=0",
                                                 (f"reminder settings changed; replaced by {res.result_id}", last)))
    res = resolve_core(ctx, {"order_key": okey, "remind": settings["remind"], "days_before": settings.get("days_before"),
                             "_settings": settings, "overrides": payload.get("overrides")})   # a correction of this result
    res.data["reminder_settings"] = settings
    return res


REDACT = [(re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), "[email]"), (re.compile(r"\b\d{3}[-. ]\d{3}[-. ]\d{4}\b"), "[phone]"),
          (re.compile(r"\b[A-Z0-9]{8,}\b"), "[code]"), (re.compile(r"\b\d{5}(?:-\d{4})?\b"), "[zip]")]


def redact(s: str) -> str:
    for pat, rep in REDACT:
        s = pat.sub(rep, s or "")
    return s


def h_share(ctx: Context, payload: dict) -> dict:
    """A redacted list to share: items, actions, dates and certainty; no order number, address, prices, codes or tracking."""
    rid = payload.get("result_id")
    if not rid:
        raise InputError("missing input: result_id")
    r = ctx.db.one("SELECT body_json, workspace_id, product FROM results WHERE result_id=?", (rid,))
    if r is None or r["workspace_id"] != ctx.workspace_id or r["product"] != PRODUCT_NAME:
        raise PermissionError("no such Return By result in this workspace")
    body = json.loads(r["body_json"])
    rows = []
    for i in body["data"].get("items", []):
        rows.append({"item": redact(i["title"]), "status": i["status"], "action": i.get("action_text") or "",
                     "date": i.get("last_date") or i.get("check_date"), "certainty": i.get("certainty_label")})
    merchant = body["data"].get("order", {}).get("merchant_name") if payload.get("include_store", True) else None
    lines = [f"Return list{(' - ' + merchant) if merchant else ''} (redacted)"]
    for x in rows:
        lines.append(f"- {x['item']}: " + (f"{x['action']} {x['date']}" if x["action"] else
                                          ("non-returnable" if x["status"] == "non_returnable" else (f"check by {x['date']}" if x["date"] else "no date yet"))) +
                     f" [{x['certainty']}]")
    return {"result_id": rid, "items": rows, "text": "\n".join(lines),
            "removed": ["order number", "address", "email", "prices", "return codes", "tracking numbers", "evidence quotes"]}


def _next_date(body: dict) -> dict | None:
    """The earliest open date of a saved order, for the list of orders."""
    rows = [d for d in (body.get("decisions") or {}).values() if d.get("status") == "open" and d.get("last_date")]
    return min(rows, key=lambda d: d["last_date"]) if rows else None


def h_order_delete(ctx: Context, payload: dict) -> dict:
    """Delete one saved order and everything made from it: results, dates, reminders, to-dos, refund notes, evidence."""
    okey = payload.get("order_key")
    if not okey:
        if not payload.get("result_id"):
            raise InputError("send order_key or result_id")
        r = ctx.db.one("SELECT body_json FROM results WHERE result_id=? AND workspace_id=? AND product=?",
                       (str(payload["result_id"]), ctx.workspace_id, PRODUCT_NAME))
        if r is None:
            raise InputError("no such result in this workspace")
        okey = (json.loads(r["body_json"]).get("data") or {}).get("order_key")
        if not okey or _load_saved(ctx, okey) is None:     # a text no order could be read from: only its result exists
            ctx.kit.lifecycle.purge_items(ctx.workspace_id, result_ids=[str(payload["result_id"])], drop_reminders=True)
            return {"deleted": None, "results_deleted": 1}
    saved = _load_saved(ctx, str(okey))
    if saved is None:
        raise InputError("no saved order with that key in this workspace")
    ids = order_results(ctx.db, ctx.workspace_id, [saved["dedup_key"], *saved["body"].get("past_keys", [])])
    with ctx.db.tx() as c:
        for k in [saved["dedup_key"], *saved["body"].get("past_keys", [])]:
            c.execute("DELETE FROM reminders WHERE workspace_id=? AND substr(dedup_key, 1, ?)=?", (ctx.workspace_id, len(k) + 4, f"rb:{k}:"))
            for pre in ("rbtodo:", "rbrefund:", "rbpolicy:", "rem:rb:"):
                c.execute("DELETE FROM todos WHERE workspace_id=? AND substr(dedup_key, 1, ?)=?", (ctx.workspace_id, len(pre + k) + 1, f"{pre}{k}:"))
    ctx.kit.lifecycle.purge_items(ctx.workspace_id, result_ids=ids, record_ids=[saved["record_id"]], drop_reminders=True)
    return {"deleted": saved["dedup_key"], "results_deleted": len(ids)}


def order_results(db: Database, ws: str, keys: list) -> list:
    """Every result made for an order, replaced ones too."""
    out = []
    for r in db.query("SELECT result_id, body_json FROM results WHERE workspace_id=? AND product=?", (ws, PRODUCT_NAME)):
        if (json.loads(r["body_json"]).get("data") or {}).get("order_key") in keys:
            out.append(r["result_id"])
    return out


def h_orders(ctx: Context, payload: dict) -> dict:
    out = []
    for r in ctx.records("order"):
        b = r["body"]
        out.append({"order_key": r["dedup_key"], "merchant": b["order"].get("merchant_name"), "order_number": b["order"].get("order_number"),
                    "status": b.get("status"), "items": len(b["order"].get("items", [])), "last_result_id": b.get("last_result_id"),
                    "order_date": b["order"].get("order_date"), "store_seen": b["order"].get("store_seen"),
                    "next": _next_date(b),
                    "refunds": {k: v.get("stages", [])[-1]["stage"] if v.get("stages") else None for k, v in (b.get("refunds") or {}).items()},
                    "evidence_added": len(b.get("added_evidence", [])), "reviews": b.get("reviews", [])[-3:], "needs_rematch": b.get("needs_rematch", False)})
    live = reminders.live(ctx.db, ctx.workspace_id)
    return {"orders": out, "live_reminders": [r for r in live if r["product"] == PRODUCT_NAME]}


BATCH_MAX = 20


def h_batch(ctx: Context, payload: dict) -> dict:
    """Batch import (a paid-feature candidate): resolve up to 20 orders in one call. Each order becomes its
    own saved result, so reminders stay deduplicated per item and a repeated email adds nothing."""
    sources = payload.get("sources")
    if not isinstance(sources, list) or not sources:
        raise InputError("send sources: a list of {kind, text}")
    if len(sources) > BATCH_MAX:
        raise InputError(f"at most {BATCH_MAX} orders per batch")
    ep = next(e for e in PRODUCT.endpoints if e.path == "/returns/resolve")
    session = {"workspace_id": ctx.workspace_id}
    out = []
    for n, src in enumerate(sources):
        sub = {"source": src, "remind": bool(payload.get("remind")), "_batch": True, "prompted": bool(payload.get("prompted"))}
        c = Context(ctx.kit, session, PRODUCT, ep)
        try:
            res = resolve_core(c, sub)
        except (InputError, ValueError) as exc:
            out.append({"index": n, "error": str(exc)})
            continue
        body = ctx.kit._persist(c, PRODUCT, ep, sub, res)
        d = body["data"]
        out.append({"index": n, "result_id": body["result_id"], "status": body["status"], "order_key": d.get("order_key"),
                    "merchant": d.get("order", {}).get("merchant_name"), "items": len(d.get("items", [])),
                    "next": d.get("summary", {}).get("next")})
    return {"results": out, "imported": sum(1 for r in out if "result_id" in r), "failed": sum(1 for r in out if "error" in r),
            "note": "Each order is saved as its own result. Nothing was submitted to any store."}


def h_rematch(ctx: Context, payload: dict) -> dict:
    return rematch(ctx.kit, ctx.workspace_id, only_incomplete=not payload.get("all"))


# ------------------------------------------------------------------ rematch after an outage or a new policy version
def _left_alone(b: dict, only_incomplete: bool, policy_change: dict | None, directory: list) -> bool:
    """Whether a saved order is skipped: it is complete, or the changed rules are another store's."""
    if only_incomplete and b.get("status") != "incomplete" and not b.get("needs_rematch"):
        return True
    if policy_change and b["order"].get("merchant_id") != policy_change.get("merchant_id"):
        if b["order"].get("merchant_id") in {d["merchant_id"] for d in directory}:
            return True
        probe = json.loads(json.dumps(b["order"]))
        _match_again(probe, directory)
        if probe.get("merchant_id") != policy_change.get("merchant_id"):
            return True
    return False


def _changed_items(old_dec: dict, items: list) -> list:
    """The items whose decision differs from the saved one, field by field."""
    changed = []
    for i in items:
        o = old_dec.get(i["line_key"]) or {}
        diff = {k: {"before": o.get(k), "after": i.get(k)} for k in ("status", "final_action", "last_date", "certainty", "policy_version")
                if o.get(k) != i.get(k)}
        if diff:
            changed.append({"line_key": i["line_key"], "title": i["title"], "fields": diff})
    return changed


def _note_no_change(kit: Toolkit, workspace_id: str, okey: str, policy_change: dict, why: str) -> None:
    """Record on the saved order that changed rules were reviewed and changed nothing for it."""
    def _note(conn: sqlite3.Connection, _res: Result | None = None, okey: str = okey, why: str = why) -> None:
        r2 = conn.execute("SELECT body_json FROM records WHERE workspace_id=? AND product=? AND kind='order' AND dedup_key=?",
                          (workspace_id, PRODUCT_NAME, okey)).fetchone()
        bb = json.loads(r2["body_json"])
        bb.setdefault("reviews", []).append({"version": policy_change.get("version"), "outcome": "no change", "reason": why, "at": now_iso()})
        conn.execute("UPDATE records SET body_json=?, updated_at=? WHERE workspace_id=? AND product=? AND kind='order' AND dedup_key=?",
                     (json.dumps(bb, sort_keys=True), now_iso(), workspace_id, PRODUCT_NAME, okey))
    with kit.db.tx() as c:
        _note(c)


def _clear_rematch(workspace_id: str, okey: str, changed: list, res: Result, reason: str,
                   policy_change: dict | None) -> Callable[[sqlite3.Connection, Result], None]:
    """The write that follows a rematched result: the order no longer waits for a rematch, an item with no date keeps
    no reminder, and a review of changed rules is noted."""
    def _clear(conn: sqlite3.Connection, r: Result, okey: str = okey, changed: list = changed, res: Result = res) -> None:
        r2 = conn.execute("SELECT body_json FROM records WHERE workspace_id=? AND product=? AND kind='order' AND dedup_key=?",
                          (workspace_id, PRODUCT_NAME, okey)).fetchone()
        bb = json.loads(r2["body_json"])
        bb["needs_rematch"] = False
        gone = {i["line_key"] for i in res.data["items"] if not i.get("reminder_plan")}
        _revoke_order(conn, workspace_id, okey, reason, gone)      # an item with no date keeps no reminder
        if policy_change is not None:
            bb.setdefault("reviews", []).append({"version": policy_change.get("version"), "outcome": "changed" if changed else "rematched",
                                                 "reason": res.data["policy_change"]["reason"], "result_id": r.result_id, "at": now_iso()})
        conn.execute("UPDATE records SET body_json=?, updated_at=? WHERE workspace_id=? AND product=? AND kind='order' AND dedup_key=?",
                     (json.dumps(bb, sort_keys=True), now_iso(), workspace_id, PRODUCT_NAME, okey))
    return _clear


def _policy_change_reason(b: dict, policy_change: dict, reason: str) -> str:
    """Why changed rules do or do not apply to this order."""
    od = b["order"].get("order_date")
    eff = policy_change.get("effective_from")
    return (f"ordered {od}, before your rules from {eff}: the rules in force on the order date still apply" if od and eff and od < eff
            else f"{reason}; they apply to this order")


def _rematch_one(kit: Toolkit, workspace_id: str, rec: dict, reason: str, policy_change: dict | None) -> dict:
    """Resolve one saved order again and say what changed."""
    session = {"workspace_id": workspace_id}
    ep = next(e for e in PRODUCT.endpoints if e.path == "/returns/resolve")
    b = rec["body"]
    ctx = Context(kit, session, PRODUCT, ep)
    last = b.get("last_result_id")
    ctx.supersedes = last
    payload = {"order_key": rec["dedup_key"], "remind": bool((b.get("settings") or {}).get("remind")), "_trigger": reason}
    res = resolve_core(ctx, payload)
    changed = _changed_items(b.get("decisions") or {}, res.data["items"])
    okey_now = res.data["order_key"]
    if policy_change is not None:
        why = _policy_change_reason(b, policy_change, reason)
        res.data["policy_change"] = {**policy_change, "items": changed, "reason": why}
        if not changed and b.get("status") != "incomplete" and okey_now == rec["dedup_key"] and last and not policy_change.get("edited"):
            _note_no_change(kit, workspace_id, rec["dedup_key"], policy_change, why)
            return {"order_key": rec["dedup_key"], "result_id": None, "changed": [], "reason": why}
    res.data["rematch"] = {"reason": reason, "replaces": last, "changed": changed}
    if last:
        ctx.after(lambda conn, r, last=last: conn.execute("UPDATE results SET stale=1, stale_reason=? WHERE result_id=? AND stale=0",
                                                          (f"{reason}; replaced by {r.result_id}", last)))
    ctx._after.append(_clear_rematch(workspace_id, okey_now, changed, res, reason, policy_change))
    if policy_change is not None and changed and last:
        ctx.todo(f"rbpolicy:{okey_now}:{policy_change.get('version')}", f"{res.data['order'].get('merchant_name') or 'Store'}: return rules changed",
                 res.data["policy_change"]["reason"], "See what changed", order_link(okey_now), "today")
    body = kit._persist(ctx, PRODUCT, ep, payload, res)
    return {"order_key": okey_now, "was": rec["dedup_key"], "result_id": body["result_id"], "status": body["status"], "changed": changed}


def rematch(kit: Toolkit, workspace_id: str, only_incomplete: bool = True, reason: str = "your stores' rules can be read again",
            policy_change: dict | None = None) -> dict:
    """Re-resolve saved orders of one workspace. Exactly one live reminder per item remains (dedup keys)."""
    session = {"workspace_id": workspace_id}
    ep = next(e for e in PRODUCT.endpoints if e.path == "/returns/resolve")
    try:
        directory = parse.directory_from_index(policies.index_for(kit, workspace_id))
    except policies.PolicyServiceDown as exc:
        return {"workspace_id": workspace_id, "rematched": [], "skipped": str(exc)}
    done = []
    ctx0 = Context(kit, session, PRODUCT, ep)
    for rec in ctx0.records("order"):
        if _left_alone(rec["body"], only_incomplete, policy_change, directory):
            continue
        done.append(_rematch_one(kit, workspace_id, rec, reason, policy_change))
    return {"workspace_id": workspace_id, "rematched": done}


def on_source_restored(db: Database, ev: dict) -> None:
    """Outbox handler for "source.restored" with payload {source: "store_rules"} (core.controls.switch_on emits it when
    the switch `source:store_rules` goes back on): rematch incomplete orders."""
    src = str((ev.get("payload") or {}).get("source") or "")
    if src.split(":", 1)[-1] != policies.SOURCE:
        return
    kit = policies.kit_for(db)
    if kit is None:
        return
    rows = db.query("SELECT DISTINCT workspace_id FROM records WHERE product=? AND kind='order' AND state='current'", (PRODUCT_NAME,))
    for r in rows:
        rematch(kit, r["workspace_id"], only_incomplete=True)


def setup(kit: Toolkit) -> None:
    policies.register(kit)


PRODUCT = Product(
    name=PRODUCT_NAME,
    title="Return By",
    rule_version=RULE_VERSION,
    endpoints=[
        Endpoint("POST", "/returns/resolve", h_resolve, "resolve_returns",
                 public_doc="item lines, time events, policy version -> final action, date and certainty per item"),
        Endpoint("POST", "/returns/import", h_import, "import_order", public_doc="read an order (pasted text or .eml) for confirmation"),
        Endpoint("POST", "/returns/reminders", h_reminders, "set_return_reminders",
                 public_doc="turn return reminders on or off and choose days ahead"),
        Endpoint("POST", "/returns/refund", h_refund, "track_refund", required=("line_key", "stage"),
                 public_doc="track a return and its refund per item"),
        Endpoint("POST", "/returns/evidence", h_evidence, "add_return_evidence",
                 public_doc="add the words of a receipt or seller note to a saved order"),
        Endpoint("POST", "/returns/share", h_share, "share_return_list", returns_result=False, required=("result_id",),
                 public_doc="a redacted return list to share"),
        Endpoint("POST", "/returns/batch", h_batch, "import_orders_batch", returns_result=False,
                 required=("sources",), public_doc="import several orders at once (batch import)"),
        Endpoint("GET", "/returns/orders", h_orders, "list_return_orders", returns_result=False,
                 public_doc="saved orders, refunds and live reminders"),
        Endpoint("POST", "/returns/orders/delete", h_order_delete, "delete_return_order", returns_result=False,
                 public_doc="delete a saved order and everything made from it"),
        Endpoint("GET", "/returns/stores", stores.h_list, "list_store_rules", returns_result=False,
                 public_doc="the stores whose return rules you entered"),
        Endpoint("POST", "/returns/stores", stores.h_save, "save_store_rules", returns_result=False, required=("store",),
                 public_doc="add or change a store's return rules (pasted policy text, typed values, or both)"),
        Endpoint("POST", "/returns/stores/delete", stores.h_delete, "delete_store_rules", returns_result=False, required=("rule_id",),
                 public_doc="delete a store's rules and every date worked out from them"),
        Endpoint("GET", "/returns/data/export", stores.h_export, "export_return_data", returns_result=False,
                 public_doc="your stores and orders as one JSON document"),
        Endpoint("POST", "/returns/data/import", stores.h_import, "import_return_data", returns_result=False, required=("data",),
                 public_doc="add stores and orders from such a JSON document"),
        Endpoint("POST", "/returns/rematch", h_rematch, "rematch_returns", returns_result=False,
                 public_doc="check saved orders again"),
    ],
    setup=setup,
    on_superseded=on_superseded,
    event_handlers={"source.restored": [("returnby.rematch_on_restore", on_source_restored)]},
)