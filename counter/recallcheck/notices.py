"""The recall notices a buyer enters: read, stored in their workspace only, edited, deleted and compared.

A notice comes in by a short form (notice number, title, brand, models, the sentence that says which units are
affected, remedy, link) or as JSON in the layout the official CPSC, NHTSA and openFDA interfaces return. Either way it
is stored in that layout, so `sources.normalize` and the rules in engine.py read both the same way and every quote
points at text the buyer entered.

A buyer's notice can be incomplete, worded differently from the label or list its codes in a form the reader does not
cover. `settle` makes sure such a gap never clears a label: a difference that could come from the notice entry itself is
sent to manual review ("possible"), and only a difference the notice states plainly stays "differs".
"""
from __future__ import annotations

import json
import re
import sqlite3
from typing import Any
from urllib.parse import urlparse

from ..core.db import Database
from ..core.ids import digest, now_iso
from ..core.kit import Context, InputError
from . import engine, sources

DATA_FORMAT = "recallcheck-data/1"
MAX_NOTICES = 500          # per workspace
MAX_IMPORT = 200           # per request
MAX_JSON = 4 * 1024 * 1024
TEXT_MAX = 20000
SHORT_MAX = 400
KIND_OF = {c: plan["kind"] for c, plan in engine.CATEGORIES.items()}
SHORT_SOURCE = {"cpsc_recalls": "CPSC", "nhtsa_recalls": "NHTSA", "openfda_food_enforcement": "FDA food",
                "openfda_drug_enforcement": "FDA drug"}
FORM_FIELDS = ("number", "title", "brand", "product_name", "models", "make", "model", "model_year", "affected", "remedy", "link")
CODE_FIELDS = ("lot", "serial", "production_date", "best_by")
NUMBER = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ./\-]{0,59}")

# The fields kept from an official record; everything the reader and the page use, nothing else.
CPSC_TEXT = ("RecallNumber", "RecallDate", "LastPublishDate", "Title", "Description", "URL")
CPSC_LISTS = {"Products": ("Name", "Model", "Type", "Description"), "Manufacturers": ("Name",), "Remedies": ("Name",), "Hazards": ("Name",)}
NHTSA_TEXT = ("NHTSACampaignNumber", "Manufacturer", "Make", "Model", "ModelYear", "Component", "Summary", "Consequence", "Remedy",
              "ReportReceivedDate", "Models")
FDA_TEXT = ("recall_number", "product_type", "recalling_firm", "product_description", "code_info", "reason_for_recall",
            "recall_initiation_date", "report_date", "classification", "status")


# ---------------------------------------------------------------- reading what the buyer entered

def _text(value: Any, name: str, limit: int = TEXT_MAX) -> str:
    if value is None:
        return ""
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise InputError(f"{name} must be text")
    s = str(value).strip()
    if len(s) > limit:
        raise InputError(f"{name} is longer than {limit} characters")
    return s


def _number(value: Any) -> str:
    s = _text(value, "notice number", 60)
    if not s:
        raise InputError("a notice needs its notice number")
    if not NUMBER.fullmatch(s):
        raise InputError("a notice number holds only letters, digits, spaces, dots, slashes and hyphens")
    return s


def _link(value: Any, strict: bool = True) -> str:
    s = _text(value, "link", 500)
    if not s:
        return ""
    u = urlparse(s)
    if u.scheme in ("http", "https") and u.netloc:
        return s
    if strict:
        raise InputError("the link must start with https:// or http://")
    return ""


def _years(value: Any) -> list:
    out = []
    for part in re.split(r"[,;\s]+", _text(value, "model year", 120)):
        if not part:
            continue
        m = re.fullmatch(r"(\d{4})(?:-(\d{4}))?", part)
        if not m or (m[2] and not int(m[1]) <= int(m[2]) <= int(m[1]) + 30):
            raise InputError("write the model year with four digits, for example 2024 or 2022-2024")
        out += [str(y) for y in range(int(m[1]), int(m[2] or m[1]) + 1)]
    return sorted(set(out))


def from_form(form: dict) -> list:
    """The short form as notice bodies in the official layout (a vehicle notice gives one per model year)."""
    if not isinstance(form, dict):
        raise InputError("form must be an object")
    category = str(form.get("category") or "")
    if category not in engine.CATEGORIES:
        raise InputError("pick what the notice is about: " + ", ".join(engine.CATEGORIES))
    raw = dict(form)
    if isinstance(raw.get("models"), list):
        raw["models"] = ", ".join(_text(m, "models", 80) for m in raw["models"])
    f = {k: _text(raw.get(k), k.replace("_", " "), TEXT_MAX if k in ("affected", "remedy") else SHORT_MAX) for k in FORM_FIELDS}
    f["number"], f["link"] = _number(f["number"]), _link(f["link"])
    source, kind = engine.CATEGORIES[category]["sources"][0], KIND_OF[category]
    if kind == "vehicle":
        need = [n for n in ("make", "model", "model_year") if not f[n]]
    else:
        need = [n for n in ("brand",) if not f[n]]
        if kind != "product" and not f["product_name"]:
            need.append("product name")
    if need:
        raise InputError("missing input: " + ", ".join(n.replace("_", " ") for n in need))
    used = {"vehicle": ("number", "title", "make", "model", "model_year", "affected", "remedy", "link"),
            "food": ("number", "title", "brand", "product_name", "affected", "link"),
            "drug": ("number", "title", "brand", "product_name", "affected", "link")}.get(
                kind, ("number", "title", "brand", "product_name", "models", "affected", "remedy", "link"))
    f = {k: f[k] for k in used}

    def body(record: dict, form_part: dict) -> dict:
        return {"source": source, "record": record, "form": {"category": category, **form_part}, "link": f["link"], "entered": "form"}

    if kind == "product":
        return [body({"RecallNumber": f["number"], "RecallDate": "", "LastPublishDate": "", "Title": f["title"], "Description": f["affected"],
                      "URL": f["link"], "Products": [{"Name": f["product_name"], "Model": f["models"]}],
                      "Manufacturers": [{"Name": f["brand"]}], "Remedies": [{"Name": f["remedy"]}]}, f)]
    if kind == "vehicle":
        return [body({"NHTSACampaignNumber": f["number"], "Make": f["make"], "Model": f["model"], "ModelYear": y, "Component": f["title"],
                      "Summary": f["affected"], "Remedy": f["remedy"], "ReportReceivedDate": ""}, {**f, "model_year": y})
                for y in _years(f["model_year"])]
    if kind == "seat":
        return [body({"NHTSACampaignNumber": f["number"], "Make": f["brand"], "Model": f["product_name"], "ModelYear": "",
                      "Component": "CHILD SEAT", "Models": f["models"], "Summary": f["affected"], "Remedy": f["remedy"],
                      "ReportReceivedDate": ""}, f)]
    return [body({"recall_number": f["number"], "product_type": "Food" if kind == "food" else "Drugs", "recalling_firm": f["brand"],
                  "product_description": f["product_name"], "code_info": f["affected"], "reason_for_recall": f["title"],
                  "recall_initiation_date": "", "report_date": ""}, f)]


def _record_source(r: dict, hint: str = "") -> str:
    if "NHTSACampaignNumber" in r:
        return "nhtsa_recalls"
    if "RecallNumber" in r or "RecallID" in r:
        return "cpsc_recalls"
    if "recall_number" in r:
        kind = str(r.get("product_type") or "").lower()
        if kind.startswith("food"):
            return "openfda_food_enforcement"
        if kind.startswith("drug"):
            return "openfda_drug_enforcement"
        if kind:
            raise InputError(f"openFDA product type '{kind[:40]}' is not covered; food and drug notices are")
        if hint in ("openfda_food_enforcement", "openfda_drug_enforcement"):
            return hint
        raise InputError("this openFDA record does not say whether it is about food or a drug (product_type)")
    raise InputError("not a notice in the CPSC, NHTSA or openFDA layout")


def from_record(r: Any, hint: str = "") -> dict:
    """One official record, checked and cut down to the fields the reader uses."""
    if not isinstance(r, dict):
        raise InputError("a notice must be a JSON object")
    source = _record_source(r, hint)
    if source == "cpsc_recalls":
        rec = {k: _text(r.get(k), k) for k in CPSC_TEXT}
        for k, names in CPSC_LISTS.items():
            rows = r.get(k) or []
            if not isinstance(rows, list) or any(not isinstance(x, dict) for x in rows):
                raise InputError(f"{k} must be a list, as in the CPSC layout")
            rec[k] = [{n: _text(x.get(n), f"{k} {n}") for n in names} for x in rows[:50]]
        rec["RecallNumber"] = _number(rec["RecallNumber"] or r.get("RecallID"))
        if not rec["Manufacturers"] and not rec["Title"]:
            raise InputError(f"notice {rec['RecallNumber']} names no brand or firm")
        rec["URL"] = link = _link(rec["URL"], strict=False)
    elif source == "nhtsa_recalls":
        rec = {k: _text(r.get(k), k) for k in NHTSA_TEXT if k in r or k != "Models"}
        rec["NHTSACampaignNumber"], link = _number(rec["NHTSACampaignNumber"]), ""
    else:
        rec = {k: _text(r.get(k), k) for k in FDA_TEXT}
        rec["product_type"] = "Food" if "food" in source else "Drugs"
        rec["recall_number"], link = _number(rec["recall_number"]), ""
    return {"source": source, "record": rec, "form": None, "link": link, "entered": "import"}


def parse(doc: Any) -> Any:
    if not isinstance(doc, str):
        return doc
    if len(doc) > MAX_JSON:
        raise InputError("the JSON is larger than 4 MB; split it")
    try:
        return json.loads(doc)
    except ValueError as exc:
        raise InputError(f"this is not valid JSON ({exc})") from None


def own_file(doc: Any) -> bool:
    """True for the file this tool saves. A file of another version is refused."""
    if not isinstance(doc, dict) or not str(doc.get("format", "")).startswith("recallcheck-data/"):
        return False
    if doc["format"] != DATA_FORMAT:
        raise InputError(f"this file has format {str(doc['format'])[:40]}; this version reads {DATA_FORMAT}")
    return True


def from_json(doc: Any, hint: str = "") -> tuple:
    """(bodies, skipped) from pasted or imported JSON: an official response, one record, a list, or this tool's own export."""
    doc = parse(doc)
    if own_file(doc):
        rows = doc.get("notices") or []
    elif isinstance(doc, dict) and isinstance(doc.get("results"), list):
        rows = doc["results"]
    else:
        rows = doc if isinstance(doc, list) else [doc]
    if not isinstance(rows, list) or not rows:
        raise InputError("no notice in this JSON")
    if len(rows) > MAX_IMPORT:
        raise InputError(f"at most {MAX_IMPORT} notices at a time; this holds {len(rows)}")
    bodies, skipped = [], []
    for i, row in enumerate(rows, 1):
        try:
            if isinstance(row, dict) and isinstance(row.get("form"), dict):
                bodies += from_form(row["form"])
            elif isinstance(row, dict) and isinstance(row.get("record"), dict):
                bodies.append(from_record(row["record"], str(row.get("source") or hint)))
            else:
                bodies.append(from_record(row, hint))
        except InputError as exc:
            skipped.append({"position": i, "reason": str(exc)})
    if not bodies:
        raise InputError(f"no notice could be read; first one: {skipped[0]['reason']}")
    return bodies, skipped


# ---------------------------------------------------------------- one notice for the rules

def notice_key(body: dict) -> str:
    """What makes a notice the same notice. NHTSA lists one record per make, model and year under one number."""
    r = body["record"]
    number = r.get("RecallNumber") or r.get("NHTSACampaignNumber") or r.get("recall_number") or ""
    parts = [body["source"], number]
    if body["source"] == "nhtsa_recalls":
        parts += [r.get("Make", ""), r.get("Model", ""), r.get("ModelYear", "")]
    return "|".join(" ".join(p.upper().split()) for p in parts)


def to_notice(body: dict) -> dict:
    """The notice in the shape engine.match reads, through the same `sources.normalize` the live adapters use."""
    n = sources.normalize(body["source"], body["record"])
    n["version"] = n["version"].strip("/") or "entered-" + n["digest"][7:19]
    n["notice_url"] = body.get("link") or n["notice_url"]
    if body["record"].get("Models"):
        n["fields"]["Models"] = body["record"]["Models"]
        n["model_fields"] = ["Models"]
    form = body.get("form")
    if form:
        name = form.get("title") or " ".join(x for x in (form.get("brand") or form.get("make"), form.get("product_name") or form.get("model")) if x)
        n["title"] = f"{form['model_year']} {form['make']} {form['model']}: {form.get('title') or 'recall notice'}" if form.get("make") else name
    n["title"] = n["title"].strip(" :") or n["notice_number"]
    return n


def gaps(notice: dict) -> list:
    """What this notice entry does not say, so a match with it can only be "possible": [(field, name, condition, note)]."""
    conds = engine.notice_conditions(notice)
    have = {c["field"] for c in conds}
    out = []
    if notice["kind"] in ("product", "seat") and "model" not in have:
        out.append(("model", "Model", "No model number in this notice entry", "add the models the notice lists, then check again"))
    if notice["kind"] != "vehicle" and not have & set(CODE_FIELDS):
        out.append(("units", "Affected units", "No lot, serial or date condition could be read from this notice entry",
                    'add the sentence that says which units are affected (write "all lot codes" if it is every unit)'))
    return out


# ---------------------------------------------------------------- a gap in the notice never clears a label

_COMMON = {"and", "the", "for", "with", "inc", "llc", "ltd", "company", "corp", "corporation", "products", "product", "brands", "brand", "foods",
           "food", "home", "baby", "kids", "goods", "works", "group", "usa", "from", "pack", "size"}
_LIST_GOES_ON = re.compile(r"\s*(?:[,;&/–-]|\band\b|\bor\b|\bthrough\b|\bto\b)[\s,;]*(?:and\s+|or\s+|through\s+|to\s+)?(?!upc|model)"
                           r"[A-Za-z]{0,9}[ -]?\d", re.I)
_RANGE_ITEM = re.compile(r"[A-Za-z]*\d+[-/][A-Za-z]*\d+")
_SPAN_WORDS = re.compile(r"\b(through|thru|series|all models|any model|beginning|starting)\b|\sto\s|–", re.I)


def _words(s: str) -> set:
    return {w for w in re.findall(r"[a-z0-9]+", s.lower()) if len(w) >= 3} - _COMMON


def _squash(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def _names(text: str, value: str) -> bool:
    return bool(value) and re.search(r"(?<![A-Za-z0-9])" + re.escape(value) + r"(?![A-Za-z0-9])", text, re.I) is not None


def _codes_per_model(notice: dict, models: list) -> bool:
    """The affected-units text names its models in more than one clause, so a code range may belong to one model only."""
    for f in notice.get("condition_fields", []):
        clauses = re.split(r"[.;]\s+|\n", notice["fields"].get(f, ""))
        if sum(1 for c in clauses if any(_names(c, m) for m in models)) > 1:
            return True
    return False


def _unsure(row: dict, notice: dict, models: list) -> str:
    """Why a "differs" row could come from the notice entry rather than from the product; "" when it is plainly different."""
    f, label, field = notice["fields"], row["label_value"], row["field"]
    if field == "brand":
        texts = [f.get(k, "") for k in notice.get("brand_fields", [])]
        if not texts or not texts[0].strip():
            return "this notice entry names no brand or firm to compare"
        if _words(label) & _words(" ".join(texts)) or _squash(label) in _squash(" ".join(texts)) or _squash(texts[0]) in _squash(label):
            return "the notice words the brand or firm differently"
        return ""
    if field == "product_name":
        if not row["quote"].strip():
            return "this notice entry names no product to compare"
        return "the notice words the product differently" if _words(label) & _words(row["quote"]) else ""
    if field in ("make", "model", "model_year") and row["op"] == "equals":
        if not row["quote"].strip():
            return "this notice entry leaves this out"
        if field == "model_year":
            return "" if re.fullmatch(r"\d{4}", label) else "write the model year with four digits"
        a, b = set(label.lower().split()), set(row["quote"].lower().split())
        return "differs only in spacing, punctuation or trim words" if _squash(label) == _squash(row["quote"]) or a < b or b < a else ""
    if field == "model":
        if any(_names(t, label) for t in f.values()):
            return "the notice text names this model outside its model list"
        return "the notice gives its models as a range or a series" if _SPAN_WORDS.search(row["quote"]) else ""
    if field == "upc":
        text = f.get(row["source_field"], "")
        codes = {re.sub(r"\D", "", m) for m in re.findall(r"\d[\d -]{9,16}\d", text)}
        same = re.sub(r"\D", "", label).lstrip("0")
        return "the notice lists more than one UPC" if len(codes) > 1 or same in {c.lstrip("0") for c in codes} else ""
    if field in CODE_FIELDS:
        rest = f.get(row["source_field"], "")[row["text_range"][1]:]
        if _LIST_GOES_ON.match(rest) or (row["op"] == "list" and _RANGE_ITEM.search(row["quote"])):
            return "the notice lists more codes or dates than could be compared"
        if _codes_per_model(notice, models):
            return "the notice gives different codes for different models"
    return ""


def settle(cand: dict, notice: dict) -> dict:
    """Finish one candidate for a notice the buyer entered (see the module text). Only ever moves away from "differs"
    or "matches" to "possible"."""
    rank = {"met": 0, "near": 1, "manual_review": 2, "missing": 3, "differs": 4}
    rows = cand["conditions"]
    model_rows = [r for r in rows if r["field"] == "model"]
    if len(model_rows) > 1:      # several products in one notice: the label is one of them
        best = min(model_rows, key=lambda r: rank.get(r["state"], 5))
        rows = [r for r in rows if r["field"] != "model" or r is best]
    models = [v for c in engine.notice_conditions(notice) if c["field"] == "model" for v in c["values"]]
    for r in rows:
        if r["state"] == "differs":
            why = _unsure(r, notice, models)
            if why:
                r.update(state="manual_review", note=why)
    for field in CODE_FIELDS:    # two lot ranges in one notice: inside one and outside the other is not settled
        same = [r for r in rows if r["field"] == field]
        if len(same) > 1 and any(r["state"] != "differs" for r in same):
            for r in same:
                if r["state"] == "differs":
                    r.update(state="manual_review", note="the notice gives more than one range; check which one applies")
    if not any(r["state"] == "differs" for r in rows):
        for field, name, condition, note in gaps(notice):
            rows.append({"field": field, "field_name": name, "notice_condition": condition, "quote": "", "source_field": "", "text_range": None,
                         "label_value": "", "required": True, "state": "manual_review", "note": note, "op": "not_stated"})
    states = [r["state"] for r in rows if r["required"] or r["state"] in ("differs", "manual_review")]
    if "differs" in states:
        cand["verdict"] = "differs"
    elif cand["model_level_only"] or any(s in ("missing", "near", "manual_review") for s in states):
        cand["verdict"] = "possible"
    else:
        cand["verdict"] = "matches"
    cand["conditions"], cand["manual_review"] = rows, any(r["state"] == "manual_review" for r in rows)
    return cand


def shown(cand: dict) -> bool:
    """Every open question is shown; a notice that plainly differs only when it is about the same brand or model."""
    if cand["verdict"] != "differs":
        return True
    return any(r["state"] in ("met", "near") and r["field"] in ("brand", "make", "model") for r in cand["conditions"])


# ---------------------------------------------------------------- the workspace's notices

def rows(ctx: Context) -> list:
    return ctx.records("notice")


def for_category(ctx: Context, category: str) -> list:
    """[(record_id, body, notice)] of this workspace that this category is compared with."""
    plan = engine.CATEGORIES[category]
    out = []
    for r in rows(ctx):
        if r["body"]["source"] in plan["sources"]:
            n = to_notice(r["body"])
            if n["kind"] == plan["kind"]:
                out.append((r["record_id"], r["body"], n))
    return out


def view(row: dict) -> dict:
    body = row["body"]
    n = to_notice(body)
    return {"notice_id": row["record_id"], "source": body["source"], "source_name": SHORT_SOURCE[body["source"]], "kind": n["kind"],
            "number": n["notice_number"], "title": n["title"], "link": n["notice_url"], "entered": body["entered"], "form": body.get("form"),
            "record": body["record"], "updated_at": row["updated_at"],
            "reads": [c["display"] for c in engine.notice_conditions(n)], "gaps": [g[2] for g in gaps(n)]}


def _results_using(db: Database, workspace_id: str, row: dict) -> list:
    """Results that compared a label with this notice."""
    out = []
    for r in db.query("SELECT result_id, body_json FROM results WHERE workspace_id=? AND product='recallcheck'", (workspace_id,)):
        used = json.loads(r["body_json"]).get("data", {}).get("compared_notices", [])
        if any(u["notice_id"] == row["record_id"] or u["key"] == row["dedup_key"] for u in used):
            out.append(r["result_id"])
    return out


def _outdate(conn: sqlite3.Connection, workspace_id: str, result_ids: list, number: str) -> None:
    """Results that compared with a notice that changed: kept, marked out of date, their to-dos taken away."""
    for rid in result_ids:
        conn.execute("UPDATE results SET stale=1, stale_reason=? WHERE result_id=? AND workspace_id=? AND stale=0",
                     (f"notice {number} was changed; check the label again", rid, workspace_id))
        conn.execute("DELETE FROM todos WHERE workspace_id=? AND product='recallcheck' AND result_id=?", (workspace_id, rid))


def add(ctx: Context, payload: dict) -> dict:
    """POST /recalls/notices: {form: {...}} or {json: <text or object>, source?}. An entry with the number of a notice
    that is already here replaces it. This tool's own file also brings its saved labels."""
    from . import subscriptions
    if bool(payload.get("form")) == bool(payload.get("json")):
        raise InputError("send either form (the short form) or json (an official record or response)")
    labels = []
    if payload.get("form"):
        bodies, skipped = from_form(payload["form"]), []
    else:
        doc = parse(payload["json"])
        labels = (doc.get("saved_labels") or []) if own_file(doc) else []
        bodies, skipped = ([], []) if labels and not doc.get("notices") else from_json(doc, str(payload.get("source") or ""))
    out, changed = [], []
    have = {r["dedup_key"]: r for r in rows(ctx)}
    if len(set(have) | {notice_key(b) for b in bodies}) > MAX_NOTICES:
        raise InputError(f"at most {MAX_NOTICES} notices per workspace; delete some first")
    with ctx.db.tx() as conn:
        for b in bodies:
            key = notice_key(b)
            old = have.get(key)
            if old and old["body"]["record"] == b["record"] and old["body"].get("link") == b["link"]:
                out.append({"notice_id": old["record_id"], "state": "unchanged"})
                continue
            rid, created = ctx.save_record(conn, "notice", {**b, "entered_at": now_iso()}, key)
            if old:
                _outdate(conn, ctx.workspace_id, _results_using(ctx.db, ctx.workspace_id, old), to_notice(b)["notice_number"])
            out.append({"notice_id": rid, "state": "added" if created else "updated"})
            changed.append((rid, b, "new" if created else "update"))
    alerts = sum(subscriptions.fan_out(ctx, rid, b, action) for rid, b, action in changed)
    came = subscriptions.import_items(ctx, labels) if labels else {"added": 0, "skipped": []}
    views = {r["record_id"]: view(r) for r in rows(ctx)}
    return {"notices": [{**views[o["notice_id"]], "state": o["state"]} for o in out], "skipped": skipped + came["skipped"], "alerts": alerts, "total": len(views), "labels": came["added"]}


def _one(ctx: Context, notice_id: Any) -> dict:
    row = next((r for r in rows(ctx) if r["record_id"] == notice_id), None)
    if row is None:
        raise PermissionError("no such notice in this workspace")
    return row


def update(ctx: Context, payload: dict) -> dict:
    """POST /recalls/notices/update: {notice_id, form} or {notice_id, json}. Results that used it go out of date."""
    from . import subscriptions
    row = _one(ctx, payload["notice_id"])
    if bool(payload.get("form")) == bool(payload.get("json")):
        raise InputError("send either form or json")
    bodies = from_form(payload["form"]) if payload.get("form") else from_json(payload["json"], row["body"]["source"])[0]
    if len(bodies) != 1:
        raise InputError("change one notice at a time (one model year for a vehicle)")
    body, key = {**bodies[0], "entered_at": now_iso()}, notice_key(bodies[0])
    if any(r["dedup_key"] == key and r["record_id"] != row["record_id"] for r in rows(ctx)):
        raise InputError("another notice here already has this number; change or delete that one")
    used = _results_using(ctx.db, ctx.workspace_id, row)
    with ctx.db.tx() as conn:
        conn.execute("UPDATE records SET body_json=?, dedup_key=?, version=version+1, updated_at=? WHERE record_id=? AND workspace_id=?",
                     (json.dumps(body, sort_keys=True), key, now_iso(), row["record_id"], ctx.workspace_id))
        _outdate(conn, ctx.workspace_id, used, to_notice(body)["notice_number"])
    alerts = subscriptions.fan_out(ctx, row["record_id"], body, "update")
    return {"notice": view(_one(ctx, row["record_id"])), "results_out_of_date": used, "alerts": alerts}


def delete(ctx: Context, payload: dict) -> dict:
    """POST /recalls/notices/delete: {notice_id} or {all: true}. Removes the notice and everything derived from it:
    the results that compared a label with it, their evidence and to-dos, and its alerts."""
    if payload.get("all") is True:
        targets = rows(ctx)
    elif payload.get("notice_id"):
        targets = [_one(ctx, payload["notice_id"])]
    else:
        raise InputError("missing input: notice_id")
    ids = {t["record_id"] for t in targets}
    results = sorted({r for t in targets for r in _results_using(ctx.db, ctx.workspace_id, t)})
    alerts = [a for a in ctx.records("alert") if a["body"].get("notice_id") in ids]
    left = {to_notice(r["body"])["notice_number"] for r in rows(ctx) if r["record_id"] not in ids}
    numbers = {to_notice(t["body"])["notice_number"] for t in targets} - left
    refs = sorted(ids) + [f":{n}:" for n in sorted(numbers)]
    if targets:
        ctx.kit.lifecycle.purge_items(ctx.workspace_id, result_ids=results, record_ids=sorted(ids) + [a["record_id"] for a in alerts], refs=refs,
                                      drop_reminders=True)
    return {"deleted": len(ids), "results": len(results), "alerts": len(alerts), "total": len(rows(ctx))}


def list_all(ctx: Context, payload: dict) -> dict:
    return {"notices": [view(r) for r in rows(ctx)], "official_pages": [{"id": k, **v} for k, v in sources.REFERRALS.items()], "_no_meter": True}


def export(ctx: Context, payload: dict) -> dict:
    """GET /recalls/notices/export: this workspace's notices and saved labels as the file the import reads back."""
    from . import subscriptions
    out = []
    for r in rows(ctx):
        b = r["body"]
        out.append({"form": b["form"]} if b.get("form") else {"source": b["source"], "record": b["record"]})
    return {"format": DATA_FORMAT, "notices": out, "saved_labels": subscriptions.export_items(ctx), "_no_meter": True}


def set_digest(entries: list) -> str:
    """A short version for "the notices this result was compared with"."""
    return "entered-" + digest(sorted((i, b["record"]) for i, b, _ in entries))[7:19]
