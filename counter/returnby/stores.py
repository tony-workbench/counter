"""The buyer's stores and their return rules: add, change, delete, and a JSON file of everything entered.

Each set of rules is one record of kind "store_rules" in the buyer's workspace. A store can have several sets with
different start dates; the one in force on the order date is used. Saving rules checks the saved orders of that store
again (and orders that had no match yet); deleting rules deletes every result, date and reminder made from them.
"""
from __future__ import annotations

import json
from types import ModuleType

from ..core.envelope import Result
from ..core.ids import new_id, now_iso
from ..core.kit import Context, InputError
from . import parse, policies, rules

FORMAT = "return-by/1"
MAX_STORES = 200
MAX_IMPORT = 200
ORDER_FIELDS = ("order_number", "order_date", "region", "channel", "time_zone", "membership", "ship_to_state")
ITEM_FIELDS = ("title", "qty", "category", "price", "seller", "seller_name", "final_sale", "custom", "opened", "delivered_on", "expected_on", "package")


def _key(rec: dict) -> str:
    scope = ",".join(rec.get("channel_scope") or [])
    return f"{rec['merchant_id']}:{rec.get('region', 'US')}:{rec.get('effective_from') or 'undated'}" + \
        ("" if scope == ",".join(rules.SCOPE) else f":{scope}")


def public(row: dict) -> dict:
    b = row["body"]
    rec = b["record"]
    return {"rule_id": row["record_id"], "merchant_id": rec["merchant_id"], "store": rec["merchant_name"], "website": rec.get("source_url") or "",
            "effective_from": rec.get("effective_from") or None, "effective_to": rec.get("effective_to"), "version": rec["version"],
            "rules": rules.summary(rec), "notes": b.get("notes", []), "entry": b.get("entry") or rules.entry_of(rec),
            "imported": b.get("entry") is None}


def h_list(ctx: Context, payload: dict) -> dict:
    rows = sorted((public(r) for r in ctx.records(policies.KIND)), key=lambda x: (x["store"].lower(), x["effective_from"] or ""))
    return {"stores": rows}


def _row(ctx: Context, rule_id: str) -> dict:
    row = next((r for r in ctx.records(policies.KIND) if r["record_id"] == rule_id), None)
    if row is None:
        raise InputError("no such store rules in this workspace")
    return row


def put(ctx: Context, made: dict, row: dict | None = None) -> tuple[dict, dict | None]:
    """Store one set of rules; the same store and start date again replaces the earlier one. Returns (row, replaced)."""
    rec = made["record"]
    rows = ctx.records(policies.KIND)
    named = next((r["body"]["record"]["merchant_id"] for r in rows if (row is None or r["record_id"] != row["record_id"])
                  and rules.norm_name(r["body"]["record"]["merchant_name"]) == rules.norm_name(rec["merchant_name"])), None)
    if named and named != rec["merchant_id"]:        # one name is one store, whichever way its rules came in
        rec["merchant_id"] = named
    key = _key(rec)
    same = next((r for r in rows if r["dedup_key"] == key), None)
    if row is not None and same is not None and same["record_id"] != row["record_id"]:
        raise InputError(f"you already have rules for {rec['merchant_name']} with that start date: change those instead")
    old = row or same
    if old is None and len(rows) >= MAX_STORES:
        raise InputError(f"at most {MAX_STORES} sets of rules; delete one first")
    if old is not None and made.get("entry") is not None:
        n = int(old["body"].get("edits", 0)) + 1
        base = rec["version"]
        rec["version"] = f"{base}-edit-{n}"          # a changed rule never carries the old version's name
        for f in rec["fields"].values():
            for e in f["evidence"]:
                e["version"] = rec["version"]
    else:
        n = 0
    body = json.dumps({"entry": made.get("entry"), "record": rec, "notes": made.get("notes", []), "edits": n}, sort_keys=True)
    with ctx.db.tx() as c:
        if old is not None:
            rid = old["record_id"]
            c.execute("UPDATE records SET body_json=?, dedup_key=?, version=version+1, updated_at=?, state='current' WHERE record_id=? AND workspace_id=?",
                      (body, key, now_iso(), rid, ctx.workspace_id))
        else:
            rid = new_id("rule")
            c.execute("INSERT INTO records VALUES (?,?,?,?,?,1,'current',?,?,?)",
                      (rid, ctx.workspace_id, ctx.product.name, policies.KIND, body, now_iso(), now_iso(), key))
    return _row(ctx, rid), old


def _recheck(ctx: Context, rec: dict, edited: bool) -> list:
    from . import service
    out = service.rematch(ctx.kit, ctx.workspace_id, only_incomplete=False, reason=f"you {'changed' if edited else 'added'} the rules for {rec['merchant_name']}",
                          policy_change={"merchant_id": rec["merchant_id"], "version": rec["version"], "effective_from": rec.get("effective_from") or None, "edited": edited})
    return out["rematched"]


def h_save(ctx: Context, payload: dict) -> dict:
    """Add a store's rules, or change them when `rule_id` is sent."""
    row = _row(ctx, payload["rule_id"]) if payload.get("rule_id") else None
    try:
        made = rules.build(payload, now_iso())
    except rules.RuleProblem as exc:
        raise InputError(str(exc)) from exc
    new, old = put(ctx, made, row)
    rec = new["body"]["record"]
    moved = old is not None and old["body"]["record"]["merchant_id"] != rec["merchant_id"]
    if moved:                                        # the store got another name: orders matched to the old name start over
        _let_go(ctx, old["body"]["record"], keep_rule=True)
    return {"saved": public(new), "replaced": old is not None, "orders_checked": _recheck(ctx, rec, old is not None)}


def _let_go(ctx: Context, rec: dict, keep_rule: bool = False, rule_id: str | None = None) -> int:
    """Delete every result, date and reminder that used these rules, then work the orders out again without them."""
    from . import service
    ws, mid = ctx.workspace_id, rec["merchant_id"]
    left = any(r["body"]["record"]["merchant_id"] == mid and r["record_id"] != rule_id for r in ctx.records(policies.KIND)) and not keep_rule
    orders = [r for r in ctx.records("order") if r["body"]["order"].get("merchant_id") == mid]
    ids = []
    for r in ctx.db.query("SELECT result_id, body_json FROM results WHERE workspace_id=? AND product=?", (ws, ctx.product.name)):
        d = json.loads(r["body_json"])
        used = [list(s) for s in d.get("sources") or []]
        if [f"{policies.SOURCE}:{mid}", rec["version"]] in used or \
                (not left and ((d.get("data") or {}).get("order") or {}).get("merchant_id") == mid):
            ids.append(r["result_id"])
    for r in orders:
        ids += [x for x in service.order_results(ctx.db, ws, [r["dedup_key"], *r["body"].get("past_keys", [])]) if x not in ids]
    with ctx.db.tx() as c:
        for r in orders:
            b, key = r["body"], r["dedup_key"]
            b.update(decisions={}, last_result_id=None, reviews=[], status=None, needs_rematch=True, past_keys=[])
            o = b["order"]
            if not left:
                o.update(merchant_id=None, merchant_name=o.get("store_seen"), merchant_how=None)
                new = service.order_key(o)
                taken = c.execute("SELECT 1 FROM records WHERE workspace_id=? AND product=? AND kind='order' AND dedup_key=?",
                                  (ws, ctx.product.name, new)).fetchone()
                if taken and new != key:                 # another store's order with the same number: keep both
                    o["order_number"] = o.get("order_number")
                    new = f"{new}-{r['record_id'][-6:]}"
                service.move_order(c, ws, key, new) if new != key else None
            c.execute("UPDATE records SET body_json=? WHERE record_id=?", (json.dumps(b, sort_keys=True, default=str), r["record_id"]))
    ctx.kit.lifecycle.purge_items(ws, result_ids=ids, record_ids=[rule_id] if rule_id else [], refs=[rule_id] if rule_id else [], drop_reminders=True)
    service.rematch(ctx.kit, ws, only_incomplete=True, reason=f"the rules for {'this store' if not left else rec['merchant_name']} were deleted")
    return len(ids)


def h_delete(ctx: Context, payload: dict) -> dict:
    row = _row(ctx, payload["rule_id"])
    n = _let_go(ctx, row["body"]["record"], rule_id=row["record_id"])
    return {"deleted": row["record_id"], "results_deleted": n}


# ------------------------------------------------------------------ one JSON document with everything entered
def h_export(ctx: Context, payload: dict) -> dict:
    out = {"format": FORMAT, "stores": [], "orders": []}
    for r in ctx.records(policies.KIND):
        b = r["body"]
        out["stores"].append(b["entry"] if b.get("entry") else {"record": b["record"]})
    for r in ctx.records("order"):
        o = r["body"]["order"]
        texts = [{"kind": i["kind"], "text": i["text"]} for i in (o.get("_sources") or {}).values() if i["kind"] in ("paste", "eml")]
        notes = [t["text"] for t in o.get("order_terms") or [] if (o.get("_sources") or {}).get(t.get("source"), {}).get("kind") in ("seller_note", "receipt")]
        entry = {"store": o.get("merchant_name") or o.get("store_seen"), **{k: o[k] for k in ORDER_FIELDS if o.get(k)},
                 "items": [{k: it[k] for k in ITEM_FIELDS if it.get(k) not in (None, "", False)} for it in o.get("items", [])]}
        out["orders"].append({**entry, **({"texts": texts} if texts else {}), **({"notes": notes} if notes else {})})
    return out


def h_import(ctx: Context, payload: dict) -> dict:
    """Add stores and orders from a JSON document: the same form h_export writes. A store may also be a full store-rule
    record (core/policy_schema.py, record_problems), the form Return By builds: {"record": {...}} or {"records": [...]}."""
    data = payload.get("data")
    if not isinstance(data, dict) or not any(isinstance(data.get(k), list) for k in ("stores", "orders", "records")):
        raise InputError('the file needs "stores" or "orders": a list of what you entered')
    stores_in = [s for s in data.get("stores") or []] + [{"record": r} for r in data.get("records") or []]
    orders_in = list(data.get("orders") or [])
    if len(stores_in) > MAX_IMPORT or len(orders_in) > MAX_IMPORT:
        raise InputError(f"at most {MAX_IMPORT} stores and {MAX_IMPORT} orders in one file")
    added, problems, changed, results = [], [], [], []
    for n, s in enumerate(stores_in, 1):
        try:
            if isinstance(s, dict) and isinstance(s.get("record"), dict):
                made = {"record": rules.check_record(s["record"]), "entry": None, "notes": []}
            else:
                made = rules.build(s, now_iso())
            row, old = put(ctx, made)
        except (rules.RuleProblem, InputError, TypeError, AttributeError) as exc:
            problems.append({"what": f"store {n}", "problem": str(exc)})
            continue
        added.append(row["body"]["record"]["merchant_name"])
        changed.append((row["body"]["record"], old is not None))
    for rec, edited in changed:
        _recheck(ctx, rec, edited)
    for n, o in enumerate(orders_in, 1):
        try:
            results += _import_order(ctx, o)
        except (InputError, ValueError, TypeError, AttributeError) as exc:
            problems.append({"what": f"order {n}", "problem": str(exc)})
    return {"stores_added": added, "orders_added": results, "problems": problems}


def _import_order(ctx: Context, o: dict) -> list:
    """One order of the file. Its original texts are read again, then the values in the file that differ are applied."""
    from . import service
    if not isinstance(o, dict):
        raise InputError("an order must be an object")
    directory = parse.directory_from_index(policies.index_for(ctx.kit, ctx.workspace_id))
    said = rules.norm_name(o.get("store"))
    mid = next((d["merchant_id"] for d in directory if said and rules.norm_name(d["merchant_name"]) == said), None)
    texts = [t for t in o.get("texts") or [] if isinstance(t, dict)]
    sends = [{"source": {"kind": t.get("kind") or "paste", "text": t.get("text")}} for t in texts] or \
        [{"order": {k: o.get(k) for k in ("store", *ORDER_FIELDS, "items")}}]
    out = []
    for i, send in enumerate(sends):
        if i == len(sends) - 1:
            send["terms"] = [str(t) for t in o.get("notes") or []]
            if texts:
                ov = {k: o[k] for k in ("order_number", "order_date", "region", "channel", "time_zone", "membership") if o.get(k)}
                ov["items"] = {}
                seen: dict = {}
                for it in o.get("items") or []:
                    base = parse.slug(it.get("title"))
                    seen[base] = seen.get(base, 0) + 1
                    ov["items"][base if seen[base] == 1 else f"{base}-{seen[base]}"] = \
                        {k: it[k] for k in ("delivered_on", "category", "final_sale", "seller", "opened", "custom", "expected_on") if it.get(k)}
                send["overrides"] = ov
            if mid and texts:
                send["overrides"]["merchant_id"] = mid
        out.append(_resolve(ctx, service, send))
    return out[-1:]


def _resolve(ctx: Context, service: ModuleType, payload: dict) -> dict:
    ep = next(e for e in ctx.product.endpoints if e.path == "/returns/resolve")
    session = {"workspace_id": ctx.workspace_id}
    c = Context(ctx.kit, session, ctx.product, ep)
    res = service.resolve_core(c, payload)
    assert isinstance(res, Result)
    body = ctx.kit._persist(c, ctx.product, ep, payload, res)
    return {"order_key": body["data"].get("order_key"), "result_id": body["result_id"], "status": body["status"]}
