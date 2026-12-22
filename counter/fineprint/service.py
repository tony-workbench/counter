"""Fine Print service: endpoints behind the toolkit gateway.

Main interface: POST /clauses/review, purpose "review_clauses"
  input:  {"text": "<the contract, pasted>", "title": "..."}  (or "document_ref": "doc_...", "page_range": "1-10")
  output: a Result whose data lists unread pages first, then clause cards with exact quote locations (page, line,
          column, character range), conditions, exceptions, conflicts, missing attachments and questions.

Other endpoints: register or add pages, list your documents, compare two versions, batch review, export questions
(Markdown and JSON), delete a document and everything derived from it, contract reminder with .ics export, one JSON
file with all your documents (export and import), and the optional link to a subscription record you enter yourself.
"""
from __future__ import annotations

import json
import sqlite3

from ..core import dossier, ledger
from ..core.db import RECORD_COLUMNS
from ..core.dossier import HANDOFF_COLUMNS
from ..core.envelope import Evidence, Missing, Result, verify_quote
from ..core.ids import now_iso
from ..core.kit import Context, Endpoint, InputError, Product
from . import engine, rules, store, textdoc
from .purge import (LINK_CONTRACT_FIELDS, LINKED_KINDS, _doc_result_ids, _linked, h_purge,  # noqa: F401
                    remaining_traces)

NAME = store.NAME
RULE_VERSION = engine.RULE_VERSION
FORMAT = "fineprint/1"
MAX_IMPORT = 50
# every column of the results table, in the table's own order
RESULT_COLUMNS = ("result_id, workspace_id, product, status, rule_version, checked_at, input_digest, input_json, body_json, supersedes, "
                  "stale, stale_reason, frozen, dossier_id, solved")
DOC_TYPE_LABEL = {"service_contract": "Service contract", "gym_membership": "Gym membership", "service_plan": "Service plan",
                  "software_subscription": "Software subscription", "lease": "Lease", "contract": "Contract"}


# ---------------------------------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------------------------------

def _ensure_doc(ctx: Context, payload: dict) -> str:
    if payload.get("document_ref"):
        return payload["document_ref"]
    if payload.get("document") or payload.get("pages") or payload.get("text") or payload.get("file_base64"):
        if payload.get("document") is not None and not isinstance(payload["document"], dict):
            raise InputError("document must be an object with the contract's text or pages")
        src = dict(payload.get("document") or {})
        for k in ("pages", "text", "file_base64", "filename", "title", "doc_type", "version_label"):
            if k in payload and k not in src:
                src[k] = payload[k]
        return store.register(ctx, src)["document_ref"]
    raise InputError("paste the contract text (or send a document_ref)")


def rule_switch(clause_type: str) -> str:
    """Switch name that turns one clause-type check off on its own."""
    return f"rule:fineprint.{clause_type}"


def _evidence(rec: dict, version: dict, doc: textdoc.Doc, items: list) -> tuple:
    """Turn engine evidence into envelope Evidence. Every quote is re-verified against the document text."""
    body = rec["body"]
    out, remap, dropped = [], {}, 0
    for i, e in enumerate(items):
        loc = dict(e["locator"])
        loc["role"] = e["role"]
        note = e.get("note") or ""
        ev = Evidence(source=f"fineprint:{body['document_ref']}", kind="document", quote=e["quote"],
                      version=f"{body['document_ref']}@v{version['version']}:{version['digest'][:19]}",
                      text_range=list(e["text_range"]), permitted_use=body.get("permitted_use", "user_private"), locator=loc, note=note)
        if verify_quote(ev, doc.text):
            remap[i] = len(out)
            out.append(ev)
        else:
            dropped += 1
    return out, remap, dropped


def _remap(obj: object, remap: dict) -> None:
    """Rewrite every "evidence" index under `obj` to the index the same evidence has after verification."""
    if isinstance(obj, list):
        for x in obj:
            _remap(x, remap)
        return
    if not isinstance(obj, dict):
        return
    for k, v in list(obj.items()):
        if k != "evidence":
            _remap(v, remap)
        elif isinstance(v, list):
            obj[k] = [remap[i] for i in v if i in remap]
        elif isinstance(v, int):
            obj[k] = remap.get(v, -1)


def _run_review(ctx: Context, ref: str, payload: dict) -> dict:
    """Load the stored pages (with any page text you corrected) and run the clause rules on the requested pages."""
    rec, version, doc = store.load_doc(ctx, ref, payload.get("version"), payload.get("page_text_corrections"))
    try:
        pages = textdoc.parse_page_range(payload.get("page_range"), doc.page_count())
    except ValueError as exc:
        raise InputError(str(exc)) from exc
    rev = engine.review(doc, ",".join(map(str, pages)), inputs=payload)
    return {"rec": rec, "version": version, "doc": doc, "rev": rev, "pages": pages}


def _stop_on_forged_quote(ctx: Context, body: dict, cards: list, doc: textdoc.Doc) -> None:
    """Stop condition: a card whose quote is not exactly in the stored text is a forged quote. The checks before
    should make this impossible; if it ever happens the capability is paused and nothing is shown."""
    for c in cards:
        if not c.get("evidence") or not c.get("quote") or c["quote"] not in doc.text:
            ctx.stop(NAME, "forged_quote", {"document_ref": body["document_ref"], "card_id": c.get("card_id"), "type": c.get("type")})
            raise InputError("a clause quote could not be matched to the document text; Fine Print is paused for review")


def _drop_switched_off(ctx: Context, rev: dict, cards: list, negated: list, missing: list) -> tuple[list, list]:
    """Leave out the clause types the operator switched off and say so; returns the cards and negated cards kept."""
    switched_off = [t for t in rules.CLAUSE_TYPES if not ctx.enabled(rule_switch(t))]
    if switched_off:
        off_ids = {c["card_id"] for c in cards if c["type"] in switched_off}
        cards = [c for c in cards if c["card_id"] not in off_ids]
        negated = [c for c in negated if c.get("type") not in switched_off]
        rev["questions"] = [q for q in rev["questions"] if q.get("card_id") not in off_ids]
        for t in switched_off:
            missing.append(Missing(f"rule.{t}", f"the {rules.TYPE_LABELS.get(t, t)} check is switched off by the operator",
                                   "This clause type was not checked; read the document yourself or try again later", False))
    return cards, negated


def _missing_from_review(rev: dict, reg: list, cards: list, missing: list) -> None:
    """What the review still needs: unread pages, sections and attachments not given, and dates for reminders."""
    for p in rev["unread_pages"]:
        row = next((r for r in reg if r["page"] == p), None)
        if row is None or row["read"]:
            why = f"the document says it has {rev['stated_page_count']} pages and this one was not given"
        else:
            why = "the page was not supplied" if row["kind"] == "missing" else "the page has no text"
        missing.append(Missing(f"page_{p}", f"page {p} was not read: {why}", f"Paste the text of page {p} and run the review again", True))
    for m in rev["missing_sections"]:
        missing.append(Missing(f"section_{m['section']}", m["note"], f"Paste {m['label']} and run the review again", True))
    for m in rev["missing_attachments"]:
        missing.append(Missing(m["label"], m["note"], f"Paste {m['label']} and run the review again", True))
    for c in cards:
        rp = c.get("reminder_plan") or {}
        if rp.get("status") == "needs_date":
            anchor = ((c["checks"].get("days_ahead") or {}).get("anchor") or "renewal")
            missing.append(Missing(f"{c['card_id']}.anchor_date", rp["why"], f"Enter the date of the {anchor} so a reminder can be set", False))


def _user_evidence(payload: dict) -> list:
    """Evidence for what the user entered: a renewal date and corrected page text."""
    user_ev = []
    if payload.get("renewal_date"):
        user_ev.append(Evidence(source="user", kind="user_input", quote=f"renewal_date={payload['renewal_date']}", version="user-entered",
                                text_range=None, permitted_use="user_private", locator={"field": "renewal_date"}, note="date entered by the user"))
    for pg, txt in (payload.get("page_text_corrections") or {}).items():
        user_ev.append(Evidence(source="user", kind="user_input", quote=f"page {pg} text corrected", version="user-entered",
                                text_range=None, permitted_use="user_private", locator={"page": int(pg), "field": "page_text"},
                                note="page text corrected by you"))
    return user_ev


def _review_todos(ctx: Context, body: dict, rev: dict) -> None:
    """One to-do for each missing attachment, section not given and unread page."""
    title = body.get("title") or DOC_TYPE_LABEL.get(body.get("doc_type"), "Contract")
    for m in rev["missing_attachments"]:
        ctx.todo(f"fp:{body['document_ref']}:att:{m['label']}", f"{title} · missing {m['label']}", m["note"], "Add it",
                 f"/?doc={body['document_ref']}&add=1")
    for m in rev["missing_sections"]:
        ctx.todo(f"fp:{body['document_ref']}:sec:{m['section']}", f"{title} · {m['label']} not given", m["note"], "Add it",
                 f"/?doc={body['document_ref']}&add=1")
    for p in rev["unread_pages"]:
        ctx.todo(f"fp:{body['document_ref']}:page:{p}", f"{title} · page {p} not read", f"Paste the text of page {p} and run the review again.",
                 "Add the page", f"/?doc={body['document_ref']}&add=1")


def _review_summary(rev: dict, cards: list, pages: list) -> str:
    return (f"{len(cards)} clause(s) to check in {len(pages)} page(s)"
            + (f"; pages not read: {', '.join(map(str, rev['unread_pages']))}" if rev["unread_pages"] else "")
            + (f"; sections not given: {', '.join(m['section'] for m in rev['missing_sections'])}" if rev["missing_sections"] else "")
            + (f"; missing: {', '.join(m['label'] for m in rev['missing_attachments'])}" if rev["missing_attachments"] else "") + ".")


def _result_from_review(ctx: Context, run: dict, payload: dict) -> Result:
    rec, version, doc, rev = run["rec"], run["version"], run["doc"], run["rev"]
    body = rec["body"]
    evidence, remap, dropped = _evidence(rec, version, doc, rev["evidence"])
    cards, negated = rev["cards"], rev["negated"]
    for coll in (cards, negated, rev["conflicts"], rev["missing_attachments"], rev["missing_sections"]):
        _remap(coll, remap)
    missing = []
    _stop_on_forged_quote(ctx, body, cards, doc)
    cards, negated = _drop_switched_off(ctx, rev, cards, negated, missing)
    reg = [p.register_row() for p in doc.pages]
    _missing_from_review(rev, reg, cards, missing)
    user_ev = _user_evidence(payload)
    ver_log = {"clauses_from_rule_scan": len(cards) + len(negated), "dropped_unverified_evidence": dropped, "quotes_shown_not_verbatim": 0}
    processing = {"pages_requested": run["pages"], "note": "Every clause comes from the rules reading your text; nothing is sent anywhere."}
    _review_todos(ctx, body, rev)
    by_type = {t: sum(1 for c in cards if c["type"] == t) for t in rules.CLAUSE_TYPES}
    data = {"document_ref": body["document_ref"], "document_title": body["title"], "document_version": version["version"],
            "document_version_id": f"{body['document_ref']}@v{version['version']}",
            "doc_type": body.get("doc_type"), "summary": _review_summary(rev, cards, run["pages"]), "unread_pages": rev["unread_pages"],
            "page_register": reg,
            "pages_reviewed": rev["pages_reviewed"], "pages_not_requested": rev["pages_not_requested"],
            "cards": cards, "negated": negated, "conflicts": rev["conflicts"], "missing_attachments": rev["missing_attachments"],
            "missing_sections": rev["missing_sections"], "stated_page_count": rev["stated_page_count"],
            "questions": rev["questions"], "counts_by_type": by_type, "verification": ver_log, "processing": processing,
            "billing": engine.billing(doc.page_count()), "disclaimer": engine.DISCLAIMER,
            "inputs": {k: payload[k] for k in ("renewal_date", "page_range") if payload.get(k)}}
    res = Result(NAME, rev["status"], data, RULE_VERSION, evidence=evidence + user_ev, missing=missing,
                 sources=[("fineprint-rules", RULE_VERSION), (f"document:{body['document_ref']}", f"v{version['version']}:{version['digest'][:19]}")],
                 solved=bool(cards) and not rev["unread_pages"] and not rev["missing_sections"])
    _review_metrics(ctx, rev["status"], len(run["pages"]))
    return res


def record_metric(ctx: Context, kind: str, value: dict) -> None:
    """The product metrics, with the shared ledger's standard kinds (completion, next_use, payment, refund; the names of
    counter.core.ledger.record_metric), written in this result's transaction by ctx.metric, the in-handler form of
    record_metric. Values never hold a document reference or contract text: the metrics table is kept after a purge."""
    ctx.metric(ledger.METRIC_ALIASES.get(kind, kind), value)


def _review_metrics(ctx: Context, status: str, pages: int) -> None:
    record_metric(ctx, "completion", {"kind": "review", "status": status, "pages": pages})
    if getattr(ctx, "supersedes", None):
        return   # a correction re-runs the rules on the same document: neither a new use nor a new document
    earlier = ctx.db.one("SELECT COUNT(*) n FROM results WHERE workspace_id=? AND product=?", (ctx.workspace_id, NAME))["n"]
    if earlier:
        record_metric(ctx, "next_use", {"kind": "review", "earlier_results": earlier})


# ---------------------------------------------------------------------------------------------------
# handlers
# ---------------------------------------------------------------------------------------------------

def h_register(ctx: Context, payload: dict) -> dict:
    return store.register(ctx, payload)


def h_review(ctx: Context, payload: dict) -> Result:
    ref = _ensure_doc(ctx, payload)
    # store the reference, not the inline document, so a correction reruns on the same stored pages
    payload["document_ref"] = ref
    for k in ("document", "pages", "text", "file_base64", "filename"):
        payload.pop(k, None)
    run = _run_review(ctx, ref, payload)
    return _result_from_review(ctx, run, payload)


def h_document(ctx: Context, payload: dict) -> dict:
    rec = store.load_record(ctx, payload["document_ref"])
    out = store.view(rec["body"], rec["record_id"])
    rec2, v, doc = store.load_doc(ctx, payload["document_ref"], payload.get("version"))
    out["pages"] = [{"page": p.number, "kind": p.kind, "read": p.read,
                     "range": doc.spans.get(p.number), "note": p.note} for p in doc.pages]
    out["text"] = doc.text
    out["versions"] = [{"version": x["version"], "label": x["label"], "created_at": x["created_at"]} for x in rec["body"]["versions"]]
    out["_no_meter"] = True
    return out


def h_compare(ctx: Context, payload: dict) -> Result:
    a = payload.get("a") or {}
    b = payload.get("b") or {}
    if isinstance(a, str):
        a = {"document_ref": a}
    if isinstance(b, str):
        b = {"document_ref": b}
    if payload.get("document_ref_a"):
        a = {"document_ref": payload["document_ref_a"], "version": payload.get("version_a")}
    if payload.get("document_ref_b"):
        b = {"document_ref": payload["document_ref_b"], "version": payload.get("version_b")}
    if not (a and b):
        raise InputError("send two versions: a and b (document_ref and optional version, or pasted text)")
    ref_a, ref_b = _ensure_doc(ctx, dict(a)), _ensure_doc(ctx, dict(b))
    run_a = _run_review(ctx, ref_a, {"version": a.get("version")})
    run_b = _run_review(ctx, ref_b, {"version": b.get("version")})
    cmp = engine.compare(run_a["doc"], run_a["rev"], run_b["doc"], run_b["rev"])
    ev_a, remap_a, d_a = _evidence(run_a["rec"], run_a["version"], run_a["doc"], run_a["rev"]["evidence"])
    ev_b, remap_b, d_b = _evidence(run_b["rec"], run_b["version"], run_b["doc"], run_b["rev"]["evidence"])
    off = len(ev_a)
    for row in cmp["clauses"]:
        if row["a"]:
            row["a"]["evidence"] = remap_a.get(row["a"]["evidence"], -1)
        if row["b"]:
            row["b"]["evidence"] = remap_b.get(row["b"]["evidence"], -1) + off if row["b"]["evidence"] in remap_b else -1
    used = sorted({row["a"]["evidence"] for row in cmp["clauses"] if row["a"] and row["a"]["evidence"] >= 0} |
                  {row["b"]["evidence"] for row in cmp["clauses"] if row["b"] and row["b"]["evidence"] >= 0})
    allev = ev_a + ev_b
    keep = {old: i for i, old in enumerate(used)}
    for row in cmp["clauses"]:
        for side in ("a", "b"):
            if row[side]:
                row[side]["evidence"] = keep.get(row[side]["evidence"], -1)
    for tc in cmp["text_changes"]:
        for side, doc in (("a", run_a["doc"]), ("b", run_b["doc"])):
            for item in tc[side]:
                item["locator"] = doc.locate(item["range"][0], item["range"][1])
    changed = [r for r in cmp["clauses"] if r["change"] != "unchanged"]
    status = "to_verify" if changed else "to_check"
    data = {"a": {"document_ref": ref_a, "title": run_a["rec"]["body"]["title"], "version": run_a["version"]["version"],
                  "unread_pages": run_a["rev"]["unread_pages"]},
            "b": {"document_ref": ref_b, "title": run_b["rec"]["body"]["title"], "version": run_b["version"]["version"],
                  "unread_pages": run_b["rev"]["unread_pages"]},
            "clauses": cmp["clauses"], "text_changes": cmp["text_changes"], "summary": cmp["summary"],
            "headline": " ".join(r["detail"] if r["detail"].endswith(".") else r["detail"] + "." for r in changed) or "No clause changed between the two versions.",
            "next_step": "Check the changed clauses yourself before you rely on the new version. Paying and signing are your decision.",
            "disclaimer": engine.DISCLAIMER}
    return Result(NAME, status, data, RULE_VERSION, evidence=[allev[i] for i in used], missing=[],
                  sources=[("fineprint-rules", RULE_VERSION), (f"document:{ref_a}", f"v{run_a['version']['version']}"),
                           (f"document:{ref_b}", f"v{run_b['version']['version']}")], solved=True)


def h_batch(ctx: Context, payload: dict) -> Result:
    refs = list(payload.get("document_refs") or [])
    if not refs:
        raise InputError("send document_refs to review several documents")
    if len(refs) > 20:
        raise InputError("at most 20 documents per batch")
    rows, evidence, missing = [], [], []
    for ref in refs:
        run = _run_review(ctx, ref, {})
        rev = run["rev"]
        ev, remap, _ = _evidence(run["rec"], run["version"], run["doc"], rev["evidence"])
        cards = []
        for c in rev["cards"]:
            idx = remap.get(c["evidence"][0])
            if idx is None:
                continue
            evidence.append(ev[idx])
            cards.append({"card_id": c["card_id"], "type": c["type"], "type_label": c["type_label"], "status": c["status"], "page": c["page"],
                          "summary": c["summary"], "ask_next": c["ask_next"], "evidence": len(evidence) - 1})
        for p in rev["unread_pages"]:
            missing.append(Missing(f"{ref}.page_{p}", f"page {p} of {run['rec']['body']['title']} was not read", f"Paste the text of page {p}", True))
        for m in rev["missing_sections"]:
            missing.append(Missing(f"{ref}.section_{m['section']}", f"{m['label']} of {run['rec']['body']['title']} was not given", f"Paste {m['label']}", True))
        rows.append({"document_ref": ref, "title": run["rec"]["body"]["title"], "status": rev["status"], "pages": run["doc"].page_count(),
                     "unread_pages": rev["unread_pages"], "missing_sections": [m["section"] for m in rev["missing_sections"]],
                     "missing_attachments": [m["label"] for m in rev["missing_attachments"]],
                     "counts_by_type": {t: sum(1 for c in rev["cards"] if c["type"] == t) for t in rules.CLAUSE_TYPES}, "cards": cards,
                     "questions": len(rev["questions"])})
    order = ["partial", "to_verify", "to_confirm", "to_check", "no_flags"]
    status = min((r["status"] for r in rows), key=lambda s: order.index(s) if s in order else 9)
    data = {"documents": rows, "summary": f"{len(rows)} documents, {sum(len(r['cards']) for r in rows)} clauses to check.",
            "disclaimer": engine.DISCLAIMER}
    record_metric(ctx, "completion", {"kind": "batch", "documents": len(rows)})
    earlier = ctx.db.one("SELECT COUNT(*) n FROM results WHERE workspace_id=? AND product=?", (ctx.workspace_id, NAME))["n"]
    if earlier:
        record_metric(ctx, "next_use", {"kind": "batch", "earlier_results": earlier})
    return Result(NAME, status, data, RULE_VERSION, evidence=evidence, missing=missing,
                  sources=[("fineprint-rules", RULE_VERSION)] + [(f"document:{r}", "latest") for r in refs], solved=True)


def _stored_result(ctx: Context, result_id: str) -> dict:
    row = ctx.db.one(f"SELECT {RESULT_COLUMNS} FROM results WHERE result_id=? AND workspace_id=? AND product=?", (result_id, ctx.workspace_id, NAME))
    if row is None:
        raise PermissionError("no such Fine Print result in this workspace")
    body = json.loads(row["body_json"])
    body["stale"] = bool(row["stale"])
    return body


def h_export(ctx: Context, payload: dict) -> dict:
    res = _stored_result(ctx, payload["result_id"])
    d = res["data"]
    if "cards" not in d:
        raise InputError("this result has no question list (export works on a review result)")
    fmt = payload.get("format", "both")
    ver = d.get("document_version_id", "")
    md = engine.questions_markdown(d.get("document_title", ""), d, d.get("document_ref", ""), ver)
    js = {"product": NAME, "result_id": res["result_id"], "rule_version": res["rule_version"], "checked_at": res["checked_at"],
          "document_ref": d.get("document_ref"), "document_version": ver, "unread_pages": d.get("unread_pages", []),
          "missing_sections": [m["section"] for m in d.get("missing_sections", [])],
          "stale": res.get("stale", False), "disclaimer": engine.DISCLAIMER,
          "questions": [{**q, "quote": next((c["quote"] for c in d["cards"] if c["card_id"] == q["card_id"]), None)} for q in d["questions"]]}
    out = {"result_id": res["result_id"], "format": fmt, "filename": f"questions-{d.get('document_ref', 'doc')}.md"}
    if fmt in ("markdown", "both"):
        out["markdown"] = md
    if fmt in ("json", "both"):
        out["json"] = js
    return out


def _reminder_card(d: dict, card_id: str | None) -> dict:
    """The card a reminder is for: the one named, else the first notice card that states a notice period."""
    card = next((c for c in d.get("cards", []) if c["card_id"] == card_id), None)
    if card is None:
        cands = [c for c in d.get("cards", []) if c["type"] in ("cancellation", "auto_renewal") and (c["checks"].get("days_ahead") or {}).get("value")]
        if not cands:
            raise InputError("no cancellation or renewal notice card with a notice period in this result")
        card = cands[0]
    return card


def h_reminder(ctx: Context, payload: dict) -> Result:
    """Contract reminder from a card. No firm reminder without a date basis: needs the user's date and confirmation."""
    res = _stored_result(ctx, payload["result_id"])
    if res.get("stale"):
        raise InputError("this result was replaced; use the newest result")
    d = res["data"]
    card = _reminder_card(d, payload.get("card_id"))
    da = card["checks"].get("days_ahead") or {}
    anchor_date = payload.get("anchor_date") or payload.get("renewal_date")
    rec, version, doc = store.load_doc(ctx, d["document_ref"], d.get("document_version"))
    src_ev = res["evidence"][card["evidence"][0]]
    ev = Evidence.from_dict(src_ev)
    if not verify_quote(ev, doc.text):
        raise InputError("the clause no longer matches the stored document; run the review again")
    evidence = [ev]
    missing = []
    data = {"document_ref": d["document_ref"], "document_version_id": d.get("document_version_id"), "card_id": card["card_id"],
            "card_summary": card["summary"], "page": card["page"], "section": card.get("section"), "from_result": res["result_id"],
            "disclaimer": engine.DISCLAIMER}
    if not anchor_date:
        missing.append(Missing("anchor_date", "No firm reminder without a date basis", f"Enter the date of the {da.get('anchor') or 'renewal'}"))
        data["reminder"] = {"status": "needs_date"}
        return Result(NAME, "to_confirm", data, RULE_VERSION, evidence=evidence, missing=missing)
    plan = engine.reminder_plan(da, anchor_date, int(payload.get("lead_days") or 7))
    if plan["status"] != "ready_to_confirm":
        raise InputError(plan["why"])
    evidence.append(Evidence(source="user", kind="user_input", quote=f"{da.get('anchor') or 'renewal'} date = {plan['anchor_date']}",
                             version="user-entered", text_range=None, permitted_use="user_private", locator={"field": "anchor_date"},
                             note="date entered and confirmed by the user"))
    title = f"Send {('written ' if 'in writing' in ((card['checks'].get('notice_method') or {}).get('methods') or []) else '')}notice: {d.get('document_title', 'contract')[:60]}"
    desc = f"{card['summary']} Clause on page {card['page']}" + (f", section {card['section']}" if card.get("section") else "") + f" of {d['document_ref']}."
    uid = f"{d['document_ref']}-{card['card_id']}-{plan['due_date']}"
    data["plan"] = plan
    data["ics"] = engine.ics_event(uid, title, plan["due_date"], plan["remind_on"], desc)
    data["ics_filename"] = f"fineprint-{card['card_id']}-{plan['due_date']}.ics"
    if not payload.get("confirm"):
        data["reminder"] = {"status": "awaiting_confirmation", "ask": "Confirm the date to create the reminder."}
        missing.append(Missing("confirm", "the user has not confirmed the date yet", "Confirm the date to create the reminder", True))
        return Result(NAME, "to_confirm", data, RULE_VERSION, evidence=evidence, missing=missing)
    info = ctx.reminder(f"fp:{d['document_ref']}:{card['card_id']}", title, plan["due_date"], plan["remind_on"], plan["certainty"],
                        f"/?doc={d['document_ref']}&card={card['card_id']}", plan["note"],
                        label="Date you confirmed from the contract")
    data["reminder"] = {"status": "scheduled", "info": info}
    record_metric(ctx, "completion", {"kind": "reminder"})
    return Result(NAME, "ok", data, RULE_VERSION, evidence=evidence, missing=missing,
                  sources=[("fineprint-rules", RULE_VERSION), (f"document:{d['document_ref']}", str(d.get("document_version")))], solved=True)


# ---- optional Subscription Finder link (consent-based, nothing shared by default) ---------

SUBSCRIPTION_RECORD_FORMAT = "subscription_finder.subscription/1"


def h_sub_import(ctx: Context, payload: dict) -> dict:
    if payload.get("consent") is not True:
        raise InputError("nothing is shared by default: send consent: true to keep this subscription record here")
    r = payload.get("record") or {}
    need = [k for k in ("service_name", "billing_cycle") if not r.get(k)]
    if need:
        raise InputError("record needs " + ", ".join(need))
    body = {"format": SUBSCRIPTION_RECORD_FORMAT, "service_name": str(r["service_name"])[:120], "merchant": str(r.get("merchant", ""))[:120],
            "billing_cycle": r["billing_cycle"], "amount": r.get("amount"), "next_renewal": r.get("next_renewal"),
            "source": "entered by you in the Subscription Finder record format; no outside service is called",
            "consented_at": now_iso()}
    with ctx.db.tx() as c:
        rid, _ = ctx.save_record(c, "subscription_record", body, dedup_key=f"sub:{body['service_name'].lower()}")
    return {"subscription_record_id": rid, "record": body}


def h_sub_link(ctx: Context, payload: dict) -> dict:
    res = _stored_result(ctx, payload["result_id"])
    row = ctx.db.one(f"SELECT {RECORD_COLUMNS} FROM records WHERE record_id=? AND workspace_id=? AND kind='subscription_record'",
                     (payload["subscription_record_id"], ctx.workspace_id))
    if row is None:
        raise PermissionError("no such subscription record in this workspace")
    d = res["data"]
    card = next((c for c in d.get("cards", []) if c["type"] == "cancellation"), None)
    values = {"document_ref": d["document_ref"], "document_version": d.get("document_version_id"),
              "notice_method": ((card or {}).get("checks", {}).get("notice_method") or {}).get("text"),
              "cancel_notice_days": ((card or {}).get("checks", {}).get("days_ahead") or {}).get("value"),
              "document_title": d.get("document_title"), "quotes": "not carried"}
    prop = dossier.propose(ctx.db, ctx.workspace_id, res, "subscriptions", values, payload.get("dossier_id"))
    prop["subscription_record_id"] = payload["subscription_record_id"]
    prop["note"] = "Nothing is linked until you accept. Only the listed fields are carried; the contract text is not."
    return prop


def h_sub_confirm(ctx: Context, payload: dict) -> dict:
    out = dossier.decide(ctx.db, ctx.workspace_id, payload["handoff_id"], bool(payload.get("accept")))
    if out["state"] != "accepted":
        return {**out, "link": None}
    row = ctx.db.one(f"SELECT {HANDOFF_COLUMNS} FROM handoffs WHERE handoff_id=? AND workspace_id=?", (payload["handoff_id"], ctx.workspace_id))
    fields = json.loads(row["fields_json"])
    body = {"subscription_record_id": payload["subscription_record_id"], "handoff_id": payload["handoff_id"], **fields,
            "dossier_id": out.get("dossier_id"),
            "contract_version_kept": fields.get("document_version"), "notice_proofs": [], "linked_at": now_iso()}
    with ctx.db.tx() as c:
        rid, _ = ctx.save_record(c, "subscription_link", body, dedup_key=f"link:{fields.get('document_ref')}:{payload['subscription_record_id']}")
    return {**out, "link_id": rid, "link": body}


def h_notice_proof(ctx: Context, payload: dict) -> dict:
    row = ctx.db.one(f"SELECT {RECORD_COLUMNS} FROM records WHERE record_id=? AND workspace_id=? AND kind='subscription_link'", (payload["link_id"], ctx.workspace_id))
    if row is None:
        raise PermissionError("no such link in this workspace")
    body = json.loads(row["body_json"])
    text = str(payload.get("text", ""))
    if not text.strip():
        raise InputError("missing input: text (the notice you sent, or its confirmation)")
    blob = ctx.blobs.put(ctx.db, ctx.workspace_id, text.encode("utf-8"), "notice-proof.txt", "text/plain")
    proof = {"blob_id": blob, "sent_on": payload.get("sent_on"), "method": payload.get("method"), "added_at": now_iso(),
             "contract_version": body.get("document_version")}
    body["notice_proofs"].append(proof)
    with ctx.db.tx() as c:
        c.execute("UPDATE records SET body_json=?, version=version+1, updated_at=? WHERE record_id=?",
                  (json.dumps(body, sort_keys=True), now_iso(), payload["link_id"]))
    return {"link_id": payload["link_id"], "notice_proof": proof, "link": body}


# ---- your documents: list, one JSON file with all of them -------------------------------------------

def _latest_result(ctx: Context, ref: str) -> dict | None:
    row = ctx.db.one("SELECT result_id, status, body_json FROM results WHERE workspace_id=? AND product=? AND stale=0 AND input_json LIKE ? "
                     "AND input_json LIKE '%/clauses/review%' ORDER BY checked_at DESC, rowid DESC LIMIT 1", (ctx.workspace_id, NAME, f"%{ref}%"))
    if row is None:
        return None
    d = json.loads(row["body_json"]).get("data", {})
    return {"result_id": row["result_id"], "status": row["status"], "summary": d.get("summary"),
            "clauses": len(d.get("cards", [])), "unread_pages": d.get("unread_pages", [])}


def h_list(ctx: Context, payload: dict) -> dict:
    """Every document you pasted in this workspace, newest first, with its latest review."""
    out = []
    for r in ctx.records(store.KIND):
        v = store.view(r["body"], r["record_id"])
        out.append({k: v[k] for k in ("document_ref", "title", "doc_type", "version", "versions", "page_count", "unread_pages",
                                      "created_at", "updated_at")} | {"review": _latest_result(ctx, v["document_ref"])})
    out.sort(key=lambda x: x["updated_at"], reverse=True)
    return {"documents": out}


def h_data_export(ctx: Context, payload: dict) -> dict:
    """Everything you entered, as one JSON document: each document with the text of every version."""
    docs = []
    for r in ctx.records(store.KIND):
        body = r["body"]
        versions = []
        for v in body["versions"]:
            _, _, doc = store.load_doc(ctx, body["document_ref"], v["version"])
            versions.append({"label": v.get("label") or "", "pages": [{"page": p.number, "kind": p.kind, "text": p.text} for p in doc.pages]})
        docs.append({"title": body["title"], "doc_type": body.get("doc_type") or "contract", "versions": versions})
    return {"format": FORMAT, "documents": docs}


def h_data_import(ctx: Context, payload: dict) -> dict:
    """Load a file written by h_data_export: every document is stored again and reviewed with the current rules."""
    data = payload.get("data")
    if not isinstance(data, dict) or not isinstance(data.get("documents"), list):
        raise InputError('the file needs "documents": a list of documents with their versions')
    if data.get("format") not in (None, FORMAT):
        raise InputError(f"unknown file format {data.get('format')!r}; expected {FORMAT}")
    if len(data["documents"]) > MAX_IMPORT:
        raise InputError(f"at most {MAX_IMPORT} documents in one file")
    ep = next(e for e in ctx.product.endpoints if e.path == "/clauses/review")
    reviewed, problems = [], []
    for n, d in enumerate(data["documents"], 1):
        versions = [v for v in (d.get("versions") or []) if isinstance(v, dict)] if isinstance(d, dict) else []
        if not versions:
            problems.append({"what": f"document {n}", "problem": "has no version with pages"})
            continue
        try:
            ref = None
            for v in versions:
                info = store.register(ctx, {"title": d.get("title"), "doc_type": d.get("doc_type"), "pages": v.get("pages"),
                                            "version_label": v.get("label"), **({"document_ref": ref} if ref else {})})
                ref = info["document_ref"]
            send = {"document_ref": ref}
            c = Context(ctx.kit, {"workspace_id": ctx.workspace_id}, ctx.product, ep)
            body = ctx.kit._persist(c, ctx.product, ep, dict(send), h_review(c, dict(send)))
            reviewed.append({"document_ref": ref, "result_id": body["result_id"], "status": body["status"], "title": d.get("title")})
        except (InputError, PermissionError, ValueError, TypeError, AttributeError, KeyError) as exc:
            problems.append({"what": f"document {n}", "problem": str(exc)})
    return {"documents_reviewed": reviewed, "problems": problems}


def on_superseded(ctx: Context, conn: sqlite3.Connection, old_body: dict, new_result: Result) -> None:
    """A correction makes a new result; the old one is stale and its reminders are revoked by the toolkit."""
    old_cards = {c["card_id"]: c["status"] for c in old_body.get("data", {}).get("cards", [])}
    new_result.data.setdefault("_correction", {})["previous_card_statuses"] = old_cards


PRODUCT = Product(
    name=NAME, title="Fine Print", rule_version=RULE_VERSION, on_superseded=on_superseded,
    endpoints=[
        Endpoint("POST", "/clauses/review", h_review, "review_clauses",
                 public_doc="Review a private document: quote locations, conditions, unread pages and questions"),
        Endpoint("POST", "/fineprint/documents", h_register, "register_document", returns_result=False,
                 public_doc="Store a document from its text (pasted text or pages; missing pages listed); add pages to re-run"),
        Endpoint("POST", "/fineprint/document", h_document, "read_document", required=("document_ref",), returns_result=False,
                 public_doc="Read a stored document's page register and text layer (for the reader)"),
        Endpoint("POST", "/fineprint/compare", h_compare, "compare_versions", public_doc="Compare two versions clause by clause"),
        Endpoint("POST", "/fineprint/batch", h_batch, "batch_review", public_doc="Review several documents at once"),
        Endpoint("POST", "/fineprint/questions/export", h_export, "export_questions", required=("result_id",), returns_result=False,
                 public_doc="Export the pre-signing questions as Markdown and JSON"),
        Endpoint("POST", "/fineprint/reminders", h_reminder, "set_contract_reminder", required=("result_id",),
                 public_doc="Turn a notice clause plus your date into a reminder and an .ics file"),
        Endpoint("GET", "/fineprint/documents", h_list, "list_documents", returns_result=False,
                 public_doc="your documents, newest first, with each one's latest review"),
        Endpoint("GET", "/fineprint/data/export", h_data_export, "export_documents", returns_result=False,
                 public_doc="everything you entered, as one JSON file"),
        Endpoint("POST", "/fineprint/data/import", h_data_import, "import_documents", required=("data",), returns_result=False,
                 public_doc="load a JSON file written by the export"),
        Endpoint("POST", "/fineprint/purge", h_purge, "purge_document", required=("document_ref",), returns_result=False,
                 public_doc="Delete the original and every derived snippet"),
        Endpoint("POST", "/fineprint/subscriptions/import", h_sub_import, "import_subscription_record", returns_result=False,
                 public_doc="save a subscription record you enter (Subscription Finder format, with consent)"),
        Endpoint("POST", "/fineprint/subscriptions/link", h_sub_link, "link_subscription",
                 required=("result_id", "subscription_record_id"), returns_result=False, public_doc="propose linking a contract to a subscription record"),
        Endpoint("POST", "/fineprint/subscriptions/confirm", h_sub_confirm, "confirm_subscription_link",
                 required=("handoff_id", "subscription_record_id"), returns_result=False, public_doc="accept or decline the proposed link"),
        Endpoint("POST", "/fineprint/notice-proof", h_notice_proof, "add_notice_proof", required=("link_id",),
                 returns_result=False, public_doc="keep proof of the cancellation notice you sent"),
    ],
)
