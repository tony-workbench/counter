"""Saved items, alert choices, results to delete and remedy tracking.

- The user picks which labels to save and which alerts to get; an empty alert list unsubscribes.
- When a notice is added or changed in the workspace, every saved item that asked for it is compared with it. A match or
  an open question becomes an alert and a to-do. Other workspaces are never read.
- The same notice version never makes a second alert for the same item.
- openFDA enforcement records are background only: they raise no alert and are never tracked as a recall lifecycle.
- Deleting an item or a result deletes everything derived from it: the check results, their evidence, alerts and to-dos.
- Recall to-dos use their own keys (recallcheck:...), so finishing a recall remedy never closes another tool's to-do.
"""
from __future__ import annotations

import json
import sqlite3
from typing import Any, Optional

from ..core import reminders
from ..core.db import RECORD_COLUMNS, Database
from ..core.ids import new_id, now_iso
from ..core.kit import Context, InputError
from . import engine, notices, sources

ALERT_TYPES = ("new_notice", "notice_update")
ACTION_ALERT = {"new": "new_notice", "update": "notice_update"}
REMEDY_STATES = ("following", "done")
MAX_LABELS = 500


def _alerts(value: Any) -> list:
    if value is None:
        raise InputError("pick the alerts you want: any of new_notice, notice_update (an empty list means none)")
    if not isinstance(value, list) or any(a not in ALERT_TYPES for a in value):
        raise InputError("alerts must be a list of: " + ", ".join(ALERT_TYPES))
    return sorted(set(value))


def _label(identifiers: Any) -> tuple:
    """(values, meta) of a label; anything but an object is refused as bad input."""
    if identifiers is None:
        identifiers = {}
    if not isinstance(identifiers, dict):
        raise InputError("identifiers must be an object such as {\"model\": \"...\", \"lot\": \"...\"}")
    return engine.normalize_label(identifiers)


def _item(ctx: Context, item_id: Any) -> dict:
    if not isinstance(item_id, str):
        raise InputError("item_id must be the id of a saved item")
    row = ctx.db.one(f"SELECT {RECORD_COLUMNS} FROM records WHERE record_id=? AND workspace_id=? AND product='recallcheck' AND kind='item' AND state='current'",
                     (item_id, ctx.workspace_id))
    if row is None:
        raise PermissionError("no such saved item in this workspace")
    return {**dict(row), "body": json.loads(row["body_json"])}


def _write_body(conn: sqlite3.Connection, record_id: str, body: dict) -> None:
    conn.execute("UPDATE records SET body_json=?, version=version+1, updated_at=? WHERE record_id=?",
                 (json.dumps(body, sort_keys=True, default=str), now_iso(), record_id))


def save_item(ctx: Context, payload: dict) -> dict:
    category = str(payload.get("category", ""))
    if category not in engine.CATEGORIES:
        raise InputError("category must be one of " + ", ".join(engine.CATEGORIES))
    values, meta = _label(payload.get("identifiers"))
    if not values:
        raise InputError("an item needs at least one identifier")
    body = {"category": category, "identifiers": values, "meta": meta, "nickname": str(payload.get("nickname") or values.get("model", "item"))[:80],
            "alerts": _alerts(payload.get("alerts")),
            "from_result": payload.get("result_id"), "history": []}
    with ctx.db.tx() as conn:
        rid, _ = ctx.save_record(conn, "item", body)
    return {"item_id": rid, "saved": True, "alerts": body["alerts"], "nickname": body["nickname"]}


def list_items(ctx: Context, payload: dict) -> dict:
    items = []
    for r in ctx.records("item"):
        alerts = [a["body"] for a in ctx.records("alert") if a["body"].get("item_id") == r["record_id"]]
        items.append({"item_id": r["record_id"], "version": r["version"], **r["body"], "alert_history": alerts})
    return {"items": items}


def export_items(ctx: Context) -> list:
    """The saved labels for the user's own file."""
    return [{"category": b["category"], "identifiers": b["identifiers"], "nickname": b["nickname"], "alerts": b["alerts"]}
            for b in (r["body"] for r in ctx.records("item"))]


def import_items(ctx: Context, labels: Any) -> dict:
    """Saved labels from the user's own file. A label that is already here is left alone; one that cannot be read is skipped."""
    if not isinstance(labels, list) or len(labels) > MAX_LABELS:
        raise InputError(f"saved_labels must be a list of at most {MAX_LABELS} labels")
    have, added, skipped = [(r["body"]["category"], r["body"]["identifiers"]) for r in ctx.records("item")], 0, []
    for i, x in enumerate(labels, 1):
        try:
            if not isinstance(x, dict):
                raise InputError("a saved label must be an object")
            key = (x.get("category"), _label(x.get("identifiers"))[0])
            if key in have:
                continue
            save_item(ctx, {k: x.get(k) for k in ("category", "identifiers", "nickname")} | {"alerts": x.get("alerts") or []})
            have.append(key)
            added += 1
        except InputError as exc:
            skipped.append({"label": i, "reason": str(exc)})
    return {"added": added, "skipped": skipped}


def correct_item(ctx: Context, payload: dict) -> dict:
    it = _item(ctx, payload["item_id"])
    values, meta = _label(payload.get("identifiers"))
    body = it["body"]
    before = dict(body["identifiers"])
    body["identifiers"].update(values)
    body["meta"].update(meta)
    body["history"].append({"at": now_iso(), "before": before, "after": dict(body["identifiers"]), "reason": payload.get("reason", "user correction")})
    with ctx.db.tx() as conn:
        _write_body(conn, it["record_id"], body)
    return {"item_id": it["record_id"], "identifiers": body["identifiers"], "changes": [
        {"field": k, "before": before.get(k), "after": v} for k, v in values.items() if before.get(k) != v]}


def set_alerts(ctx: Context, payload: dict) -> dict:
    it = _item(ctx, payload["item_id"])
    body = it["body"]
    body["alerts"] = _alerts(payload.get("alerts"))
    with ctx.db.tx() as conn:
        _write_body(conn, it["record_id"], body)
    return {"item_id": it["record_id"], "alerts": body["alerts"], "subscribed": bool(body["alerts"])}


def _chain(db: Database, workspace_id: str, result_id: str) -> list:
    """A result with every version it replaced or was replaced by."""
    links = {r["result_id"]: r["supersedes"] for r in db.query(
        "SELECT result_id, supersedes FROM results WHERE workspace_id=? AND product='recallcheck'", (workspace_id,))}
    if result_id not in links:
        return []
    out, grew = {result_id}, True
    while grew:
        more = {old for new, old in links.items() if new in out and old in links} | {new for new, old in links.items() if old in out}
        grew = not more <= out
        out |= more
    return sorted(out)


def _forget_results(ctx: Context, result_ids: list) -> None:
    """Saved items keep their label but no longer point at a deleted result."""
    with ctx.db.tx() as conn:
        for it in ctx.records("item"):
            if it["body"].get("from_result") in result_ids:
                _write_body(conn, it["record_id"], {**it["body"], "from_result": None})


def delete_item(ctx: Context, payload: dict) -> dict:
    it = _item(ctx, payload["item_id"])
    rid = it["record_id"]
    alert_ids = [a["record_id"] for a in ctx.records("alert") if a["body"].get("item_id") == rid]
    results = set(_chain(ctx.db, ctx.workspace_id, it["body"].get("from_result") or ""))
    for r in ctx.db.query("SELECT result_id, body_json FROM results WHERE workspace_id=? AND product='recallcheck'", (ctx.workspace_id,)):
        if json.loads(r["body_json"]).get("data", {}).get("item_key") == rid:
            results |= set(_chain(ctx.db, ctx.workspace_id, r["result_id"]))
    gone = ctx.kit.lifecycle.purge_items(ctx.workspace_id, result_ids=sorted(results), record_ids=[rid] + alert_ids, refs=[rid],
                                         drop_reminders=True)
    _forget_results(ctx, gone["results"])
    return {"item_id": rid, "deleted": True, "records": gone["records"], "results": gone["results"]}


def delete_result(ctx: Context, payload: dict) -> dict:
    """POST /recalls/results/delete: a check and its earlier versions, with their evidence and to-dos."""
    ids = _chain(ctx.db, ctx.workspace_id, str(payload["result_id"]))
    if not ids:
        raise PermissionError("no such result in this workspace")
    ctx.kit.lifecycle.purge_items(ctx.workspace_id, result_ids=ids, drop_reminders=True)
    _forget_results(ctx, ids)
    return {"deleted": True, "results": ids}


def background_notice(ctx: Context, notice_number: str, source: str | None = None) -> bool:
    """True when the notice is an openFDA enforcement record (background only): named by its source, found among this
    workspace's checked candidates, or among its notices."""
    if source:
        if source not in sources.REGISTRY:
            raise InputError("unknown source")
        return sources.REGISTRY[source]["role"] == "background"
    for row in ctx.db.query("SELECT body_json FROM results WHERE workspace_id=? AND product='recallcheck'", (ctx.workspace_id,)):
        for c in json.loads(row["body_json"]).get("data", {}).get("candidates", []):
            if c.get("notice_number") == notice_number:
                return c.get("kind") in engine.BACKGROUND_KINDS
    return any(sources.REGISTRY[r["body"]["source"]]["role"] == "background" and notices.to_notice(r["body"])["notice_number"] == notice_number
               for r in notices.rows(ctx))


def _result_for(ctx: Context, notice_number: str, item_key: str) -> Optional[str]:
    """The newest current result of this workspace that matched the notice for this item (so the to-do carries a
    result id, which is what the result link uses)."""
    for row in ctx.db.query("SELECT result_id, body_json FROM results WHERE workspace_id=? AND product='recallcheck' AND stale=0 "
                            "ORDER BY checked_at DESC, result_id DESC", (ctx.workspace_id,)):
        data = json.loads(row["body_json"]).get("data", {})
        if data.get("item_key") == item_key and notice_number in data.get("matched_notice_numbers", []):
            return row["result_id"]
    return None


def track_remedy(ctx: Context, payload: dict) -> dict:
    state = payload.get("state")
    if state not in REMEDY_STATES:
        raise InputError("state must be following or done")
    if background_notice(ctx, str(payload["notice_number"]), payload.get("source")):
        raise InputError("FDA enforcement records are background only and are not tracked as a recall lifecycle; "
                         "confirm the recall and what to do on FDA's official recall page")
    key = f"recallcheck:remedy:{payload['notice_number']}:{payload['item_key']}"
    link = notices._link(payload.get("link"), strict=False)     # an http(s) address, or nothing: this becomes the to-do's link to click
    rid = _result_for(ctx, str(payload["notice_number"]), str(payload["item_key"]))
    with ctx.db.tx() as conn:
        reminders.upsert_todo(conn, ctx.workspace_id, "recallcheck", key, "Recall: follow the official remedy",
                              "Remedy done (as you reported)" if state == "done" else "Following the official remedy",
                              "View notice", link or (f"/recallcheck/?result={rid}" if rid else "/recallcheck/"),
                              "handled" if state == "done" else "today", rid)
    return {"todo": key, "state": "handled" if state == "done" else "today",
            "note": "Only this recall to-do changed; merchant returns and other products' to-dos are separate."}


# ---------------------------------------------------------------- a new or changed notice meets the saved items

def fan_out(ctx: Context, notice_id: str, body: dict, action: str) -> int:
    """Compare one notice that was just added ("new") or changed ("update") with this workspace's saved items.
    Returns how many alerts it made."""
    source = body["source"]
    if sources.REGISTRY[source]["role"] == "background":
        return 0
    notice, made = notices.to_notice(body), 0
    done = {a["dedup_key"] for a in ctx.records("alert")}
    with ctx.db.tx() as conn:
        for it in ctx.records("item"):
            item, item_id = it["body"], it["record_id"]
            plan = engine.CATEGORIES[item["category"]]
            if ACTION_ALERT[action] not in item.get("alerts", []) or source not in plan["sources"] or notice["kind"] != plan["kind"]:
                continue
            cand = notices.settle(engine.match(item["identifiers"], notice, item["category"]), notice)
            if cand["verdict"] == "differs":
                continue
            dedup = f"{item_id}|{notice['notice_number']}|{notice['digest']}|{action}"
            if dedup in done:
                continue
            alert = {"item_id": item_id, "notice_id": notice_id, "notice_number": notice["notice_number"], "version": notice["version"],
                     "action": action, "verdict": cand["verdict"], "source": source, "title": notice["title"], "at": now_iso()}
            conn.execute("INSERT INTO records VALUES (?,?,?,?,?,1,'current',?,?,?)",
                         (new_id("rec"), ctx.workspace_id, "recallcheck", "alert", json.dumps(alert, sort_keys=True), now_iso(), now_iso(), dedup))
            detail = (f"{notice['notice_number']} ({'new' if action == 'new' else 'changed'}): "
                      f"{'meets every listed condition' if cand['verdict'] == 'matches' else 'possibly related, more needed'}")
            reminders.upsert_todo(conn, ctx.workspace_id, "recallcheck", f"recallcheck:alert:{notice['notice_number']}:{item_id}",
                                  f"Recall alert: {item.get('nickname', 'item')}", detail, "Check this label", f"/recallcheck/?item={item_id}",
                                  "today", None)
            made += 1
    return made
