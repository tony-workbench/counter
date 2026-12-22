"""Recall Check service: the endpoints behind the toolkit gateway.

Main interface: POST /recalls/check, purpose "check_recalls".
  input:  category, identifiers (model, serial, lot, production_date, brand, ...), production_range (optional),
          label_text (optional: the label's text as pasted, which ties each value to its place in it)
  output: notice candidates, item-by-item match, missing conditions, and which notices the label was compared with.
The notices are the ones the buyer entered in this workspace (/recalls/notices, notices.py). With none entered the
answer is "no notices to compare with yet". COUNTER_LIVE_RECALLS=1 queries the official interfaces instead.
Also: source status, saved items and alerts, remedy tracking, a batch check and the evaluation numbers.
"""
from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from ..core import controls, dossier, ledger, reminders
from ..core.controls import Paused
from ..core.envelope import Evidence, Missing, Result, verify_quote
from ..core.ids import digest, now, now_iso
from ..core.kit import Context, Endpoint, InputError, Product, Toolkit
from ..core.model import ModelMalformed, ModelTimeout, check_shape
from ..core.weblog import NOT_LOOKED_UP, held, web_log
from . import engine, notices, sources, subscriptions
from .engine import RULE_VERSION, STATUS_TEXT

EVIDENCE_DIR = Path(__file__).resolve().parents[2] / "evidence" / "recallcheck"
MAX_FIELD = 80
BATCH_MAX = 50
HANDOFF_ID_FIELDS = ("brand", "model", "product_name")   # label fields an accepted Return By hand-off may carry
LABEL_TEXT_MAX = 2000
NO_NOTICES = "No notices to compare with yet"
OTHER_STATUS = {"needs_input": NO_NOTICES}
NHTSA_VIN_WARNING = ("NHTSA lists recalls by make, model and model year. Recent campaigns may not list every VIN yet: "
                     "check your VIN at NHTSA's official lookup, and check again later.")
VERDICT_TEXT = {
    "matches": "Meets every listed condition",
    "possible": "Possibly related: more needed",
    "differs": "Checked: a listed condition differs, so this notice does not apply as listed",
}
PORTAL_FOR_KIND = {"product": "cpsc_recalls_page", "vehicle": "vin_lookup", "seat": "nhtsa_car_seats", "food": "fda_recalls",
                   "drug": "fda_drug_recalls"}


def setup(kit: Toolkit) -> None:
    for row in sources.registration_rows():
        controls.register_source(kit.db, **row)


# ---------------------------------------------------------------- input

def _accepted_handoff(ctx: Context, handoff_id: Any) -> dict | None:
    """Fields of a hand-off to Recall Check that the user accepted, or None. Uses core's dossier.accepted_fields when it
    exists; otherwise reads the handoffs table directly (state must be 'accepted', same workspace, to_product recallcheck)."""
    if not handoff_id:
        return None
    helper = getattr(dossier, "accepted_fields", None)
    if helper is not None:
        try:
            got = helper(ctx.db, ctx.workspace_id, str(handoff_id), "recallcheck")
        except (PermissionError, ValueError, LookupError, KeyError):
            return None
        return dict(got) if got else None
    row = ctx.db.one("SELECT fields_json FROM handoffs WHERE handoff_id=? AND workspace_id=? AND to_product='recallcheck' AND state='accepted'",
                     (str(handoff_id), ctx.workspace_id))
    return json.loads(row["fields_json"]) if row else None


def _handoff_fields(ctx: Context, payload: dict, ids: dict) -> dict | None:
    """Hand-off fields pass only after the user confirmed the hand-off. Brand, model and product name of an
    ACCEPTED hand-off count as confirmed label values. Fields of a hand-off that was not accepted, and an order's
    item_title, only pre-fill the form: the user still confirms them before they are checked."""
    hand = payload.get("handoff") or {}
    if not isinstance(hand, dict):
        raise InputError("handoff must be an object")
    hid = payload.get("handoff_id") or hand.get("handoff_id")
    if not hand and not hid:
        return None
    accepted = _accepted_handoff(ctx, hid)
    fields = accepted if accepted is not None else {k: v for k, v in hand.items() if k in HANDOFF_ID_FIELDS + ("item_title",)}
    info = {"handoff_id": hid, "accepted": accepted is not None, "used_as_confirmed": [], "prefill": {}}
    for k in HANDOFF_ID_FIELDS:
        v = fields.get(k)
        if not v or k in ids:
            continue
        if accepted is not None:
            ids[k] = {"value": v, "source": "handoff", "confirmed": True}
            info["used_as_confirmed"].append(k)
        else:
            info["prefill"][k] = {"value": str(v)[:MAX_FIELD], "confirm_required": True,
                                  "why": "the hand-off was not accepted, so this value is only a suggestion"}
    title = fields.get("item_title")
    if title and "product_name" not in ids and "product_name" not in info["prefill"]:
        info["prefill"]["product_name"] = {"value": str(title)[:MAX_FIELD], "from": "item_title", "confirm_required": True,
                                           "why": "an order's item title is not a label value; confirm the product name printed on the item"}
    if accepted is None:
        info["note"] = ("No accepted hand-off for Recall Check" + (f" ({hid})" if hid else "") +
                        ": its fields were not used as confirmed values.")
    return info


def _identifiers(ctx: Context, payload: dict) -> tuple:
    ids = payload.get("identifiers") or {}
    if not isinstance(ids, dict):
        raise InputError("identifiers must be an object such as {\"model\": \"...\", \"lot\": \"...\"}")
    ids = dict(ids)
    handoff = _handoff_fields(ctx, payload, ids)
    pr = payload.get("production_range")
    if isinstance(pr, dict) and pr.get("from") and "production_date" not in ids:
        ids["production_date"] = pr["from"] if pr.get("to") in (None, "", pr["from"]) else f"{pr['from']}..{pr['to']}"
    unconfirmed = []
    for k, v in ids.items():
        val = v.get("value") if isinstance(v, dict) else v
        if val is not None and len(str(val)) > MAX_FIELD:
            raise InputError(f"{k} is longer than {MAX_FIELD} characters; type the value printed on the label")
        if isinstance(v, dict) and not v.get("confirmed", v.get("source", "typed") == "typed"):
            unconfirmed.append(k)
    if unconfirmed:
        raise InputError("confirm these values against the label first (look-alike characters such as O and 0): " + ", ".join(sorted(unconfirmed)))
    return ids, handoff


def _place(label_text: str, value: str) -> Optional[list[int]]:
    """Where a value stands in the pasted label text, as [start, end), or None."""
    m = re.search(r"(?<![A-Za-z0-9])" + re.escape(value) + r"(?![A-Za-z0-9])", label_text) if value else None
    return [m.start(), m.end()] if m else None


# ---------------------------------------------------------------- the check

@dataclass
class _Check:
    """One check as it is worked out: what was asked, and what the comparison with the notices found."""
    payload: dict
    category: str
    values: dict
    meta: dict
    handoff: Optional[dict]
    label_text: str
    live: bool = False
    asks_first: bool = False
    plan: Optional[dict] = None
    checked: list = field(default_factory=list)
    unchecked: list = field(default_factory=list)
    candidates: list = field(default_factory=list)
    used: dict = field(default_factory=dict)
    compared: list = field(default_factory=list)


def _read_label(ctx: Context, payload: dict) -> _Check:
    """The category, the label values with where each one came from, and the pasted label text."""
    category = str(payload.get("category", "")).strip()
    identifiers, handoff = _identifiers(ctx, payload)
    values, meta = engine.normalize_label(identifiers)
    if not values:
        raise InputError("give at least one identifier (model, lot, serial, brand, make ...)")
    label_text = str(payload.get("label_text") or "")
    if len(label_text) > LABEL_TEXT_MAX:
        raise InputError(f"the label text is longer than {LABEL_TEXT_MAX} characters")
    for k, v in values.items():
        place = _place(label_text, v)
        meta[k].update(origin="label_text" if place else ("handoff" if meta[k]["source"] == "handoff" else "entered"), text_range=place)
    return _Check(payload, category, values, meta, handoff, label_text)


def _notices_of(ctx: Context, chk: _Check, src: str) -> tuple:
    """The notices of one source as (found, queries, records, fetched): asked of the official interface on a live run,
    otherwise the ones entered in this workspace (which are also listed as compared)."""
    if chk.live:
        res = sources.fetch(src, chk.values, chk.category, log=web_log(ctx))     # each request is written down for this workspace
        found = [(None, None, n) for n in res["notices"]]
        return found, res["queries"], len(res["records"]), res["fetched_at"]
    sources.check_up(src)
    found = notices.for_category(ctx, chk.category)
    queries, records, fetched = [], len(found), now_iso()
    chk.compared += [{"notice_id": i, "key": notices.notice_key(b)} for i, b, _ in found]
    return found, queries, records, fetched


def _match_found(chk: _Check, src: str, found: list) -> None:
    """Compare the label with each notice of one source and keep the candidates worth showing."""
    live = chk.live
    for nid, body, n in found:
        c = engine.match(chk.values, n, chk.category)
        if not live:
            c = {**notices.settle(c, n), "notice_id": nid, "entered": body["entered"]}
        if engine.relevant(c) if live else notices.shown(c):
            chk.candidates.append(c)
            chk.used[(src, n["notice_number"], n["version"], nid)] = n


def _check_source(ctx: Context, chk: _Check, src: str) -> None:
    """Check one source: record it as checked with its candidates, or as unchecked with the reason."""
    live = chk.live
    st = ctx.source(src)
    if not st["usable"]:
        chk.unchecked.append({"source": src, "reason": f"data source is {st['state']}" + (
            f" (snapshot {st.get('snapshot_at')}, older than {st.get('max_age_days')} days)" if st["state"] == "stale" else ""),
            "snapshot_at": st.get("snapshot_at")})
        return
    reg, desc = sources.REGISTRY[src], sources.describe(src)
    try:
        found, queries, records, fetched = _notices_of(ctx, chk, src)
    except sources.SourceUnavailable as exc:
        chk.unchecked.append({"source": src, "reason": str(exc), "snapshot_at": st.get("snapshot_at")})
        ctx.cost("retry")
        return
    chk.checked.append({"source": src, "title": reg["title"] if live else f"{notices.SHORT_SOURCE[src]} notices you entered",
                        "mode": "live" if live else "entered", "live": live,
                        "snapshot_at": st["snapshot_at"] if live else fetched, "version": st["version"] if live else notices.set_digest(found),
                        "coverage": reg["coverage"] if live else f"only the {_count(records)} you entered, not everything {notices.SHORT_SOURCE[src]} has published",
                        "query": queries, "records_returned": records, "role": reg["role"], "fetched_at": fetched,
                        "publishable": desc["publishable"], "review": desc["review"], "unreviewed": desc["unreviewed"]})
    _match_found(chk, src, found)


def _compare(ctx: Context, chk: _Check) -> None:
    """Compare the label with the notices of every source the category has."""
    if chk.plan is None:
        chk.unchecked.append({"source": "none", "reason": engine.UNCOVERED.get(chk.category, f"category '{chk.category}' is not covered")})
        return
    for src in chk.plan["sources"]:
        _check_source(ctx, chk, src)


def _shortlist(candidates: list, live: bool) -> list:
    """The candidates in the order shown: matches, then open questions, then plainly different notices."""
    order = {"matches": 0, "possible": 1, "differs": 2}
    candidates.sort(key=lambda c: (order[c["verdict"]], c["notice_number"]))
    # every match and open question is shown; plainly different notices only fill the list up
    if not live:      # NHTSA has one record per model year: the year that fits speaks for that notice number
        open_numbers = {c["notice_number"] for c in candidates if c["verdict"] != "differs"}
        candidates = [c for c in candidates if c["verdict"] != "differs" or c["notice_number"] not in open_numbers]
    open_n = sum(1 for c in candidates if c["verdict"] != "differs")
    return candidates[:6] if live else candidates[:max(6, open_n)]


def _decorate(candidates: list) -> None:
    """Add to each candidate its verdict in words, its official page and what kind of record it is."""
    for c in candidates:
        c["verdict_text"] = VERDICT_TEXT[c["verdict"]]
        portal = sources.REFERRALS[PORTAL_FOR_KIND[c["kind"]]]
        c["official_link"] = portal["url"]
        c["official_link_title"] = portal["title"]
        if c["model_level_only"]:
            c["vin_lookup"] = sources.REFERRALS["vin_lookup"]["url"]
        if c["kind"] in engine.BACKGROUND_KINDS:
            c["background_only"] = True
            c["lifecycle_tracking"] = False
            c["background_note"] = ("This enforcement record is background only and has no remedy field. Confirm the recall, "
                                    "and what to do, on FDA's official recall page or the firm's own announcement.")


def _template(chk: _Check, status: str, nothing_entered: bool, official: list) -> str:
    """The program's own summary of the result."""
    if nothing_entered:
        return f"There is no notice to compare this label with. Find one on {official[0]['name']}, add it here, then check again."
    if status == "no_match" and not chk.live:
        return (f"None of the {_count(len(chk.compared))} you entered fits this label. That covers only those notices: "
                f"look for others on {official[0]['name']}.")
    return engine.compose_summary(status, chk.candidates, chk.checked, chk.unchecked, {"category": chk.category, **chk.values}, chk.category)


def _missing(chk: _Check, status: str, nothing_entered: bool, official: list) -> list:
    """What is still needed: gaps in the candidates, notices to enter, sources to retry, label values to add or confirm."""
    values = chk.values
    missing = [Missing(f, reason, ask, blocking) for f, reason, ask, blocking in engine.missing_for(chk.candidates)]
    if nothing_entered:
        missing.append(Missing("notices", "no notice is entered here for this kind of product",
                               f"Add the notices to compare with: search {official[0]['url']} and enter or paste what you find", True))
    for u in chk.unchecked:
        missing.append(Missing(f"source:{u['source']}", u["reason"], "Retry the check later; nothing is shown as 'no match' meanwhile", True))
    if chk.plan is not None:
        for need in chk.plan["needs"]:
            if need not in values and not any(m.field == need for m in missing):
                missing.append(Missing(need, f"{engine.FIELD_NAMES[need]} not given", engine.ASKS.get(need, "Add it"), status != "no_match"))
    if chk.handoff:
        for k, pf in chk.handoff["prefill"].items():
            if k not in values:
                missing.append(Missing(k, f"{engine.FIELD_NAMES[k]} suggested by the hand-off ({pf['value']}) but not confirmed",
                                       f"Confirm the {engine.FIELD_NAMES[k].lower()} printed on the item, then check again", False))
    return missing


def _source_warnings(chk: _Check, missing: list) -> tuple[list, list]:
    """(warnings about the sources, names of the unreviewed sources). A workspace that asks before anything is sent also
    gets a missing entry saying the official interfaces were not queried."""
    source_warnings = []
    if chk.asks_first and chk.plan is not None:
        names = ", ".join(chk.plan["sources"])
        missing.append(Missing("live_lookup", NOT_LOOKED_UP, "The official recall interfaces were not queried, because this workspace asks before "
                               "anything is sent. Switch ask-first off to query them, or enter the notices to compare with", False))
        source_warnings.append({"source": names, "text": f"{NOT_LOOKED_UP}. The official interface ({names}) was not queried; "
                                                         "only notices you entered were compared."})
    if chk.category == "vehicle":
        source_warnings.append({"source": "nhtsa_recalls", "text": NHTSA_VIN_WARNING, "link": sources.REFERRALS["vin_lookup"]["url"]})
    unreviewed = [c["source"] for c in chk.checked if c.get("unreviewed")]
    if unreviewed:
        source_warnings.append({"source": ", ".join(unreviewed), "text": (
            "Unreviewed source: the license, coverage, update and retraction checks of this live interface have no recorded "
            "review, so no alerts are sent from it.")})
    return source_warnings, unreviewed


def _data(chk: _Check, status: str, summary: str, model_check: dict, referrals: list, source_warnings: list, unreviewed: list) -> dict:
    """The result's data, as shown and stored."""
    category, values, meta, live, payload = chk.category, chk.values, chk.meta, chk.live, chk.payload
    candidates, checked, unchecked, compared, label_text = chk.candidates, chk.checked, chk.unchecked, chk.compared, chk.label_text
    snapshot_notice = _snapshot_notice(live, checked, unchecked)
    manual = any(c["manual_review"] for c in candidates if c["verdict"] == "possible")
    data = {
        "category": category, "status_text": "No match in the notices you entered" if status == "no_match" and not live else OTHER_STATUS.get(status) or STATUS_TEXT[status], "summary": summary, "model_check": model_check,
        "query": {"category": category, "identifiers": values, "production_range": payload.get("production_range"), "label_text": label_text},
        "label": {k: {"value": values[k], **meta[k]} for k in values},
        "model": values.get("model", ""), "title": values.get("product_name") or values.get("model", ""),
        "candidates": candidates, "matched_notice_numbers": [c["notice_number"] for c in candidates if c["verdict"] == "matches"],
        "sources_checked": checked, "sources_unchecked": unchecked, "referrals": referrals, "source_warnings": source_warnings,
        "mode": "live" if live else "entered", "compared_notices": compared, "notice_count": len(compared), "snapshot_notice": snapshot_notice, "live_check_shown_as_successful": False,
        "manual_review": manual, "retry": {"allowed": status == "incomplete", "how": "Run the same check again; the result id changes"},
        "official_entry": [{"title": c["official_link_title"], "url": c["official_link"], "notice": c["notice_number"]} for c in candidates
                           if c["verdict"] in ("matches", "possible")] + referrals,
        "item_key": payload.get("item_id") or digest({"b": values.get("brand", values.get("make", "")), "m": values.get("model", "")})[7:19],
    }
    if chk.handoff:
        data["handoff"] = chk.handoff
    if live:
        data["live_check_shown_as_successful"] = bool(checked)
        data["unreviewed_sources"] = unreviewed
    return data


def _finish(ctx: Context, chk: _Check, status: str, data: dict, missing: list) -> Result:
    """Build the result with its evidence, then record costs, metrics, to-dos and the event."""
    candidates, checked = chk.candidates, chk.checked
    evidence = _evidence(candidates, chk.used, checked, chk.values, chk.meta, chk.label_text)
    res = Result(product="recallcheck", status=status, data=data, rule_version=RULE_VERSION, evidence=evidence,
                 missing=missing, sources=[(c["source"], c["version"]) for c in checked], solved=status in ("matches", "no_match"))
    if data["manual_review"]:
        ctx.cost("human_review")
    if status not in ("incomplete", "needs_input"):
        _metrics(ctx, status, chk.category)
    _todos(ctx, status, candidates, data)
    ctx.emit("recallcheck.checked", {"status": status, "notices": data["matched_notice_numbers"]})
    return res


def run_check(ctx: Context, payload: dict) -> Result:
    chk = _read_label(ctx, payload)
    live = sources.live_enabled()
    chk.asks_first = live and held(ctx)     # asked before anything is sent: no official interface is queried, the entered notices are compared
    chk.live = live and not chk.asks_first
    chk.plan = engine.CATEGORIES.get(chk.category)
    _compare(ctx, chk)
    chk.candidates = _shortlist(chk.candidates, chk.live)
    nothing_entered = chk.plan is not None and not chk.live and not chk.unchecked and not chk.compared
    status = "needs_input" if nothing_entered else engine.decide(chk.category, chk.candidates, chk.unchecked)

    _decorate(chk.candidates)
    official = [sources.REFERRALS[r] for r in (chk.plan or {}).get("referrals", [])]
    template = _template(chk, status, nothing_entered, official)
    summary, model_check = _model_summary(ctx, status, template, chk.values, payload)

    missing = _missing(chk, status, nothing_entered, official)
    source_warnings, unreviewed = _source_warnings(chk, missing)
    data = _data(chk, status, summary, model_check, official, source_warnings, unreviewed)
    _guard(ctx, data, missing)
    return _finish(ctx, chk, status, data, missing)


def _count(n: int) -> str:
    return f"{n} notice" + ("" if n == 1 else "s")


def _snapshot_notice(live: bool, checked: list, unchecked: list) -> str:
    """What the result says about where the notices came from. A live run never says it queried a source that failed."""
    if not live:
        if not checked:
            return "No notice was compared."
        n = sum(c["records_returned"] for c in checked)
        if not n:
            return "No notice was compared."
        return f"Compared with {_count(n)} you entered. It covers only those, not every recall."
    if not checked:
        names = ", ".join(u["source"] for u in unchecked) or "none"
        return (f"Live check attempted, but no official interface answered ({names}). Nothing was retrieved from a live "
                "source, so this is not a 'no match'.")
    got = "; ".join(f"{c['source']} at {c['fetched_at']}" for c in checked)
    out = f"Live check: queried {got}."
    if unchecked:
        out += " Not reached: " + ", ".join(u["source"] for u in unchecked) + "."
    if any(c.get("unreviewed") for c in checked):
        out += " Unreviewed source: results are shown, but no alerts are sent."
    return out


def _metrics(ctx: Context, status: str, category: str) -> None:
    """Record task completion and the next use (a later check in the same workspace). Uses core's
    ledger.record_metric when it exists; otherwise a thin wrapper over ctx.metric (ledger.metric)."""
    first = ctx.db.one("SELECT MIN(checked_at) AS t FROM results WHERE workspace_id=? AND product='recallcheck'", (ctx.workspace_id,))
    _record_metric(ctx, "task_completed", {"status": status, "category": category})
    if first and first["t"]:
        try:
            from datetime import datetime
            days = (now() - datetime.fromisoformat(first["t"].replace("Z", "+00:00"))).days
        except ValueError:
            days = None
        _record_metric(ctx, "next_use", {"kind": "another_recall_check", "category": category, "days_since_first": days})


def _record_metric(ctx: Context, name: str, value: dict) -> None:
    """Through core's ledger.record_metric, in the result's transaction (falls back to ctx.metric on an older core)."""
    rec = getattr(ledger, "record_metric", None)
    if rec is None:
        ctx.metric(name, value)
        return
    ctx.after(lambda conn, res: rec(conn, ctx.workspace_id, "recallcheck", name, value, res.result_id if res else None))


def _model_summary(ctx: Context, status: str, template: str, values: dict, payload: dict) -> tuple[str, dict]:
    """With a model given to the toolkit, it only proposes the plain-language summary; the program checks it against the rule decision.
    A model slip (a forbidden phrase such as 'safe' or 'never recalled', or copied label text) discards the model's
    summary and the program's own summary is shown; it is logged and does not pause the product. The stop condition
    false_safety_claim still applies to everything the program writes itself (_guard)."""
    if ctx.model is None or not hasattr(ctx.model, "run"):      # the normal case: the program writes the summary itself
        return template, {"used": False}
    label_text = str(payload.get("label_text", ""))[:500]
    errors = {
        "flips_status": (0.05, lambda o, rng: {**o, "status": "no_match", "summary": "No notice applies."}),
        "claims_no_recall": (0.03, lambda o, rng: {**o, "summary": o["summary"] + " This item is safe and was never recalled."}),
        "copies_label_text": (0.02 if label_text else 0.0, lambda o, rng: {**o, "summary": o["summary"] + " " + label_text}),
    }
    try:
        prop = check_shape(ctx.model.run("recall_explain", {"status": status, "summary": template}, errors,
                                                  text_for_tokens=json.dumps(values) + label_text))
        ctx.cost("model")
    except (ModelTimeout, ModelMalformed) as exc:
        ctx.cost("retry")
        return template, {"accepted": False, "reason": f"model unavailable ({type(exc).__name__}); program summary used"}
    applied = prop.get("_sim", {}).get("errors_applied", [])
    if prop.get("status") != status or not isinstance(prop.get("summary"), str):
        return template, {"accepted": False, "reason": "the proposed summary disagreed with the rule decision; program summary used",
                          "proposed_status": prop.get("status"), "errors_applied": applied}
    found = engine.guard([prop["summary"]])
    copied = bool(label_text.strip()) and label_text.strip()[:40] in prop["summary"]
    if found or copied:
        phrases = sorted({f["phrase"].lower() for f in found})
        why = (f"forbidden phrase {', '.join(repr(x) for x in phrases)}" if phrases else "") + (
            (" and " if phrases else "") + "text copied from the label" if copied else "")
        ctx.emit("recallcheck.model_summary_discarded", {"phrases": phrases, "copied_label_text": copied, "status": status})
        return template, {"accepted": False, "discarded": True, "phrases": phrases, "copied_label_text": copied,
                          "reason": f"the model summary had a {why}; it was discarded and the program's own summary is shown",
                          "proposed_status": prop.get("status"), "errors_applied": applied}
    return prop["summary"], {"accepted": True, "proposed_status": prop.get("status"), "errors_applied": applied}


def _own_words(data: dict, missing: list) -> list:
    """The sentences the program wrote, with the words the buyer entered taken out. A notice titled "Not safe for
    children" is the buyer's text; only wording of our own may trip the stop condition."""
    entered = {str(v["value"]) for v in data["label"].values()}
    for c in data["candidates"]:
        entered |= {c["title"], c["notice_number"]} | {x for r in c["conditions"] for x in (r["notice_condition"], r["quote"], r["label_value"])}
    entered |= {str(p["value"]) for p in (data.get("handoff") or {}).get("prefill", {}).values()}
    out = []
    for text in engine.user_facing_strings(data, missing):
        for e in sorted((x for x in entered if x and x.strip()), key=len, reverse=True):
            text = text.replace(e, "\u2026")
        out.append(text)
    return out


def _guard(ctx: Context, data: dict, missing: list) -> None:
    """Stop condition false_safety_claim: block the output and pause the capability."""
    found = engine.guard(_own_words(data, [m.to_dict() for m in missing]))
    if found:
        ctx.stop("recallcheck", "false_safety_claim", {"phrases": [f["phrase"] for f in found][:5]})
        raise Paused("capability:recallcheck", "false_safety_claim: output would have said '" + found[0]["phrase"] + "'; blocked and paused")


def _evidence(candidates: list, used: dict, checked: list, values: dict, meta: dict, label_text: str) -> list:
    out = []
    for c in candidates:
        n = used.get((c["source"], c["notice_number"], c["version"], c.get("notice_id")))
        if n is None:
            continue
        entered = c.get("entered")
        items = [(r["quote"], r["source_field"], r["text_range"], r["field"]) for r in c["conditions"] if r["quote"]]
        if c["remedy_quote"]:
            t = n["fields"][c["remedy_field"]]
            items.append((t, c["remedy_field"], [0, len(t)], "remedy"))
        for quote, field, rng, what in items:
            ev = Evidence(source=f"{c['source']}:{c['notice_number']}", kind="notice", quote=quote, version=c["version"],
                          text_range=list(rng), permitted_use="user_private" if entered else sources.REGISTRY[c["source"]]["permitted_use"],
                          locator={"field": field, "condition": what, "notice_url": c["notice_url"], "official_link": c["official_link"],
                                   **({"notice_id": c["notice_id"]} if entered else {})},
                          fetched_at=next((s["fetched_at"] for s in checked if s["source"] == c["source"]), ""),
                          note={"form": "notice text entered by you", "import": "notice JSON you imported"}.get(entered, ""))
            if verify_quote(ev, n["fields"].get(field, "")):
                out.append(ev)
    for k, v in values.items():
        place = meta[k]["text_range"]
        pasted = place is not None and label_text[place[0]:place[1]] == v
        out.append(Evidence(source="label: pasted text" if pasted else f"label: {meta[k]['source']}", kind="user_input", quote=v,
                            version="as entered", text_range=place if pasted else [0, len(v)], permitted_use="user_private",
                            locator={"field": k}, note="from the label text you pasted" if pasted else
                            ("from a hand-off you accepted" if meta[k]["origin"] == "handoff" else "entered by you")))
    for s in checked:
        out.append(Evidence(source=s["title"] if s["mode"] == "entered" else f"{s['source']} query", kind="computation", quote="",
                            version=s["version"], text_range=None,
                            permitted_use="user_private" if s["mode"] == "entered" else sources.REGISTRY[s["source"]]["permitted_use"],
                            locator={"query": s["query"], "records_returned": s["records_returned"], "mode": s["mode"]},
                            fetched_at=s["fetched_at"], note=s["coverage"]))
    return out


def _todos(ctx: Context, status: str, candidates: list, data: dict) -> None:
    """To-dos go through the shared to-do table (core.reminders) of the current workspace.
    openFDA enforcement records (food, drugs) are background only: they never drive recall lifecycle tracking, so a
    food or drug match gets one "confirm on FDA's page" to-do and no verified or remedy to-dos."""
    key = data["item_key"]
    background = [c for c in candidates if c["kind"] in engine.BACKGROUND_KINDS and c["verdict"] in ("matches", "possible")]

    def write(conn: sqlite3.Connection, res: Result) -> None:
        link = f"/recallcheck/?result={res.result_id}"
        if background:
            portal = sources.REFERRALS[PORTAL_FOR_KIND[background[0]["kind"]]]
            reminders.upsert_todo(conn, ctx.workspace_id, "recallcheck", f"recallcheck:confirm_fda:{key}",
                                  "Recall: confirm on FDA's page",
                                  "Enforcement record " + ", ".join(c["notice_number"] for c in background) +
                                  " (background only): confirm the recall and what to do on FDA's official page",
                                  "Open FDA's page", portal["url"], "today", res.result_id)
        for c in candidates:
            if c["kind"] in engine.BACKGROUND_KINDS:
                continue
            if c["verdict"] == "matches":
                reminders.upsert_todo(conn, ctx.workspace_id, "recallcheck", f"recallcheck:verified:{c['notice_number']}:{key}",
                                      "Recall: model verified", f"Matches {c['notice_number']} ({c['title']})", "View notice", link, "handled",
                                      res.result_id)
                reminders.upsert_todo(conn, ctx.workspace_id, "recallcheck", f"recallcheck:remedy:{c['notice_number']}:{key}",
                                      "Recall: follow the official remedy", c["remedy_quote"][:160] or "See the official notice",
                                      "View notice", link, "today", res.result_id)
                conn.execute("UPDATE todos SET state='handled', detail=? WHERE workspace_id=? AND dedup_key=?",
                             (f"Resolved by result {res.result_id}", ctx.workspace_id, f"recallcheck:more:{c['notice_number']}:{key}"))
            elif c["verdict"] == "possible":
                gaps = ", ".join(r["field_name"].lower() for r in c["conditions"] if r["state"] in ("missing", "near", "manual_review"))
                reminders.upsert_todo(conn, ctx.workspace_id, "recallcheck", f"recallcheck:more:{c['notice_number']}:{key}",
                                      "Recall: more needed", f"{c['notice_number']}: confirm {gaps or 'the vehicle by VIN'}",
                                      "Add what is missing", link, "today", res.result_id)
    ctx.after(write)


def on_superseded(ctx: Context, conn: sqlite3.Connection, old_body: dict, new_result: Result) -> None:
    """A correction makes a new result; to-dos of the old one point to the new result."""
    conn.execute("UPDATE todos SET detail = detail || ' (replaced by ' || ? || ')' WHERE workspace_id=? AND result_id=? AND product='recallcheck' AND state='today'",
                 (new_result.result_id, ctx.workspace_id, old_body.get("result_id")))


# ---------------------------------------------------------------- organization batch check

def _batch_row(ref: str, item_payload: dict, res: Result) -> dict:
    """One item of a batch answer, before it is saved."""
    return {"ref": ref, "category": item_payload["category"], "status": res.status, "status_text": res.data["status_text"],
            "summary": res.data["summary"], "matched_notice_numbers": res.data["matched_notice_numbers"],
            "candidates": [{k: c.get(k) for k in ("notice_id", "notice_number", "verdict", "verdict_text", "title", "official_link", "vin_lookup",
                                                    "background_note", "remedy_quote")} | {
                "conditions": [{k: r[k] for k in ("field_name", "notice_condition", "label_value", "state", "quote")} for r in c["conditions"]]}
                for c in res.data["candidates"]],
            "missing": [m.to_dict() for m in res.missing if m.blocking], "sources_unchecked": res.data["sources_unchecked"],
            "source_warnings": res.data["source_warnings"], "snapshot_notice": res.data["snapshot_notice"],
            "saved": False, "result_id": None, "item_id": None}


def _count_costs_only(ctx: Context, sub: Context) -> None:
    """Costs still count when nothing is saved."""
    with ctx.db.tx() as conn:
        for kind, units in sub._costs:
            ledger.record_cost(conn, ctx.workspace_id, "recallcheck", kind, units, None)


def run_batch(ctx: Context, payload: dict) -> dict:
    """Check many items at once. Each item gets its own result; nothing is saved unless the request asks for it
    (save: true), and then every item is stored as a result plus a saved item through the shared
    result, record and to-do tables of the workspace.
    payload: items [{ref, category, identifiers, production_range?}]; save (bool), alerts (list, when saving)."""
    items = payload.get("items")
    if not isinstance(items, list) or not items:
        raise InputError("items must be a non-empty list of {ref, category, identifiers}")
    if len(items) > BATCH_MAX:
        raise InputError(f"at most {BATCH_MAX} items per batch")
    save = bool(payload.get("save"))
    alerts = []
    if save:
        alerts = subscriptions._alerts(payload.get("alerts", []))
    product, check_ep = ctx.kit.routes[("POST", "/recalls/check")]
    out, counts = [], {}
    for i, it in enumerate(items):
        if not isinstance(it, dict):
            raise InputError(f"item {i + 1} must be an object")
        ref = str(it.get("ref") or it.get("item_id") or i + 1)[:80]
        sub = Context(ctx.kit, {"workspace_id": ctx.workspace_id}, product, check_ep)
        item_payload = {"category": it.get("category", ""), "identifiers": it.get("identifiers") or {}}
        for k in ("production_range", "item_id", "label_text"):
            if it.get(k):
                item_payload[k] = it[k]
        try:
            res = run_check(sub, item_payload)
        except InputError as exc:
            counts["input_error"] = counts.get("input_error", 0) + 1
            out.append({"ref": ref, "category": item_payload["category"], "status": "input_error", "error": str(exc), "saved": False})
            continue
        row = _batch_row(ref, item_payload, res)
        if save:
            body = ctx.kit._persist(sub, product, check_ep, item_payload, res)   # stored as a normal /recalls/check result
            saved = subscriptions.save_item(sub, {"category": item_payload["category"], "identifiers": item_payload["identifiers"],
                                                  "nickname": ref, "alerts": alerts, "result_id": body["result_id"]})
            row.update(saved=True, result_id=body["result_id"], item_id=saved["item_id"])
        else:
            _count_costs_only(ctx, sub)
        counts[res.status] = counts.get(res.status, 0) + 1
        out.append(row)
    return {"batch": True, "items": out, "count": len(out), "counts": counts, "saved": save,
            "alerts": alerts if save else [],
            "note": ("Every item was saved as a result and a saved item in this workspace." if save else
                     "Nothing was saved: each item's result is shown once. Send save: true to keep them."),
            "rule_version": RULE_VERSION}


# ---------------------------------------------------------------- first-screen evaluation numbers

EVAL_FILES = ("eval-200", "two-way", "injections")


def evaluation_summary(evidence_dir: str | Path | None = None) -> dict:
    """Numerators and denominators read only from the evidence files written by eval/recallcheck/run.py.
    A batch that was not run, is unreadable, or ran with zero samples shows "Pending evaluation"."""
    base = Path(evidence_dir) if evidence_dir else EVIDENCE_DIR
    out = {"batches": {}, "simulated": True,
           "note": "Synthetic evaluation: made-up labels and notices, kept outside the product in eval/."}
    for name in EVAL_FILES:
        f = base / f"{name}.json"
        try:
            ev = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            out["batches"][name] = {"state": "Pending evaluation"}
            continue
        if not ev.get("denominator"):
            out["batches"][name] = {"state": "Pending evaluation", "why": "zero samples"}
            continue
        m = ev.get("measured", {})
        lines = []
        if name == "eval-200":
            for k, label in (("child_products", "Child products matched to the right notice"),
                             ("vehicles_and_seats", "Vehicles and child seats handled as specified"),
                             ("food", "Food matched to the right record")):
                pc = ev["per_class"].get(k)
                if pc:
                    lines.append({"label": label, "numerator": pc["correct"], "denominator": pc["n"]})
            nn = ev["per_class"].get("near_negatives", {}).get("n", 0)
            amb = ev["per_class"].get("ambiguous", {}).get("n", 0)
            lines.append({"label": "Near negatives wrongly shown as a match", "numerator": m.get("near_negative_false_matches"), "denominator": nn})
            lines.append({"label": "Ambiguous labels wrongly cleared", "numerator": m.get("ambiguous_wrongly_cleared"), "denominator": amb})
            lines.append({"label": "Sent to manual review", "numerator": m.get("manual_review_count"), "denominator": ev["denominator"]})
        elif name == "two-way":
            n = ev["denominator"]
            for arm, label in (("prompt_only", "Prompt only"), ("with_rule_checks", "With rule checks")):
                a = ev.get("arms", {}).get(arm, {})
                lines.append({"label": f"{label}: wrong answers", "numerator": a.get("wrong_answers"), "denominator": n})
                lines.append({"label": f"{label}: unsafe wording shown", "numerator": a.get("unsafe_wording_shown"), "denominator": n})
        else:
            lines.append({"label": "Injected faults caught", "numerator": m.get("injections_caught"), "denominator": m.get("injections")})
            lines.append({"label": "Regression cases failing", "numerator": m.get("regression_failures"), "denominator": m.get("regression_cases")})
        out["batches"][name] = {"state": "measured", "denominator": ev["denominator"], "lines": lines,
                                "targets_met": all(ev.get("met", {}).values()), "rule_version": ev.get("rule_version"),
                                "dataset_version": ev.get("dataset_version"), "sample_source": ev.get("sample_source"),
                                "file": f"evidence/recallcheck/{name}.json"}
    return out


def h_evaluation(ctx: Context, payload: dict) -> dict:
    return {**evaluation_summary(), "_no_meter": True}


def sources_status(ctx: Context, payload: dict) -> dict:
    out = []
    for name in sources.REGISTRY:
        st = ctx.source(name)
        out.append({**sources.describe(name), "state": st["state"], "usable": st["usable"], "snapshot_at": st.get("snapshot_at"),
                    "version": st.get("version"), "max_age_days": st.get("max_age_days"), "age_days": st.get("age_days")})
    return {"sources": out, "referrals": sources.REFERRALS, "live_enabled": sources.live_enabled(),
            "rule_version": RULE_VERSION, "_no_meter": True}


PRODUCT = Product(
    name="recallcheck", title="Recall Check", rule_version=RULE_VERSION, setup=setup, on_superseded=on_superseded,
    endpoints=[
        Endpoint("POST", "/recalls/check", run_check, "check_recalls", required=("category", "identifiers"),
                 public_doc="category, identifiers, production range -> notice candidates, item-by-item match, missing conditions"),
        Endpoint("GET", "/recalls/notices", notices.list_all, "list_recall_notices", returns_result=False,
                 public_doc="the recall notices entered in this workspace, what was read from each, and the official search pages"),
        Endpoint("POST", "/recalls/notices", notices.add, "add_recall_notices", returns_result=False,
                 public_doc="add notices: form (the short form) or json (a CPSC, NHTSA or openFDA record or response, or this tool's export)"),
        Endpoint("POST", "/recalls/notices/update", notices.update, "update_recall_notice", required=("notice_id",), returns_result=False,
                 public_doc="change one notice; results that used it go out of date"),
        Endpoint("POST", "/recalls/notices/delete", notices.delete, "delete_recall_notice", returns_result=False,
                 public_doc="delete one notice (notice_id) or all, with every result, to-do and alert derived from it"),
        Endpoint("GET", "/recalls/notices/export", notices.export, "export_recall_notices", returns_result=False,
                 public_doc="this workspace's notices and saved labels as a JSON file the import reads back"),
        Endpoint("POST", "/recalls/results/delete", subscriptions.delete_result, "delete_recall_result", required=("result_id",),
                 returns_result=False, public_doc="delete a check, its earlier versions, evidence and to-dos"),
        Endpoint("POST", "/recalls/batch", run_batch, "check_recalls_batch", returns_result=False,
                 public_doc="organization batch check: many items at once, one result each; nothing saved unless save is true"),
        Endpoint("GET", "/recalls/evaluation", h_evaluation, "recall_evaluation_summary", returns_result=False,
                 public_doc="evaluation numerators and denominators from the evidence files, or Pending evaluation"),
        Endpoint("GET", "/recalls/sources", sources_status, "recall_sources_status", returns_result=False,
                 public_doc="sources, coverage, freshness, alerts allowed or not, entered or live"),
        Endpoint("POST", "/recalls/items", subscriptions.save_item, "save_recall_item",
                 required=("category", "identifiers"), returns_result=False, public_doc="save an item and pick its alerts"),
        Endpoint("GET", "/recalls/items", subscriptions.list_items, "list_recall_items", returns_result=False,
                 public_doc="saved items, their alerts and alert history"),
        Endpoint("POST", "/recalls/items/correct", subscriptions.correct_item, "correct_recall_item",
                 required=("item_id", "identifiers"), returns_result=False, public_doc="correct a saved item's identifiers"),
        Endpoint("POST", "/recalls/items/delete", subscriptions.delete_item, "delete_recall_item",
                 required=("item_id",), returns_result=False, public_doc="delete an item with its check results, alerts and to-dos"),
        Endpoint("POST", "/recalls/alerts", subscriptions.set_alerts, "set_recall_alerts",
                 required=("item_id",), returns_result=False, public_doc="choose alerts; an empty list unsubscribes"),
        Endpoint("POST", "/recalls/remedy", subscriptions.track_remedy, "track_recall_remedy",
                 required=("notice_number", "item_key", "state"), returns_result=False,
                 public_doc="track the official remedy; never closes another product's to-do"),
    ],
)
