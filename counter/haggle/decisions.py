"""Haggle buyer decisions on one evaluated quote: reject, keep negotiating, ask for the terms, or approve.

An approval is advice or a sandbox approval, bound to seller, item, amount, validity and quote digest. Nothing here
submits anything; submission is in orders.py and transactions.py.
"""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import timedelta
from typing import Any

from ..core import dossier
from ..core.envelope import Evidence, Result
from ..core.ids import new_id, now, now_iso
from ..core.kit import Context, InputError
from . import engine, store, transactions
from .engine import RULE_VERSION
from .support import APPROVAL_TTL_HOURS, SANDBOX, _todo_after, guard_evidence

# ---------------------------------------------------------------- results lookup

RESULT_COLUMNS = ("result_id, workspace_id, product, status, rule_version, checked_at, input_digest, input_json, body_json, "
                  "supersedes, stale, stale_reason, frozen, dossier_id, solved")   # every column of `results`, in table order


def _eval_row(ctx: Context, result_id: str) -> tuple[sqlite3.Row, dict[str, Any]]:
    row = ctx.db.one(f"SELECT {RESULT_COLUMNS} FROM results WHERE result_id=?", (str(result_id),))
    if row is None or row["workspace_id"] != ctx.workspace_id or row["product"] != "haggle":
        raise PermissionError("no such Haggle result in this workspace")
    body = json.loads(row["body_json"])
    route = json.loads(row["input_json"])["route"]
    if route != ["POST", "/quotes/evaluate"]:
        raise InputError("approve or decide on a quote evaluation (POST /quotes/evaluate result)")
    return row, body


# ---------------------------------------------------------------- buyer decisions

def _decide_reject(ctx: Context, payload: dict, row: sqlite3.Row, d: dict, ev: list, reason: str, thread_id: str) -> Result:
    """The buyer rejects the quote: the reason is kept, and the quote is never a savings starting point."""
    title = d.get("item_title") or "Purchase"
    if not reason:
        raise InputError("a rejection needs a reason (it is kept and shown later)")
    reasons = [b["detail"] for b in d.get("block_reasons", [])] + [p["detail"] for p in d.get("pause_reasons", [])]
    _todo_after(ctx, f"haggle:thread:{thread_id}", f"{title}: purchase quote rejected", reason, "View reason", "handled")
    ctx.after(lambda conn, res: _thread_note(conn, ctx.workspace_id, thread_id, "buyer_decision", f"rejected: {reason}"))
    ctx.after(lambda conn, res: _mark_rejected(conn, ctx.workspace_id, thread_id, d["quote"]["version"], d["quote"]["digest"], reason))
    data = {"summary": f"Quote rejected. Your reason: {reason}", "reason": reason, "rule_findings": reasons,
            "evaluation_id": row["result_id"], "thread_id": thread_id}
    return Result("haggle", "rejected", data, RULE_VERSION, evidence=ev)


def _decide_keep_negotiating(ctx: Context, payload: dict, row: sqlite3.Row, d: dict, ev: list, reason: str, thread_id: str) -> Result:
    """The buyer counters: the message is recorded for the buyer to send, and one negotiation round is used."""
    title = d.get("item_title") or "Purchase"
    counter = d.get("counter_offer")
    msg = str(payload.get("message") or (counter or {}).get("message") or "").strip()
    if not msg:
        raise InputError("send message: what you want to tell the seller")
    if d.get("rounds_left", 0) <= 0:
        raise InputError("no negotiation rounds left under this purchase order; change max_rounds in a new version to continue")
    if re.search(r"\$\s?\d", msg) and counter and engine.to_minor(re.search(r"\$\s?\d[\d,]*(?:\.\d{1,2})?", msg).group(0).replace(" ", ""), d["currency"]) > counter["amount"]["minor"]:
        raise InputError(f"that counter is above your remaining budget of {counter['amount']['display']}")

    def _do(conn: sqlite3.Connection, res: Result) -> None:
        t = store.get(conn, ctx.workspace_id, "thread", thread_id) or {"thread_id": thread_id, "messages": [], "rounds_used": 0}
        t["messages"].append({"from": "buyer", "text": msg, "at": now_iso(), "kind": "counter_offer", "version": d["quote"]["version"]})
        t["rounds_used"] = int(t.get("rounds_used", 0)) + 1
        store.put(conn, ctx.workspace_id, "thread", thread_id, t)
    ctx.after(_do)
    _todo_after(ctx, f"haggle:thread:{thread_id}", f"{title}: counter-offer sent", "Waiting for the seller's new version",
                "Keep negotiating", "today")
    data = {"summary": "Counter-offer recorded for you to send to the seller. Haggle does not contact sellers by itself.",
            "message": msg, "rounds_left": d.get("rounds_left", 0) - 1, "budget_kept": d["budget"], "thread_id": thread_id,
            "evaluation_id": row["result_id"]}
    return Result("haggle", "negotiating", data, RULE_VERSION, evidence=ev)


def _decide_ask_terms(ctx: Context, payload: dict, row: sqlite3.Row, d: dict, ev: list, reason: str, thread_id: str) -> Result:
    """The buyer asks for the service terms: a hand-off to Fine Print is proposed and the budget stays."""
    title = d.get("item_title") or "Purchase"
    values = {"seller_id": (d["quote"].get("seller") or {}).get("seller_id"), "item_title": title,
              "quote_version": d["quote"]["version"], "contract_ref": payload.get("contract_ref") or f"service-terms:{thread_id}"}
    hand = dossier.propose(ctx.db, ctx.workspace_id, {"product": "haggle", "result_id": row["result_id"]}, "fineprint", values,
                           payload.get("dossier_id"))
    msg = "Please send the full service terms, including whether the service renews and how to cancel."
    ctx.after(lambda conn, res: _thread_note(conn, ctx.workspace_id, thread_id, "buyer_message", msg))
    data = {"summary": "Asked the seller for the service terms; the budget stays " + d["budget"]["display"] + ".",
            "message_to_seller": msg, "handoff": hand, "budget_kept": d["budget"], "thread_id": thread_id,
            "evaluation_id": row["result_id"], "next_steps": ["Open the terms in Fine Print when they arrive", "Evaluate the next quote version"]}
    return Result("haggle", "asked_terms", data, RULE_VERSION, evidence=ev)


_DECISIONS = {"reject": _decide_reject, "keep_negotiating": _decide_keep_negotiating, "ask_terms": _decide_ask_terms}


def h_decide(ctx: Context, payload: dict) -> Result:
    row, body = _eval_row(ctx, payload["evaluation_id"])
    decision = payload.get("decision")
    d = body["data"]
    thread_id = d["quote"]["thread_id"]
    reason = str(payload.get("reason") or "").strip()[:500]
    ev = [Evidence.from_dict(e) for e in body["evidence"] if e.get("kind") in ("document", "user_input", "computation")][:6]
    decide = _DECISIONS.get(decision) if isinstance(decision, str) else None
    if decide is None:
        raise InputError("decision must be reject, keep_negotiating or ask_terms")
    return decide(ctx, payload, row, d, ev, reason, thread_id)


def _mark_rejected(conn: sqlite3.Connection, ws: str, thread_id: str, version: int, qdigest: str, reason: str) -> None:
    """A quote the buyer rejected is never a savings starting point (core.ledger.check_saving refuses 'rejected')."""
    rec = store.get(conn, ws, "quote_version", f"{thread_id}:{version}")
    if rec is not None and rec.get("digest") == qdigest:
        rec["status_for_saving"] = "rejected"
        rec["rejected_reason"] = reason
        store.put(conn, ws, "quote_version", f"{thread_id}:{version}", rec)


def _thread_note(conn: sqlite3.Connection, ws: str, thread_id: str, kind: str, text: str) -> None:
    t = store.get(conn, ws, "thread", thread_id) or {"thread_id": thread_id, "messages": [], "rounds_used": 0}
    t["messages"].append({"from": "buyer", "text": text, "at": now_iso(), "kind": kind})
    store.put(conn, ws, "thread", thread_id, t)


# ---------------------------------------------------------------- approval (advice or sandbox)

def h_approve(ctx: Context, payload: dict) -> Result:
    if payload.get("confirm") is not True:
        raise InputError("an approval needs confirm: true from you")
    row, body = _eval_row(ctx, payload["evaluation_id"])
    if row["stale"]:
        raise InputError("this evaluation was replaced by a correction; approve the newest one")
    d = body["data"]
    if d.get("status") != "within_budget" or not d.get("approvable"):
        left = [p["detail"] for p in d.get("pending_approval", []) if p.get("blocking")] + \
               [b["detail"] for b in d.get("block_reasons", [])] + [p["detail"] for p in d.get("pause_reasons", [])]
        raise InputError("this quote cannot be approved yet: " + ("; ".join(left) or d.get("status", "")))
    po = store.current_po(ctx.db, ctx.workspace_id, d["purchase_order"]["po_id"])
    if po is None or po["version"] != d["purchase_order"]["version"]:
        raise InputError("the purchase order changed after this evaluation; evaluate the quote again")
    if po.get("state") == "stopped":
        raise InputError("you stopped buying on this purchase order")
    versions = store.quote_versions(ctx.db, ctx.workspace_id, d["quote"]["thread_id"])
    if not versions or versions[-1]["digest"] != d["quote"]["digest"]:
        raise InputError("the seller sent a newer quote version; evaluate and approve that version")
    qv = versions[-1]
    vu = d.get("valid_until")
    ttl = transactions.iso(now() + timedelta(hours=APPROVAL_TTL_HOURS))
    valid_until = min(vu, ttl) if vu else ttl
    if vu and now_iso() > vu:
        raise InputError("the quote has expired; ask the seller for a new one")
    qlike = {"seller": d["quote"]["seller"], "item": d["quote"]["item"], "thread_id": qv["thread_id"], "version": qv["version"]}
    binding = engine.approval_binding(po, qlike, d, row["result_id"], qv["digest"], valid_until)
    submittable = po["authority"]["mode"] == "sandbox_submit"
    approval = {"approval_id": new_id("appr"), "binding": binding, "state": "live", "submittable": submittable,
                "created_at": now_iso(), "approved_by": "you", "mode": po["authority"]["mode"], "label": SANDBOX}
    ctx.after(lambda conn, res: store.put(conn, ctx.workspace_id, "approval", approval["approval_id"], {**approval, "result_id": res.result_id}))
    text = (f"Approval {approval['approval_id']}: {binding['seller_id']} / {binding['item']['product_version']} x{binding['item']['quantity']} / "
            f"{engine.fmt(binding['amount_minor'], binding['currency'])} / valid until {binding['valid_until']} / quote {binding['quote_digest']}")
    src = f"approval:{approval['approval_id']}"
    ev = Evidence(source=src, kind="computation", quote=text, version=binding["binding_digest"], text_range=[0, len(text)],
                  locator={"field": "binding"}, note="The approval is bound to these values; any change voids it.")
    guard_evidence(ctx, [ev], {src: text})
    data = {"summary": ("Approved in the sandbox. The transaction module can submit it once, for exactly these values."
                        if submittable else "Approved as advice only. Haggle submits nothing; pay on your own if you decide to buy."),
            "approval": approval, "label": SANDBOX, "real_money": "No real money path exists in this build.",
            "next_steps": ["Submit in the sandbox"] if submittable else ["Pay the seller yourself if you decide to buy"]}
    ctx.metric("task_completed", {"kind": "quote_approved", "mode": po["authority"]["mode"]})
    _todo_after(ctx, f"haggle:thread:{d['quote']['thread_id']}", f"{d.get('item_title') or 'Purchase'}: approved ({'sandbox' if submittable else 'advice'})",
                f"{engine.fmt(binding['amount_minor'], binding['currency'])} to {binding['seller_id']}", "Open approval", "today")
    return Result("haggle", "approved_sandbox" if submittable else "approved_advice", data, RULE_VERSION, evidence=[ev])


def on_superseded(ctx: Context, conn: sqlite3.Connection, old_body: dict, new_result: Result) -> None:
    """A correction made a new evaluation: unsubmitted approvals bound to the old one expire by version."""
    expired = []
    for a in store.all_of(conn, ctx.workspace_id, "approval"):
        if a["binding"].get("eval_result_id") == old_body.get("result_id") and a.get("state") == "live":
            a["state"] = "expired_by_version"
            a["expired_reason"] = f"evaluation replaced by {new_result.result_id}"
            store.put(conn, ctx.workspace_id, "approval", a["approval_id"], a)
            expired.append(a["approval_id"])
    new_result.data.setdefault("_correction", {})["expired_approvals"] = expired
    if expired:
        new_result.data.setdefault("notes", []).append(f"{len(expired)} unsubmitted approval(s) expired because this result replaced the old one.")
