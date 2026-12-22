"""Haggle service: endpoints behind the toolkit gateway.

Main interface: POST /quotes/evaluate, purpose "evaluate_quote"
  input  purchase order (inline or po_id, optional po_version), quote (text and/or structured lines, seller,
         item, validity, currency), evidence (trial results), optional integrations with consent
  output all-in total in minor units, block reasons, pause reasons, items pending approval, counter-offer,
         verifiable deal terms with evidence ranges

Other endpoints (each with its own purpose): purchase orders and versions, quote comparison, acceptance
verification, buyer decisions, sandbox approval, sandbox submission (transaction module), delivery and dispute,
buyer stop, receipt export, overview, the list of your quotes, deleting one, and a JSON file to save or load them.
"""
from __future__ import annotations

import json
import sqlite3
from typing import Any, Iterable, Sequence

from ..core import dossier, ledger, reminders  # noqa: F401  (every name this module had stays importable from it)
from ..core.controls import Paused  # noqa: F401
from ..core.envelope import Evidence, Missing, Result, verify_quote  # noqa: F401
from ..core.ids import digest, new_id, now, now_iso  # noqa: F401
from ..core.kit import Context, Endpoint, InputError, Product
from ..core.ledger import SavingError, check_saving  # noqa: F401
from . import engine, integrations, store, transactions  # noqa: F401
from .decisions import _eval_row, _mark_rejected, _thread_note, h_approve, h_decide, on_superseded  # noqa: F401
from .engine import RULE_VERSION, RuleError
from .orders import _order_result, _refused, _saving_for, h_delivery, h_stop, h_submit  # noqa: F401
from .purchases import (  # noqa: F401
    CSV_FIELDS, FORMAT, MAX_IMPORT, PO_FIELDS, _current_result, _latest_quotes, _needles, h_delete, h_export, h_metrics,
    h_overview, h_purchases, po_entry, receipt_rows)
from .support import APPROVAL_TTL_HOURS, SANDBOX, _public_po, _todo_after, guard_evidence  # noqa: F401


# ---------------------------------------------------------------- purchase orders

def _po_content(po: dict) -> str:
    keys = ("title", "currency", "quantity", "budget_minor", "must_haves", "preferences", "renewal_acceptable", "max_rounds",
            "authority", "acceptance")
    return digest({k: po.get(k) for k in keys})


def _budget_confirmed(conf: Any, po: dict) -> bool:
    """A budget change needs the buyer's explicit confirmation naming the new amount."""
    if not isinstance(conf, dict) or conf.get("confirmed") is not True:
        return False
    try:
        return engine.to_minor(conf.get("new_budget"), po["currency"]) == po["budget_minor"]
    except RuleError:
        return False


def resolve_po(ctx: Context, payload: dict) -> tuple:
    """Return (po, missing, pending_write) for an evaluation. pending_write is a new version to store or None."""
    if payload.get("po_id") and not payload.get("purchase_order"):
        versions = store.po_versions(ctx.db, ctx.workspace_id, str(payload["po_id"]))
        if not versions:
            raise InputError(f"no purchase order {payload['po_id']} in this workspace")
        want = payload.get("po_version")
        po = versions[-1] if want in (None, "") else next((p for p in versions if p["version"] == int(want)), None)
        if po is None:
            raise InputError(f"purchase order {payload['po_id']} has no version {want}")
        return po, [], None
    raw = payload.get("purchase_order")
    if not isinstance(raw, dict):
        raise InputError("send purchase_order (or po_id of a saved purchase order)")
    try:
        po, missing = engine.normalize_po(raw)
    except RuleError as exc:
        raise InputError(str(exc)) from exc
    if [m for m in missing if m.get("blocking", True)]:
        po.setdefault("po_id", raw.get("po_id") or "po-" + digest(json.dumps(raw, sort_keys=True, default=str))[7:17])
        po.setdefault("version", 0)
        return po, missing, None
    return upsert_po(ctx, po, raw.get("buyer_confirmation") or payload.get("buyer_confirmation"), missing)


def upsert_po(ctx: Context, po: dict, confirmation: Any, missing: Sequence[dict[str, Any]] = ()) -> tuple:
    po = dict(po)
    po_id = po.get("po_id") or "po-" + digest({"t": po.get("title"), "c": po.get("currency"), "ws": ctx.workspace_id})[7:17]
    po["po_id"] = str(po_id)
    current = store.current_po(ctx.db, ctx.workspace_id, po["po_id"])
    if current is not None and current.get("state") == "stopped":
        po["state"] = "stopped"
    if current is None:
        po["version"] = 1
        po["created_at"] = now_iso()
        po["budget_set_by"] = "buyer (first version)"
        return po, list(missing), po
    po.setdefault("state", current.get("state", "open"))
    if _po_content(po) == _po_content(current):
        return current, list(missing), None
    if po["budget_minor"] != current["budget_minor"] and not _budget_confirmed(confirmation, po):
        raise InputError(f"Only the buyer can change the budget, by confirming again: send buyer_confirmation "
                         f"{{\"confirmed\": true, \"new_budget\": \"{engine.fmt(po['budget_minor'], po['currency'])}\"}}. "
                         f"The budget stays {engine.fmt(current['budget_minor'], current['currency'])}.")
    po["version"] = current["version"] + 1
    po["created_at"] = now_iso()
    po["previous_budget_minor"] = current["budget_minor"]
    if po["budget_minor"] != current["budget_minor"]:
        po["budget_set_by"] = "buyer (confirmed again)"
    else:
        po["budget_set_by"] = current.get("budget_set_by", "buyer")
    return po, list(missing), po


def record_metric(conn: sqlite3.Connection, workspace_id: str, name: str, value: dict) -> None:
    """Thin local wrapper over the core metrics ledger (core.ledger.metric), used inside a persist transaction."""
    ledger.metric(conn, workspace_id, "haggle", name, value)


def _store_po_after(ctx: Context, po: dict) -> None:
    def _do(conn: sqlite3.Connection, res: Result) -> None:
        body = {**po, "result_id": res.result_id}
        if po["version"] == 1:
            others = [p for p in store.all_of(conn, ctx.workspace_id, "po_version") if p.get("po_id") != po["po_id"]]
            if others:   # a workspace coming back for another purchase, on every path
                record_metric(conn, ctx.workspace_id, "next_use", {"kind": "new_purchase_order", "po_id": po["po_id"],
                                                                     "via": ctx.endpoint.path if ctx.endpoint else "correction"})
        store.put(conn, ctx.workspace_id, "po_version", f"{po['po_id']}:{po['version']}", body)
        if po["version"] > 1:   # unsubmitted approvals bound to an older version expire by version
            for a in store.all_of(conn, ctx.workspace_id, "approval"):
                if a["binding"]["po_id"] == po["po_id"] and a["binding"]["po_version"] < po["version"] and a.get("state") == "live":
                    a["state"] = "expired_by_version"
                    a["expired_reason"] = f"purchase order changed to version {po['version']}"
                    store.put(conn, ctx.workspace_id, "approval", a["approval_id"], a)
    ctx.after(_do)


def _po_evidence(po: dict) -> tuple:
    text = engine.po_text(po)
    phrase = engine.budget_phrase(po)
    a = text.index(phrase)
    src = f"purchase_order:{po['po_id']}:v{po['version']}"
    ev = Evidence(source=src, kind="user_input", quote=phrase, version=f"v{po['version']}", text_range=[a, a + len(phrase)],
                  locator={"field": "budget"}, note="The cap comes only from your purchase order.")
    return ev, src, text


def _missing_objs(rows: Iterable[dict[str, Any]]) -> list:
    return [Missing(r["field"], r["reason"], r.get("ask", ""), r.get("blocking", True)) for r in rows]


def h_create_po(ctx: Context, payload: dict) -> Result:
    raw = payload.get("purchase_order")
    if not isinstance(raw, dict):
        raise InputError("send purchase_order")
    try:
        po, missing = engine.normalize_po(raw)
    except RuleError as exc:
        raise InputError(str(exc)) from exc
    if [m for m in missing if m.get("blocking", True)]:
        return Result("haggle", "needs_input", {"summary": "The purchase order needs more before quotes can be checked.",
                                                "purchase_order": po, "next_steps": [m["ask"] for m in missing]},
                      RULE_VERSION, missing=_missing_objs(missing))
    po, missing, write = upsert_po(ctx, po, raw.get("buyer_confirmation") or payload.get("buyer_confirmation"), missing)
    if write:
        _store_po_after(ctx, write)
    ev, _, _ = _po_evidence(po)
    data = {"summary": (f"Purchase order {po['po_id']} version {po['version']} saved." if write else
                        f"Purchase order {po['po_id']} unchanged (version {po['version']}).")
            + f" Budget cap {engine.fmt(po['budget_minor'], po['currency'])} all-in.",
            "purchase_order": _public_po(po), "changed": bool(write),
            "next_steps": ["Paste or upload a seller quote", "Compare quotes from several sellers"]}
    return Result("haggle", "saved" if write else "unchanged", data, RULE_VERSION, evidence=[ev], missing=_missing_objs(missing))


# ---------------------------------------------------------------- assessing one quote

def _thread(ctx: Context, thread_id: str) -> dict:
    t = store.get(ctx.db, ctx.workspace_id, "thread", thread_id)
    return t or {"thread_id": thread_id, "messages": [], "rounds_used": 0}


def _trials(ctx: Context, thread_id: str) -> list:
    return [t for t in store.all_of(ctx.db, ctx.workspace_id, "trial") if t.get("thread_id") == thread_id]


def _claims_text(q: dict) -> str:
    attrs = (q.get("item") or {}).get("attributes") or {}
    return "\n".join(f"{k}: {v}" for k, v in sorted(attrs.items()))


def _line_evidence(q: dict, lines: list, decision: dict, qsrc: str, evidence: list) -> list:
    """Evidence for every priced line, appended to `evidence`. Returns the lines as they are shown."""
    line_view = []
    for ln in lines:
        src = ln.get("source_override") or qsrc
        typed = q["text_origin"] == "structured"
        kind = "user_input" if ln.get("corrected") or typed else ("seller_claim" if ln["kind"] in ("budget_claim", "reference") else "document")
        use = "seller_claim" if kind == "seller_claim" else "user_private"
        note = {"budget_claim": "Seller statement about the budget: ignored. Only the buyer sets the budget.",
                "reference": "Reference price: not used for the total or for savings."}.get(ln["kind"], "")
        if ln.get("corrected"):
            note = "Corrected by you; not what the seller's text says."
        elif typed:
            note = "Entered by you."
        evidence.append(Evidence(source=src, kind=kind, quote=ln["quote"], version=f"v{q['version']}", text_range=list(ln["text_range"]),
                                 permitted_use=use, locator={"line": ln["key"], "label": ln["label"], "field": "amount"}, note=note))
        counted = ln["kind"] in engine.COUNTED_KINDS and ln.get("required") is not False
        line_view.append({"key": ln["key"], "kind": ln["kind"], "label": ln["label"], "amount": engine.money(ln["amount_minor"], ln["currency"]),
                          "required": ln.get("required"), "counted_in_total": counted if decision["total_basis"] == "sum_of_parts" else ln["kind"] == "all_in",
                          "corrected": bool(ln.get("corrected")), "evidence_index": len(evidence) - 1,
                          "times_quantity": ln["kind"] == "item"})
    return line_view


def _reading_evidence(q: dict, reference: dict, qsrc: str, evidence: list) -> None:
    """Evidence for every charge without a clear amount and for the validity date the quote text states."""
    for u in reference["unknown_fees"] + reference["multi_amount_lines"] + reference.get("unclear_amounts", []):
        evidence.append(Evidence(source=qsrc, kind="document", quote=u["quote"], version=f"v{q['version']}", text_range=list(u["text_range"]),
                                 locator={"field": "unclear charge"}, note="Charge without a clear amount."))
    vt = reference.get("valid_text")
    if vt:
        evidence.append(Evidence(source=qsrc, kind="document", quote=vt["quote"], version=f"v{q['version']}", text_range=list(vt["text_range"]),
                                 locator={"field": "valid_until"}))


def _claim_evidence(q: dict, sources: dict, evidence: list) -> None:
    """The seller's claims about the item, kept as their own source text with one piece of evidence per claim."""
    claims = _claims_text(q)
    if claims:
        csrc = f"seller-claims:{q['thread_id']}:v{q['version']}"
        sources[csrc] = claims
        pos = 0
        for row in claims.split("\n"):
            evidence.append(Evidence(source=csrc, kind="seller_claim", quote=row, version=f"v{q['version']}", text_range=[pos, pos + len(row)],
                                     permitted_use="seller_claim", locator={"field": row.split(":")[0]},
                                     note="Seller claim, kept separately. It is not verified."))
            pos += len(row) + 1


def _trial_evidence(q: dict, trials: list, sources: dict, evidence: list) -> None:
    """The log of every trial call or delivery sample, as its own source text."""
    for i, t in enumerate(trials):
        log = str(t.get("log") or "")
        if log:
            tsrc = f"trial:{q['thread_id']}:{t.get('n', i + 1)}"
            sources[tsrc] = log
            evidence.append(Evidence(source=tsrc, kind="trial", quote=log, version=str(t.get("at", "")), text_range=[0, len(log)],
                                     locator={"field": t.get("kind")}, note="passed" if t.get("passed") else "failed"))


def _budget_and_total_evidence(po: dict, decision: dict, qdig: str, sources: dict, evidence: list) -> None:
    """The buyer's budget from the purchase order, then the computation of the total."""
    pev, psrc, ptext = _po_evidence(po)
    sources[psrc] = ptext
    evidence.append(pev)
    calc = (f"total = items x quantity + required fees + shipping + tax + required add-ons - discounts = {decision['total']['display']}; "
            f"budget {decision['budget']['display']}")
    csrc = f"haggle-rules:computation:{qdig[-12:]}"
    sources[csrc] = calc
    evidence.append(Evidence(source=csrc, kind="computation", quote=calc, version=RULE_VERSION, text_range=[0, len(calc)],
                             locator={"field": "total"}, note="computed by the rules from the lines above"))


def _run_integrations(payload: dict, q: dict, prior_view: list, reference: dict, decision: dict) -> dict:
    """Scam Check and Source Check, each only with consent for this request. A Scam Check flag adds a warning."""
    extra = {}
    if integrations.consented(payload, "scam_check"):
        extra["scam_check"] = integrations.scam_check(q, prior_view)
        if extra["scam_check"]["suspicious"]:
            decision["warnings"].append("Scam Check flagged this seller: " + "; ".join(extra["scam_check"]["flags"]) +
                                        ". Advisory only; your approval is still required.")
    else:
        extra["scam_check"] = integrations.off("scam_check")
    extra["source_check"] = integrations.source_check(q, reference) if integrations.consented(payload, "source_check") else integrations.off("source_check")
    return extra


def _read_quote(quote: dict, po: dict) -> tuple:
    """(quote, reading, lines, corrected keys, correction sources) for one quote as it was sent."""
    try:
        q = engine.normalize_quote(quote, po.get("currency") or "USD")
    except RuleError as exc:
        raise InputError(str(exc)) from exc
    reference = engine.extract_lines(q["text"], q["currency"])
    try:
        lines, corrected, corr_sources = engine.apply_corrections(reference["lines"], q.get("corrections") or {}, q["currency"])
    except RuleError as exc:
        raise InputError(str(exc)) from exc
    return q, reference, lines, corrected, corr_sources


def assess(ctx: Context, po: dict, quote: dict, payload: dict) -> dict:
    """Read, check and decide one quote version. Returns everything needed for a Result."""
    q, reference, lines, corrected, corr_sources = _read_quote(quote, po)
    thread = _thread(ctx, q["thread_id"])
    prior = [v for v in store.quote_versions(ctx.db, ctx.workspace_id, q["thread_id"]) if v["version"] < q["version"]]
    prior_view = [{"version": v["version"], "seller_id": v.get("seller_id"), "payee_ref": v.get("payee_ref"),
                   "product_version": v.get("product_version"), "sku": v.get("sku")} for v in prior]
    trials = _trials(ctx, q["thread_id"]) + [t for t in (payload.get("evidence") or []) if isinstance(t, dict) and t.get("kind")]
    committed_minor, committed_qty = store.committed(ctx.db, ctx.workspace_id, po["po_id"])
    buyer_refs = [ctx.workspace_id] + list(po.get("buyer_refs") or [])
    decision = engine.evaluate(po, q, lines, reference, now=now(), prior_versions=prior_view, committed_minor=committed_minor,
                               committed_qty=committed_qty, trials=trials, buyer_refs=buyer_refs,
                               rounds_used=int(thread.get("rounds_used", 0)), stopped=po.get("state") == "stopped")
    qdig = engine.quote_digest(q)
    sources = {}
    evidence = []
    qsrc = f"quote:{q['thread_id']}:v{q['version']}"
    sources[qsrc] = q["text"]
    sources.update(corr_sources)
    line_view = _line_evidence(q, lines, decision, qsrc, evidence)
    _reading_evidence(q, reference, qsrc, evidence)
    _claim_evidence(q, sources, evidence)
    _trial_evidence(q, trials, sources, evidence)
    _budget_and_total_evidence(po, decision, qdig, sources, evidence)
    extra = _run_integrations(payload, q, prior_view, reference, decision)
    return {"q": q, "reference": reference, "lines": lines, "line_view": line_view, "decision": decision, "qdigest": qdig,
            "evidence": evidence, "sources": sources, "thread": thread, "prior": prior,
            "corrected": corrected, "integrations": extra}


def _deal_terms(a: dict, po: dict) -> list:
    """The verifiable deal terms shown in the third column."""
    q, d = a["q"], a["decision"]
    seller = q.get("seller") or {}
    item = q.get("item") or {}
    return [
        {"term": "Seller", "value": f"{seller.get('display_name', '?')} ({seller.get('seller_id', '?')})", "verifiable": bool(seller.get("seller_id"))},
        {"term": "Paid to", "value": seller.get("payee_ref") or seller.get("seller_id") or "?", "verifiable": bool(seller.get("seller_id"))},
        {"term": "Item", "value": f"{item.get('title', '?')}, version {item.get('product_version', '?')}", "verifiable": bool(item.get("product_version"))},
        {"term": "Quantity", "value": str(d["quantity"]), "verifiable": True},
        {"term": "All-in total", "value": d["total"]["display"], "verifiable": not d["pause_reasons"]},
        {"term": "Valid until", "value": d["valid_until"] or "not stated", "verifiable": bool(d["valid_until"])},
        {"term": "Renewal", "value": {"stated": "renews automatically", "none": "does not renew", "possible": "not stated (service included)",
                                      "not_applicable": "nothing that renews"}[d["renewal"]], "verifiable": d["renewal"] != "possible"},
        {"term": "Acceptance check", "value": (po.get("acceptance") or {}).get("method", "none").replace("_", " "),
         "verifiable": (po.get("acceptance") or {}).get("method") in engine.ACCEPTANCE_METHODS},
        {"term": "Quote digest", "value": a["qdigest"][:23] + "...", "verifiable": True},
    ]


def _next_steps(d: dict) -> list:
    steps = []
    if d["counter_offer"]:
        steps.append(f"Keep negotiating: counter at {d['counter_offer']['text']}")
    for p in d["pause_reasons"]:
        if p.get("ask"):
            steps.append(p["ask"])
    for p in d["pending_approval"]:
        if p.get("ask") and p["code"] != "buyer_approval":
            steps.append(p["ask"])
    if d["status"] == "within_budget":
        steps.append("Approve (sandbox) or reject with a reason")
    steps.append("Compare quotes from other sellers")
    out = []
    for s in steps:
        if s not in out:
            out.append(s)
    return out


def _quote_record(a: dict, po: dict, result_id: str) -> dict:
    q, d = a["q"], a["decision"]
    return {"thread_id": q["thread_id"], "version": q["version"], "digest": a["qdigest"], "seller_id": (q.get("seller") or {}).get("seller_id"),
            "payee_ref": (q.get("seller") or {}).get("payee_ref") or (q.get("seller") or {}).get("seller_id"),
            "display_name": (q.get("seller") or {}).get("display_name"), "product_version": (q.get("item") or {}).get("product_version"),
            "sku": (q.get("item") or {}).get("sku"), "item_title": (q.get("item") or {}).get("title"), "quantity": d["quantity"],
            "total_minor": d["total_minor"], "currency": d["currency"], "status": d["status"], "valid_until": d["valid_until"],
            "fee_basis": d["fee_basis"], "po_id": po["po_id"], "po_version": po["version"], "eval_result_id": result_id,
            "received_at": now_iso(), "text": q["text"], "entry": quote_entry(q), "expired_at_evaluation": any(b["code"] == "quote_expired" for b in d["block_reasons"])}


QUOTE_FIELDS = ("quote_id", "thread_id", "version", "currency", "valid_until", "seller", "item", "tax_note", "messages")


def quote_entry(q: dict) -> dict:
    """The quote as the buyer entered it (pasted text or typed lines), to edit it again or save it to a file."""
    out = {k: q[k] for k in QUOTE_FIELDS if q.get(k) not in (None, "", {}, [])}
    if q.get("text_origin") == "structured":
        out["lines"] = q.get("lines") or []
    else:
        out["text"] = q["text"]
    return out


def _save_quote_after(ctx: Context, a: dict, po: dict) -> None:
    q = a["q"]

    def _do(conn: sqlite3.Connection, res: Result) -> None:
        store.put(conn, ctx.workspace_id, "quote_version", f"{q['thread_id']}:{q['version']}", _quote_record(a, po, res.result_id))
        t = store.get(conn, ctx.workspace_id, "thread", q["thread_id"]) or {"thread_id": q["thread_id"], "messages": [], "rounds_used": 0}
        known = {(m.get("from"), m.get("text"), m.get("version")) for m in t["messages"]}
        for m in q.get("messages") or []:
            entry = {"from": "seller" if m.get("from") != "buyer" else "buyer", "text": str(m.get("text", ""))[:2000],
                     "version": q["version"], "at": now_iso(), "kind": "seller_claim" if m.get("from") != "buyer" else "buyer_message"}
            if (entry["from"], entry["text"], entry["version"]) not in known:
                t["messages"].append(entry)
        t["seller_id"] = (q.get("seller") or {}).get("seller_id")
        t["po_id"] = po["po_id"]
        t["latest_version"] = max(q["version"], int(t.get("latest_version", 0)))
        store.put(conn, ctx.workspace_id, "thread", q["thread_id"], t)
    ctx.after(_do)


def h_evaluate(ctx: Context, payload: dict) -> Result:
    if not isinstance(payload.get("quote"), dict):
        raise InputError("send quote: the seller's quote text or structured lines")
    po, missing, write = resolve_po(ctx, payload)
    if [m for m in missing if m.get("blocking", True)]:
        q = engine.normalize_quote(payload["quote"], po.get("currency") or "USD")
        reading = engine.extract_lines(q["text"], q["currency"])
        return Result("haggle", "needs_input", {"summary": "Set the budget and the must-haves first; then the quote can be checked.",
                                                "status_label": engine.STATUS_LABELS["needs_input"],
                                                "recognized_lines": [{"label": ln["label"], "amount": engine.money(ln["amount_minor"], ln["currency"])} for ln in reading["lines"]],
                                                "next_steps": [m["ask"] for m in missing]}, RULE_VERSION, missing=_missing_objs(missing))
    if write:
        _store_po_after(ctx, write)
    a = assess(ctx, po, payload["quote"], payload)
    d = a["decision"]
    guard_evidence(ctx, a["evidence"], a["sources"])
    q = a["q"]
    miss = _missing_objs(missing)
    for p in d["pause_reasons"]:
        miss.append(Missing(p["code"], p["detail"], p.get("ask", ""), True))
    for p in d["pending_approval"]:
        if p.get("blocking"):
            miss.append(Missing(p["code"], p["detail"], p.get("ask", ""), True))
    data = {
        "summary": engine.summary(d), "status_label": engine.STATUS_LABELS[d["status"]], **d,
        "lines": a["line_view"], "quote": {"thread_id": q["thread_id"], "quote_id": q.get("quote_id"), "version": q["version"],
                                           "digest": a["qdigest"], "seller": q.get("seller"), "item": q.get("item"),
                                           "text_origin": q["text_origin"], "corrected_lines": a["corrected"]},
        "quote_text": q["text"], "purchase_order": _public_po(po), "deal_terms": _deal_terms(a, po), "next_steps": _next_steps(d),
        "mode": po["authority"]["mode"], "mode_label": "Advice only: Haggle submits nothing" if po["authority"]["mode"] == "advice_only"
        else "Sandbox submission allowed (no real money)",
        "integrations": a["integrations"], "seller_claims": _claims_text(q).split("\n") if _claims_text(q) else [],
        "conversation": a["thread"].get("messages", []),
        "real_money": "No real money path exists in this build; approvals and submissions run in a sandbox ledger.",
        "item_title": (q.get("item") or {}).get("title"), "seller_name": (q.get("seller") or {}).get("display_name"),
    }
    _save_quote_after(ctx, a, po)
    title = (q.get("item") or {}).get("title") or po.get("title") or "Purchase"
    if d["status"] == "blocked" and d["over_by"]:
        _todo_after(ctx, f"haggle:thread:{q['thread_id']}", f"{title} quote: over budget by {d['over_by']['display']}",
                    d["counter_offer"]["text"] if d["counter_offer"] else "Decide whether to walk away", "Keep negotiating", "today")
    elif d["status"] == "within_budget":
        _todo_after(ctx, f"haggle:thread:{q['thread_id']}", f"{title} quote: within budget", "Review the terms and approve or reject",
                    "Review quote", "today")
    elif d["status"] == "paused":
        _todo_after(ctx, f"haggle:thread:{q['thread_id']}", f"{title} quote: paused", "; ".join(p["detail"] for p in d["pause_reasons"])[:300],
                    "See what is missing", "today")
    ctx.metric("task_completed", {"kind": "quote_evaluated", "status": d["status"]})
    return Result("haggle", d["status"], data, RULE_VERSION, evidence=a["evidence"], missing=miss, solved=d["status"] in ("blocked", "within_budget"))


# ---------------------------------------------------------------- compare

def _compare_row(a: dict, base: int) -> dict:
    """One compared quote as it is shown in the ranking; `base` is where its evidence starts in the shared list."""
    d = a["decision"]
    return {"decision": d, "row": {
        "thread_id": a["q"]["thread_id"], "version": a["q"]["version"], "seller": a["q"].get("seller"), "quote_digest": a["qdigest"],
        "valid_until": d["valid_until"], "status": d["status"], "status_label": engine.STATUS_LABELS[d["status"]],
        "total": d["total"], "over_by": d["over_by"], "approvable": d["approvable"], "summary": engine.summary(d),
        "block_reasons": d["block_reasons"], "pause_reasons": d["pause_reasons"],
        "pending_approval": [p for p in d["pending_approval"] if p.get("blocking")], "warnings": d["warnings"],
        "must_haves": d["must_haves"], "lines": a["line_view"], "evidence_offset": base, "integrations": a["integrations"],
        "conversation": a["thread"].get("messages", [])}}


def _compare_verdict(ranked: list) -> tuple:
    """(summary, status) of a ranking: the best approvable quote, else what is still to check, else why none can go on."""
    best = next((r["row"] for r in ranked if r["decision"]["approvable"]), None)
    cands = [r["row"] for r in ranked if r["decision"]["status"] == "within_budget"]
    if best:
        summ = f"Best fit: {best['seller'].get('display_name')} at {best['total']['display']} all-in; your approval is still needed."
        status = "within_budget"
    elif cands:
        summ = f"{len(cands)} quote(s) within budget, each with something to check before approval."
        status = "within_budget"
    else:
        summ = "No quote can be approved yet: " + "; ".join(f"{r['row']['seller'].get('display_name')}: {r['row']['status_label']}" for r in ranked)
        status = "blocked" if all(r["decision"]["status"] == "blocked" for r in ranked) else "paused"
    return summ, status


def h_compare(ctx: Context, payload: dict) -> Result:
    quotes = payload.get("quotes")
    if not isinstance(quotes, list) or len(quotes) < 2:
        raise InputError("send quotes: at least two quotes to compare")
    if len(quotes) > 20:
        raise InputError("compare at most 20 quotes at a time")
    po, missing, write = resolve_po(ctx, payload)
    if [m for m in missing if m.get("blocking", True)]:
        return Result("haggle", "needs_input", {"summary": "Set the budget first.", "next_steps": [m["ask"] for m in missing]},
                      RULE_VERSION, missing=_missing_objs(missing))
    if write:
        _store_po_after(ctx, write)
    rows, evidence = [], []
    threads = set()
    for qd in quotes:
        a = assess(ctx, po, qd, payload)
        if a["q"]["thread_id"] in threads:
            raise InputError(f"two quotes share thread {a['q']['thread_id']}; send versions of one thread separately")
        threads.add(a["q"]["thread_id"])
        guard_evidence(ctx, a["evidence"], a["sources"])
        base = len(evidence)
        evidence += a["evidence"]
        known = store.get(ctx.db, ctx.workspace_id, "quote_version", f"{a['q']['thread_id']}:{a['q']['version']}")
        if known is None or known.get("digest") != a["qdigest"]:   # a quote already checked keeps its own result
            _save_quote_after(ctx, a, po)
        rows.append(_compare_row(a, base))
    ranked = engine.rank(rows)
    summ, status = _compare_verdict(ranked)
    data = {"summary": summ, "ranking": [r["row"] for r in ranked], "purchase_order": _public_po(po),
            "note": "Lowest price is not automatically best: must-haves, acceptance checks and seller identity come first.",
            "status_label": engine.STATUS_LABELS[status]}
    ctx.metric("task_completed", {"kind": "quotes_compared", "n": len(rows)})
    return Result("haggle", status, data, RULE_VERSION, evidence=evidence, missing=_missing_objs(missing), solved=True)


# ---------------------------------------------------------------- verify acceptance

def h_verify(ctx: Context, payload: dict) -> Result:
    thread_id = str(payload["thread_id"])
    if not store.quote_versions(ctx.db, ctx.workspace_id, thread_id):
        raise InputError("no such quote in this workspace; check the quote first")
    kind = payload.get("kind")
    if kind not in ("trial_call", "delivery_sample", "inspection_on_delivery"):
        raise InputError("kind must be trial_call, delivery_sample or inspection_on_delivery")
    if not isinstance(payload.get("passed"), bool):
        raise InputError("passed must be true or false")
    log = str(payload.get("log") or "").strip()
    if not log:
        raise InputError("send log: what the trial or sample showed, in your words or the tool's output")
    obs = payload.get("observations") or {}
    if not isinstance(obs, dict):
        raise InputError("observations must be an object")
    n = len(_trials(ctx, thread_id)) + 1
    trial = {"thread_id": thread_id, "n": n, "kind": kind, "passed": payload["passed"], "observations": obs, "log": log[:4000], "at": now_iso()}
    ctx.after(lambda conn, res: store.put(conn, ctx.workspace_id, "trial", f"{thread_id}:{n}", {**trial, "result_id": res.result_id}))
    src = f"trial:{thread_id}:{n}"
    ev = Evidence(source=src, kind="trial", quote=trial["log"], version=trial["at"], text_range=[0, len(trial["log"])],
                  locator={"field": kind}, note="Recorded by the buyer; this is the acceptance evidence.")
    guard_evidence(ctx, [ev], {src: trial["log"]})
    status = "verified" if payload["passed"] else "failed"
    data = {"summary": f"{kind.replace('_', ' ').capitalize()} {'passed' if payload['passed'] else 'failed'}; evaluate the quote again to use it.",
            "trial": trial, "next_steps": ["Evaluate the quote again"] if payload["passed"] else ["Do not approve; ask the seller for a fix or walk away"]}
    return Result("haggle", status, data, RULE_VERSION, evidence=[ev])


def h_data_export(ctx: Context, payload: dict) -> dict:
    """Everything you entered, as one JSON document: each purchase order with the newest version of each quote."""
    return {"format": FORMAT, "purchases": [{"purchase_order": p["purchase_order"], "quotes": [q["entry"] for q in p["quotes"]]}
                                            for p in h_purchases(ctx, {})["purchases"]]}


def h_data_import(ctx: Context, payload: dict) -> dict:
    """Load a file written by h_data_export: every quote is checked again against its purchase order."""
    data = payload.get("data")
    if not isinstance(data, dict) or not isinstance(data.get("purchases"), list):
        raise InputError('the file needs "purchases": a list of purchase orders with their quotes')
    if data.get("format") not in (None, FORMAT):
        raise InputError(f"unknown file format {data.get('format')!r}; expected {FORMAT}")
    if len(data["purchases"]) > MAX_IMPORT:
        raise InputError(f"at most {MAX_IMPORT} purchase orders in one file")
    ep = next(e for e in ctx.product.endpoints if e.path == "/quotes/evaluate")
    checked, problems = [], []
    for n, p in enumerate(data["purchases"], 1):
        if not isinstance(p, dict) or not isinstance(p.get("purchase_order"), dict):
            problems.append({"what": f"purchase {n}", "problem": "needs a purchase_order"})
            continue
        po = p["purchase_order"]
        quotes = [q for q in p.get("quotes") or [] if isinstance(q, dict)]
        if not quotes:
            problems.append({"what": f"purchase {n}", "problem": "has no quote"})
            continue
        for q in quotes:
            send = {"purchase_order": po, "quote": q, "buyer_confirmation": {"confirmed": True, "new_budget": po.get("budget")}}
            try:
                c = Context(ctx.kit, {"workspace_id": ctx.workspace_id}, ctx.product, ep)
                res = h_evaluate(c, send)
                body = ctx.kit._persist(c, ctx.product, ep, send, res)
                checked.append({"result_id": body["result_id"], "status": body["status"], "title": po.get("title")})
            except (InputError, RuleError, ValueError, TypeError, AttributeError, KeyError) as exc:
                problems.append({"what": f"purchase {n}", "problem": str(exc)})
    return {"quotes_checked": checked, "problems": problems}


# ---------------------------------------------------------------- product

PRODUCT = Product(
    name="haggle", title="Haggle", rule_version=RULE_VERSION,
    endpoints=[
        Endpoint("POST", "/quotes/evaluate", h_evaluate, "evaluate_quote", required=("quote",),
                 public_doc="check a seller quote against your purchase order"),
        Endpoint("POST", "/haggle/orders", h_create_po, "create_purchase_order", required=("purchase_order",),
                 public_doc="create or version a purchase order"),
        Endpoint("POST", "/haggle/quotes/compare", h_compare, "compare_quotes", required=("quotes",),
                 public_doc="compare several seller quotes"),
        Endpoint("POST", "/haggle/verify", h_verify, "verify_acceptance", required=("thread_id", "kind", "passed", "log"),
                 public_doc="record a trial call or delivery sample result"),
        Endpoint("POST", "/haggle/decide", h_decide, "decide_quote", required=("evaluation_id", "decision"),
                 public_doc="reject, keep negotiating or ask for terms"),
        Endpoint("POST", "/haggle/approve", h_approve, "approve_quote", required=("evaluation_id", "confirm"),
                 public_doc="approve a quote in the sandbox"),
        Endpoint("POST", "/haggle/submit", h_submit, "submit_order",
                 required=("approval_id", "request_key", "seller_checkout"), public_doc="submit an approved quote in the sandbox"),
        Endpoint("POST", "/haggle/delivery", h_delivery, "record_delivery", required=("order_id", "event"),
                 public_doc="record delivery, trial, non-delivery or refund"),
        Endpoint("POST", "/haggle/stop", h_stop, "stop_buying", public_doc="stop buying at any time"),
        Endpoint("POST", "/haggle/receipts/export", h_export, "export_receipts", returns_result=False,
                 public_doc="export sandbox receipts as CSV and JSON"),
        Endpoint("POST", "/haggle/overview", h_overview, "view_purchases", returns_result=False,
                 public_doc="list purchase orders, quotes, approvals and orders"),
        Endpoint("POST", "/haggle/metrics", h_metrics, "view_metrics", returns_result=False,
                 public_doc="this workspace's product metrics: completions, next use, sandbox payments, refunds, savings"),
        Endpoint("GET", "/haggle/purchases", h_purchases, "list_purchases", returns_result=False,
                 public_doc="your purchase orders with the newest version of each quote"),
        Endpoint("POST", "/haggle/purchases/delete", h_delete, "delete_purchase", returns_result=False,
                 public_doc="delete a purchase order (po_id) or one quote (thread_id) and everything made from it"),
        Endpoint("GET", "/haggle/data/export", h_data_export, "export_haggle_data", returns_result=False,
                 public_doc="everything you entered, as one JSON file"),
        Endpoint("POST", "/haggle/data/import", h_data_import, "import_haggle_data", returns_result=False, required=("data",),
                 public_doc="load a file written by the export; every quote is checked again"),
    ],
    on_superseded=on_superseded,
)
