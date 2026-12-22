"""Store Policy Book service: a buyer's own book of store return, price-match and warranty policies.

The book starts empty. The buyer adds a store (name, policy link, pasted policy text, effective date, channel):
  POST /policies/read    proposes values with the exact sentences they come from; nothing is saved
  POST /policies/save    saves one version: the values from the text plus the buyer's own ("entered by you")
  GET  /policies         the version in force for a store, date and channel
Around them: stores, one version, versions, diff, search, export, import, schema.org, warranty, validate, affected orders, the
seller's own note for one order, and delete. Everything stays in the caller's workspace; no account is needed.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import date
from typing import Any, Callable

from counter.core import ledger
from counter.core.envelope import Evidence, Missing, Result, verify_quote
from counter.core.ids import now, now_iso
from counter.core.kit import Conflict, Context, Endpoint, InputError, Product
from counter.core.policy_schema import CHANNELS, FIELD_GROUPS

from . import engine, pipeline, store
from .pipeline import RULE_VERSION

SELLERS = ("first_party", "third_party")
FORMAT = "store-policy-book/1"
MAX_IMPORT = 500
ADD_ASK = "Add the store: its name and the text of its policy page"


# ------------------------------------------------------------------------------------------------ helpers
def _date(s: Any) -> str:
    if not s:
        return now().date().isoformat()
    try:
        if not isinstance(s, str) or len(s) != 10:
            raise ValueError
        return date.fromisoformat(s).isoformat()
    except ValueError:
        raise InputError("date must be YYYY-MM-DD") from None


def _store(ctx: Context, query: Any) -> dict:
    found = store.find(ctx.db, ctx.workspace_id, str(query or ""))
    if len(found) == 1:
        return found[0]
    raise InputError("pick one store: " + ", ".join(s["name"] for s in found[:8]) if found else
                     f"{str(query)[:120]} is not in your book yet. {ADD_ASK}")


def _pick(recs: list[dict], version: str, channel: str | None = None) -> dict:
    hits = [r for r in recs if version in (r["version_id"], r["version"]) and (not channel or channel in r["channel_scope"])]
    if not hits:
        raise InputError(f"no version {version}")
    if len(hits) > 1:
        raise InputError(f"more than one version is called {version}: send its version_id or a channel")
    return hits[0]


def _evidence(e: dict) -> Evidence:
    return Evidence.from_dict({k: v for k, v in e.items() if k in ("source", "kind", "quote", "version", "text_range", "permitted_use",
                                                                   "locator", "fetched_at", "note")})


def _summary(r: dict) -> dict:
    return {k: r.get(k) for k in ("version_id", "version", "channel_scope", "effective_from", "effective_to", "effective_from_basis",
                                  "added_at", "source_url")}


def _version_list(records: list[dict]) -> list[dict]:
    """Version rows, each with what changed since the version before it that shares a channel."""
    out = []
    for i, r in enumerate(records):
        prev = next((x for x in reversed(records[:i]) if set(x["channel_scope"]) & set(r["channel_scope"])), None)
        out.append({**_summary(r), "previous_version_id": prev["version_id"] if prev else None,
                    "changed_fields": pipeline.field_diff(prev, r)["changed_fields"] if prev else None})
    return out


def _views(r: dict) -> list[dict]:
    return [engine.field_view(r, g) for g in pipeline.ENTRIES]


def _detail(r: dict) -> dict:
    return {**_summary(r), "merchant_id": r["merchant_id"], "merchant_name": r["merchant_name"], "text": r["snapshot_text"],
            "effective_quote": (r.get("effective_quote") or {}).get("quote"), "text_effective_from": r.get("text_effective_from"),
            "page_last_updated": r.get("page_last_updated"), "text_digest": r["snapshot_digest"], "fields": _views(r)}


# ------------------------------------------------------------------------------------------------ add, edit, delete
def read_text(ctx: Context, p: dict) -> dict[str, Any]:
    """Propose values from the pasted text, with the buyer's own `fields` laid over them. Nothing is saved, no date is guessed."""
    try:
        e = pipeline.clean_entry(p)
        got = pipeline.propose(e["text"], e["url"])
        merged = pipeline.merge_entries(got["fields"], p.get("fields"), p.get("warranty"))
    except ValueError as exc:
        raise InputError(str(exc)) from exc
    rec = {"fields": merged, "warranty": merged["warranty"]}
    eff = got["effective"]
    views = _views(rec)
    return {"name": e["name"], "fields": views, "text_digest": pipeline.digest(e["text"]) if e["text"] else None,
            "effective": {"date": eff.get("effective_from"), "basis": eff.get("basis"), "quote": eff.get("quote"),
                          "page_last_updated": eff.get("page_last_updated")},
            "read": sum(1 for v in views if v["status"] in ("stated", "explicitly_not_offered")),
            "to_fill": [v["group"] for v in views if v["status"] in ("not_entered", "needs_reading", "conflicting", "not_stated")],
            "saved": False, "note": "Nothing is saved yet. Check each value against its sentence, then save."}


def _clash(existing: list[dict], rec: dict, version_id: str | None) -> dict | None:
    """A saved version of the same store that starts on the same day for the same channel (or, without a date, has the same text)."""
    for r in existing:
        if r["merchant_id"] != rec["merchant_id"] or r["version_id"] == version_id or not set(r["channel_scope"]) & set(rec["channel_scope"]):
            continue
        if r["effective_from"] == rec["effective_from"] and (rec["effective_from"] or r["snapshot_digest"] == rec["snapshot_digest"]):
            return r
    return None


def _insert(ctx: Context, conn: sqlite3.Connection, rec: dict) -> str:
    return ctx.save_record(conn, store.KIND, {k: v for k, v in rec.items() if k not in ("version_id", "effective_to")})[0]


def _results_of(ctx: Context, match: Callable[[dict, str], bool]) -> list[str]:
    rows = ctx.db.query("SELECT result_id, body_json FROM results WHERE workspace_id=? AND product=?", (ctx.workspace_id, store.PRODUCT))
    return [r["result_id"] for r in rows if match(json.loads(r["body_json"]), r["body_json"])]


def _outdate(ctx: Context, conn: sqlite3.Connection, merchant_id: str, name: str) -> None:
    """Earlier answers about a store stop being current once its saved policy changes."""
    for rid in _results_of(ctx, lambda b, _: _about(b, merchant_id, [name])):
        conn.execute("UPDATE results SET stale=1, stale_reason=? WHERE result_id=? AND stale=0",
                     ("you changed this store's saved policy; look it up again", rid))


def _about(body: dict, merchant_id: str, names: list[str]) -> bool:
    data = body.get("data") or {}
    asked = pipeline.norm_name(str((data.get("query") or {}).get("merchant") or ""))
    return data.get("merchant_id") == merchant_id or (bool(asked) and asked in [merchant_id, *map(pipeline.norm_name, names)])


def save(ctx: Context, p: dict) -> dict[str, Any]:
    """Save a version. With version_id it replaces that version; a policy text added later is saved as a new version."""
    existing = store.versions(ctx.db, ctx.workspace_id)
    vid = p.get("version_id")
    old = next((r for r in existing if r["version_id"] == vid), None)
    if vid and old is None:
        raise PermissionError("no such version in this workspace")
    try:
        name = pipeline.clean_entry(p)["name"]
        mid = old["merchant_id"] if old else store.merchant_id_for(ctx.db, ctx.workspace_id, name)
        if old and pipeline.norm_name(name) != pipeline.norm_name(old["merchant_name"]):
            if any(r["merchant_id"] != mid and pipeline.norm_name(r["merchant_name"]) == pipeline.norm_name(name) for r in existing):
                raise ValueError(f"you already have a store called {name}")
        rec = pipeline.make_record(p, mid, now_iso())
    except ValueError as exc:
        raise InputError(str(exc)) from exc
    clash = _clash(existing, rec, vid)
    if clash:
        raise Conflict(f"you already saved {rec['merchant_name']}'s policy "
                       + (f"that starts on {rec['effective_from']}" if rec["effective_from"] else "with this same text")
                       + "; edit that version, or give this one another effective date")
    with ctx.db.tx() as c:
        if old:
            c.execute("UPDATE records SET body_json=?, version=version+1, updated_at=? WHERE record_id=? AND workspace_id=?",
                      (json.dumps(rec, sort_keys=True), now_iso(), vid, ctx.workspace_id))
            for r in existing:       # a corrected store name applies to every version of the store
                if r["merchant_id"] == mid and r["version_id"] != vid and r["merchant_name"] != rec["merchant_name"]:
                    body = {k: v for k, v in r.items() if k not in ("version_id", "effective_to")}
                    c.execute("UPDATE records SET body_json=?, updated_at=? WHERE record_id=?",
                              (json.dumps({**body, "merchant_name": rec["merchant_name"]}, sort_keys=True), now_iso(), r["version_id"]))
        else:
            vid = _insert(ctx, c, rec)
        _outdate(ctx, c, mid, rec["merchant_name"])
    saved = store.get(ctx.db, ctx.workspace_id, vid)
    return {"saved": True, "replaced": bool(old), "store_is_new": not any(r["merchant_id"] == mid for r in existing),
            "versions": len([r for r in store.versions(ctx.db, ctx.workspace_id, mid)]), **_detail(saved)}


def delete(ctx: Context, p: dict) -> dict[str, Any]:
    """Delete one version, or a store with all its versions, and everything derived from it."""
    recs = store.versions(ctx.db, ctx.workspace_id)
    if p.get("version_id"):
        gone = [r for r in recs if r["version_id"] == p["version_id"]]
        if not gone:
            raise PermissionError("no such version in this workspace")
    elif p.get("merchant"):
        mid = _store(ctx, p["merchant"])["merchant_id"]
        gone = [r for r in recs if r["merchant_id"] == mid]
    else:
        raise InputError("send version_id, or merchant to delete the whole store")
    ids, mid = [r["version_id"] for r in gone], gone[0]["merchant_id"]
    last = len(gone) == len([r for r in recs if r["merchant_id"] == mid])
    names = [r["merchant_name"] for r in gone]
    results = _results_of(ctx, lambda b, raw: any(i in raw for i in ids) or (last and _about(b, mid, names)))
    digests = {r["snapshot_digest"] for r in gone if r["snapshot_digest"]} - {r["snapshot_digest"] for r in recs if r["version_id"] not in ids}
    dossiers = {r["dossier_id"] for i in results for r in ctx.db.query("SELECT dossier_id FROM dossier_items WHERE result_id=? AND workspace_id=?",
                                                                      (i, ctx.workspace_id))}
    ctx.kit.lifecycle.purge_items(ctx.workspace_id, result_ids=results, record_ids=ids, refs=[*ids, *sorted(digests)], drop_reminders=True)
    # a purchase record titled after this store that held nothing else goes too
    titles = ctx.db.query("SELECT d.dossier_id, d.title FROM dossiers d WHERE d.workspace_id=? AND NOT EXISTS "
                          "(SELECT 1 FROM dossier_items i WHERE i.dossier_id=d.dossier_id)", (ctx.workspace_id,))
    shown = [pipeline.norm_name(x) for x in [*names, "Purchase from " + mid.replace("-", " ")]]
    ctx.kit.lifecycle.forget_dossiers(ctx.workspace_id, [d["dossier_id"] for d in titles if d["dossier_id"] in dossiers
                                                         and pipeline.norm_name(d["title"]) in shown])
    return {"deleted": True, "merchant_id": mid, "versions_deleted": len(ids), "answers_deleted": len(results), "store_gone": last}


# ------------------------------------------------------------------------------------------------ GET /policies
def _lookup_query(p: dict) -> dict[str, str]:
    """What was asked, checked: the store, region, channel, date and seller."""
    asked = str(p.get("merchant") or "").strip()
    channel, seller = (p.get("channel") or "online").lower(), (p.get("seller") or "first_party").lower()
    region = (p.get("region") or "US").upper()
    if channel not in CHANNELS:
        raise InputError("channel must be online or store")
    if seller not in SELLERS:
        raise InputError("seller must be first_party or third_party")
    if region != "US":
        raise InputError("region must be US")
    return {"merchant": asked, "region": region, "channel": channel, "date": _date(p.get("date")), "seller": seller}


def _unanswered(query: dict, status: str, code: str, missing: Missing, **data: Any) -> Result:
    return Result("policybook", status, {"query": query, "lookup": code, "status_text": engine.RESULT_TEXT.get(code, engine.RESULT_TEXT[status]),
                                         "fields": [], **data}, RULE_VERSION, missing=[missing])


def _asked_store(ctx: Context, query: dict) -> dict | Result:
    """The one store the question names, or the answer that says why there is none to look in."""
    asked = query["merchant"]
    all_stores = store.stores(ctx.db, ctx.workspace_id)
    if not all_stores:
        return _unanswered(query, "needs_input", "empty_book", Missing("store", "your book is empty, so there is nothing to compare with yet", ask=ADD_ASK),
                           add_store=asked)
    found = store.find(ctx.db, ctx.workspace_id, asked)
    if not found:
        return _unanswered(query, "needs_input", "not_in_book", Missing("store", "this store is not in your book, so nothing is known about its rules", ask=ADD_ASK),
                           add_store=asked)
    if len(found) > 1:
        return _unanswered(query, "needs_input", "more_than_one", Missing("store", "more than one of your stores matches", ask="Pick one"),
                           suggestions=[{"merchant_id": s["merchant_id"], "name": s["name"]} for s in found[:10]])
    return found[0]


def _no_version(query: dict, lk: dict, recs: list[dict], base: dict) -> Result:
    """The answer when no saved version covers the channel or the date."""
    channel, on = query["channel"], query["date"]
    if lk["status"] == "no_scope":
        why, ask = f"none of your saved versions covers {'online orders' if channel == 'online' else 'purchases in a store'}", "Add the policy for that channel"
    else:
        first = min(r["effective_from"] for r in recs if channel in r["channel_scope"])
        why, ask = f"your earliest saved version starts on {first}, after {on}", "Add the policy text that applied on that date"
    return _unanswered(query, "incomplete", lk["status"], Missing("policy_version", why, ask=ask), **base)


def _checked_evidence(record: dict, views: list[dict]) -> list[Evidence]:
    """Every quote of the answer, each checked against the saved text."""
    evidence = []
    for e in [e for v in views for e in v["evidence"]] + ([record["effective_quote"]] if record.get("effective_quote") else []):
        ev = _evidence(e)
        if not verify_quote(ev, record["snapshot_text"]):
            raise RuntimeError("a saved quote does not match its text")
        evidence.append(ev)
    return evidence


def _window_missing(record: dict, seller: str) -> list[Missing]:
    """What the return window leaves open: the seller's own terms, the start event, the final action."""
    rw = record["fields"]["return_window"]
    if seller == "third_party":
        return [Missing("return_window.start_event", "independent sellers set their own return window",
                        ask="Paste the seller's own return note for the order")]
    missing = []
    if rw["status"] == "stated":
        if not rw["value"].get("start_event"):
            missing.append(Missing("return_window.start_event", "what starts the return window is not said", ask="Ask the store"))
        if not rw["value"].get("final_action"):
            missing.append(Missing("return_window.final_action", "whether to ask, ship or arrive by the last day is not said",
                                   ask="Finish the whole return before the last day, or ask the store", blocking=False))
    return missing


def _lookup_missing(lk: dict, record: dict, views: list[dict], seller: str) -> list[Missing]:
    """What the found version does not settle: its date, fields to read or enter, and the return window's details."""
    missing = []
    if lk["status"] == "undated":
        missing.append(Missing("effective_from", "this version has no effective date, so whether it applied on that day is not known",
                               ask="Edit the version and enter the date the policy took effect"))
    elif any(r["added_at"] > record["added_at"] for r in lk["undated"]):
        missing.append(Missing("effective_from", "you added a newer text without an effective date; it is not used here",
                               ask="Edit that version and enter its date"))
    for v in views:
        if v["status"] in ("conflicting", "needs_reading"):
            missing.append(Missing(v["group"], f"{v['label']}: {v['status_text'].lower()}", ask="Read the sentences and enter the value"))
        elif v["status"] == "not_entered" or (v["group"] == "return_window" and v["status"] == "not_stated" and seller == "first_party"):
            missing.append(Missing(v["group"], f"{v['label']}: {v['status_text'].lower()}", ask="Enter the value, or ask the store",
                                   blocking=v["group"] == "return_window"))
    return missing + _window_missing(record, seller)


def look_up(ctx: Context, p: dict) -> Result:
    query = _lookup_query(p)
    channel, seller, on = query["channel"], query["seller"], query["date"]
    found = _asked_store(ctx, query)
    if isinstance(found, Result):
        return found
    mid, name = found["merchant_id"], found["name"]
    recs = store.versions(ctx.db, ctx.workspace_id, mid)
    base = {"merchant_id": mid, "merchant_name": name, "versions": _version_list(recs)}
    lk = store.lookup(recs, on, channel)
    if lk["record"] is None:
        return _no_version(query, lk, recs, base)
    record = lk["record"]
    if seller == "third_party":
        if not pipeline.covers_third_party(record):
            return _unanswered(query, "incomplete", "no_seller_terms",
                               Missing("seller", "your saved policy gives no value for independent sellers",
                                       ask="Paste the seller's own note below, or add the store's terms for sellers under Edit"), **base)
        record = pipeline.third_party_record(record)
    views = _views(record)
    evidence = _checked_evidence(record, views)
    missing = _lookup_missing(lk, record, views, seller)
    age = (now().date() - date.fromisoformat(record["added_at"][:10])).days
    if age > store.MAX_AGE_DAYS:
        missing.append(Missing("policy_text", f"you added this version {age} days ago; the store may have changed its policy since",
                               ask="Check the store's page and add the newer text", blocking=False))
    status = "to_confirm" if any(m.blocking for m in missing) else "ok"
    data = {"query": query, "lookup": lk["status"], "status_text": engine.RESULT_TEXT[status], **base, **_summary(record), "record_version": record["version"],
            "fields": views, "exceptions": engine.exceptions(record), "age_days": age, "summary": f"{name} {record['version']}"}
    ctx.cost("storage", 1)
    _lookup_metrics(ctx, status)
    return Result("policybook", status, data, RULE_VERSION, evidence=evidence, missing=missing, solved=status == "ok")


def _lookup_metrics(ctx: Context, status: str) -> None:
    """A lookup that gives an answer is a completed task; a later one in the same workspace is a next use. No store is named."""
    rows = ctx.db.query("SELECT checked_at, input_json FROM results WHERE workspace_id=? AND product='policybook' ORDER BY checked_at",
                        (ctx.workspace_id,))
    first = next((r["checked_at"] for r in rows if json.loads(r["input_json"]).get("route") == ["GET", "/policies"]), None)

    def note(name: str, value: dict) -> None:
        ctx.after(lambda conn, res: ledger.record_metric(conn, ctx.workspace_id, "policybook", name, value, result_id=res.result_id if res else None))
    note("completion", {"kind": "policy_lookup", "status": status})
    if first:
        note("next_use", {"kind": "another_policy_lookup", "first_lookup_at": first})


# ------------------------------------------------------------------------------------------------ stores, versions, diff, search
def list_stores(ctx: Context, p: dict) -> dict[str, Any]:
    rows = store.stores(ctx.db, ctx.workspace_id)
    return {"stores": [_store_row(s) for s in rows], "count": len(rows),
            "note": "" if rows else f"Your book is empty. {ADD_ASK}."}


def _store_row(s: dict) -> dict:
    return {k: s.get(k) for k in ("merchant_id", "name", "source_url", "channels", "versions", "latest_version", "latest_version_id")}


def search(ctx: Context, p: dict) -> dict[str, Any]:
    q = str(p.get("q") or p.get("merchant") or "")
    rows = store.find(ctx.db, ctx.workspace_id, q) if q.strip() else store.stores(ctx.db, ctx.workspace_id)
    return {"query": q, "count": len(rows), "stores": [_store_row(s) for s in rows], "note": "" if rows else f"No store of yours matches. {ADD_ASK}."}


def get_version(ctx: Context, p: dict) -> dict[str, Any]:
    rec = store.get(ctx.db, ctx.workspace_id, str(p["version_id"]))
    if rec is None:
        raise PermissionError("no such version in this workspace")
    return _detail(rec)


def list_versions(ctx: Context, p: dict) -> dict[str, Any]:
    s = _store(ctx, p.get("merchant"))
    return {"merchant_id": s["merchant_id"], "merchant_name": s["name"], "rule_version": RULE_VERSION,
            "versions": _version_list(store.versions(ctx.db, ctx.workspace_id, s["merchant_id"]))}


def diff_versions(ctx: Context, p: dict) -> dict[str, Any]:
    s = _store(ctx, p.get("merchant"))
    recs, channel = store.versions(ctx.db, ctx.workspace_id, s["merchant_id"]), p.get("channel")
    new = _pick(recs, str(p["to"]), channel) if p.get("to") else [r for r in recs if not channel or channel in r["channel_scope"]][-1:]
    new = new[0] if isinstance(new, list) and new else new
    if not new:
        raise InputError("no version for that channel")
    if p.get("from"):
        old = _pick(recs, str(p["from"]), channel)
    else:
        old = next((r for r in reversed(recs[:recs.index(new)]) if set(r["channel_scope"]) & set(new["channel_scope"])), None)
    base = {"merchant_id": s["merchant_id"], "merchant_name": s["name"], "rule_version": RULE_VERSION}
    if old is None:
        return {**base, "first_version": True, "from_version": None, "to_version": new["version"], "changed_fields": [], "changes": [], "wording_only": [], "not_comparable": [],
                "note": "This is your first version of this store's policy, so there is nothing to compare with yet. Add a newer text to see what changed."}
    d = pipeline.field_diff(old, new)
    for c in d["not_comparable"]:
        c["label"] = engine.GROUP_LABELS[c["field"]]
        c["before_summary"], c["after_summary"] = (engine.summarize(c["field"], engine.entry(r, c["field"])) for r in (old, new))
    for c in d["changes"]:
        c["label"] = engine.GROUP_LABELS[c["field"]]
        c["before_summary"] = engine.summarize(c["field"], engine.entry(old, c["field"]))
        c["after_summary"] = engine.summarize(c["field"], engine.entry(new, c["field"]))
    return {**base, **d, "first_version": False, "from_version_id": old["version_id"], "to_version_id": new["version_id"],
            "from_effective": old["effective_from"], "to_effective": new["effective_from"]}


def warranty(ctx: Context, p: dict) -> dict[str, Any]:
    recs = store.versions(ctx.db, ctx.workspace_id, _store(ctx, p["merchant"])["merchant_id"] if p.get("merchant") else None)
    rows = [{"merchant_id": r["merchant_id"], "merchant_name": r["merchant_name"], **_summary(r), **engine.field_view(r, "warranty")} for r in recs]
    return {"rows": rows, "count": len(rows), "note": "Kept apart from the 8 return and price-adjustment fields: who handles a warranty claim, the store or the manufacturer."}


# ------------------------------------------------------------------------------------------------ export, import, validate
def _selected(ctx: Context, p: dict) -> tuple[list[dict], str]:
    if not p.get("merchant"):
        return store.versions(ctx.db, ctx.workspace_id), "all"
    s = _store(ctx, p["merchant"])
    return store.versions(ctx.db, ctx.workspace_id, s["merchant_id"]), s["merchant_id"]


def export(ctx: Context, p: dict) -> dict[str, Any]:
    fmt = (p.get("format") or "json").lower()
    if fmt not in ("json", "csv", "jsonld"):
        raise InputError("format must be json, csv or jsonld")
    recs, label = _selected(ctx, p)
    if fmt == "csv":
        content, ctype = engine.to_csv(recs), "text/csv"
    elif fmt == "jsonld":
        content, ctype = json.dumps([engine.to_schema_org(r) for r in recs], indent=1), "application/ld+json"
    else:
        rows = [{k: v for k, v in r.items() if k != "version_id"} for r in recs]
        content, ctype = json.dumps({"format": FORMAT, "rule_version": RULE_VERSION, "records": rows}, indent=1, sort_keys=True), "application/json"
    return {"format": fmt, "content_type": ctype, "filename": f"policybook-{label}.{fmt}", "count": len(recs), "content": content}


def _as_entry(r: dict) -> dict:
    """One record of an import file as the buyer's entry. Accepts an exported record, or the plain names the form uses."""
    scope = r.get("channel_scope")
    if scope is not None and (not isinstance(scope, list) or not scope):
        raise ValueError("channel_scope must list online, store or both")
    channel = r.get("channel") if scope is None else ("both" if len(scope) > 1 else scope[0])
    return {"name": r.get("name") or r.get("merchant_name"), "url": r.get("url") or r.get("source_url"),
            "text": r.get("text") or r.get("snapshot_text"), "channel": channel, "effective_date": r.get("effective_date") or r.get("effective_from"),
            "fields": r.get("fields"), "warranty": r.get("warranty")}


def import_file(ctx: Context, p: dict) -> dict[str, Any]:
    """Add the versions of a JSON file. Every record is read and checked like a typed entry; one bad record stops the whole
    file, so a book is never half imported. A version that is already there is left as it is."""
    doc = p.get("file")
    rows = doc.get("records") if isinstance(doc, dict) else doc
    if not isinstance(rows, list) or not rows:
        raise InputError('the file needs {"records": [...]} with at least one store')
    if len(rows) > MAX_IMPORT:
        raise InputError(f"a file may hold at most {MAX_IMPORT} versions")
    have, fresh, skipped = store.versions(ctx.db, ctx.workspace_id), [], 0
    ids = {pipeline.norm_name(n): s["merchant_id"] for s in store.stores(ctx.db, ctx.workspace_id) for n in s["names"]}
    for i, r in enumerate(rows):
        try:
            if not isinstance(r, dict):
                raise ValueError("is not an object")
            entry = _as_entry(r)
            key = pipeline.norm_name(pipeline.clean_entry(entry)["name"])
            if key not in ids:
                base = mid = pipeline.slug(entry["name"])
                n = 2
                while mid in ids.values():
                    mid, n = f"{base}-{n}", n + 1
                ids[key] = mid
            added = r.get("added_at") if isinstance(r.get("added_at"), str) and _is_past(r["added_at"]) else now_iso()
            rec = pipeline.make_record(entry, ids[key], added)
        except (ValueError, TypeError, AttributeError) as exc:
            raise InputError(f"record {i + 1}: {exc}") from exc
        if _clash([*have, *fresh], {**rec, "version_id": ""}, None):
            skipped += 1
        else:
            fresh.append({**rec, "version_id": f"new-{i}"})
    with ctx.db.tx() as c:
        for rec in fresh:
            _insert(ctx, c, rec)
        for mid, name in {(r["merchant_id"], r["merchant_name"]) for r in fresh}:
            _outdate(ctx, c, mid, name)
    return {"added": len(fresh), "already_there": skipped, "stores": len(store.stores(ctx.db, ctx.workspace_id))}


def _is_past(stamp: str) -> bool:
    try:
        return len(stamp) == 20 and stamp[10] == "T" and stamp[-1] == "Z" and date.fromisoformat(stamp[:10]) <= now().date()
    except ValueError:
        return False


def schema_org(ctx: Context, p: dict) -> dict[str, Any]:
    s = _store(ctx, p.get("merchant"))
    recs = store.versions(ctx.db, ctx.workspace_id, s["merchant_id"])
    if p.get("version"):
        recs = [_pick(recs, str(p["version"]), p.get("channel"))]
    return {"merchant_id": s["merchant_id"], "documents": [engine.to_schema_org(r) for r in recs]}


def validate(ctx: Context, p: dict) -> dict[str, Any]:
    recs = p.get("records") if p.get("records") is not None else [p["record"]] if p.get("record") is not None else None
    if not isinstance(recs, (list, dict)):
        raise InputError("send records: [...] or record: {...}")
    texts = {r["snapshot_digest"]: r["snapshot_text"] for r in store.versions(ctx.db, ctx.workspace_id) if r["snapshot_digest"]}
    out = engine.validate_records(recs, texts.get)
    if out["empty"]:
        out["problem"] = "no records to check: an empty file never passes"
    return out


# ------------------------------------------------------------------------------------------------ change explanation, seller note
def explain_change(ctx: Context, p: dict) -> Result:
    s = _store(ctx, p.get("merchant"))
    recs, orders = store.versions(ctx.db, ctx.workspace_id, s["merchant_id"]), p.get("orders")
    if not isinstance(orders, list) or not orders or any(not isinstance(o, dict) for o in orders):
        raise InputError("send orders: a list of {order_id, purchase_date, delivery_date, category, member_tier}")
    for o in orders:
        for k in ("purchase_date", "delivery_date", "pickup_date", "ship_date"):
            if o.get(k):
                _date(o[k])
    prev, new = (_pick(recs, str(p[k]), p.get("channel")) for k in ("previous_version", "new_version"))
    if not prev["effective_from"] or not new["effective_from"]:
        raise InputError("both versions need an effective date")
    if prev["effective_from"] >= new["effective_from"]:
        raise InputError("new_version must take effect after previous_version")
    out = engine.affected(prev, new, orders)
    evidence = [_evidence({**e, "note": f"{side}: {c}"}) for c in out["changed_fields"] for rec, side in ((prev, "before"), (new, "after"))
                for e in engine.entry(rec, c).get("evidence", [])]
    missing = [Missing(f"orders.{o['order_id']}", o["reason"], ask=o.get("ask", "")) for o in out["orders"] if o.get("affected") is None]
    n = sum(1 for o in out["orders"] if o.get("affected"))
    return Result("policybook", "to_confirm" if missing else "ok",
                  {**out, "merchant_name": s["name"], "version_ids": [prev["version_id"], new["version_id"]], "affected_count": n,
                   "summary": f"{n} of {len(orders)} orders affected"}, RULE_VERSION, evidence=evidence, missing=missing)


def seller_note(ctx: Context, p: dict) -> Result:
    s = _store(ctx, p.get("merchant"))
    channel = (p.get("channel") or "online").lower()
    if channel not in CHANNELS:
        raise InputError("channel must be online or store")
    lk = store.lookup(store.versions(ctx.db, ctx.workspace_id, s["merchant_id"]), _date(p.get("date")), channel)
    if lk["record"] is None:
        raise InputError("no saved version of this store covers that date and channel")
    note = p["note_text"]
    if not isinstance(note, str) or len(note) > pipeline.MAX_TEXT:
        raise InputError("note_text must be text")
    out = engine.apply_seller_note(pipeline.third_party_record(lk["record"]), note, str(p.get("order_ref") or ""))
    evidence = [_evidence(e) for e in out["general_rule"]["evidence"]]
    for e in out["order_specific"]["evidence"]:
        ev = _evidence(e)
        if not verify_quote(ev, note):
            raise RuntimeError("seller note quote does not match the note")
        evidence.append(ev)
    missing = [Missing(m["field"], m["reason"], ask=m["ask"]) for m in out["missing"]]
    return Result("policybook", "to_confirm" if missing else "ok",
                  {**out, "status_text": "The note states no return window" if missing else "The seller's note for this order",
                   "merchant_name": s["name"], "version_id": lk["record"]["version_id"]}, RULE_VERSION, evidence=evidence, missing=missing)


def _ep(method: str, path: str, handler: Callable[[Context, dict], Any], purpose: str, doc: str, required: tuple[str, ...] = (),
        result: bool = False) -> Endpoint:
    return Endpoint(method, path, handler, purpose, required=required, returns_result=result, public_doc=doc)


PRODUCT = Product(
    name="policybook", title="Store Policy Book", rule_version=RULE_VERSION,
    endpoints=[
        _ep("POST", "/policies/read", read_text, "read_policy_text", "Propose values, each with its exact sentence, from a pasted policy text; saves nothing", ("name",)),
        _ep("POST", "/policies/save", save, "save_policy", "Save a store's policy version to your workspace, or edit one (version_id)", ("name",)),
        _ep("GET", "/policies", look_up, "look_up_policy", "Look up your saved version in force for a store, date, channel and seller", ("merchant",), True),
        _ep("GET", "/policies/stores", list_stores, "list_stores", "List the stores in your book"),
        _ep("GET", "/policies/version", get_version, "view_policy_version", "One saved version with its text and fields", ("version_id",)),
        _ep("GET", "/policies/versions", list_versions, "list_policy_versions", "List your saved versions of a store's policy", ("merchant",)),
        _ep("GET", "/policies/diff", diff_versions, "compare_policy_versions", "Field-level diff between two saved versions", ("merchant",)),
        _ep("GET", "/policies/search", search, "search_stores", "Search your stores by name or policy link"),
        _ep("GET", "/policies/warranty", warranty, "view_warranty", "Who handles a warranty claim, per saved version"),
        _ep("GET", "/policies/export", export, "export_policies", "Export your book as JSON, CSV or schema.org JSON-LD"),
        _ep("POST", "/policies/import", import_file, "import_policies", "Add the versions of an exported or hand-written JSON file", ("file",)),
        _ep("GET", "/policies/schemaorg", schema_org, "export_schema_org", "schema.org MerchantReturnPolicy JSON-LD of a saved store", ("merchant",)),
        _ep("POST", "/policies/validate", validate, "validate_policy_records", "Check policy records against the schema and the evidence rules"),
        _ep("POST", "/policies/delete", delete, "delete_policy", "Delete a version or a store and everything derived from it"),
        _ep("POST", "/policies/affected", explain_change, "explain_policy_change", "Explain which of your orders a policy change affects and why",
            ("merchant", "previous_version", "new_version", "orders"), True),
        _ep("POST", "/policies/seller-note", seller_note, "apply_seller_note", "Set a seller's own return note for one order beside the store's policy",
            ("merchant", "note_text"), True),
    ],
)
