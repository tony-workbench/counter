"""Haggle orders: sandbox submission through the transaction module, delivery and dispute, and the buyer's stop.

No real money path exists in this build. A submission is refused unless the approval still holds for exactly the
values it was bound to; a charge is made at most once per request key.
"""
from __future__ import annotations

import re
from typing import Any

from ..core.controls import Paused
from ..core.envelope import Evidence, Result
from ..core.ids import new_id, now_iso
from ..core.kit import Context, InputError
from ..core.ledger import SavingError, check_saving
from . import engine, store, transactions
from .engine import RULE_VERSION
from .support import SANDBOX, _todo_after

# ---------------------------------------------------------------- submission (transaction module)

def _submit_request(payload: dict) -> tuple[str, str, str]:
    """(request key, approval id, sandbox fault) of a submission, each checked."""
    request_key = str(payload["request_key"]).strip()
    if not re.fullmatch(r"[A-Za-z0-9._:-]{8,80}", request_key):
        raise InputError("request_key must be 8-80 letters, digits, dot, dash, colon or underscore")
    approval_id = str(payload["approval_id"])
    fault = (payload.get("sandbox") or {}).get("fault", "none")
    if fault not in transactions.RAIL_FAULTS:
        raise InputError(f"sandbox.fault must be one of {', '.join(transactions.RAIL_FAULTS)}")
    return request_key, approval_id, fault


def h_submit(ctx: Context, payload: dict) -> Result:
    request_key, approval_id, fault = _submit_request(payload)
    db, ws = ctx.db, ctx.workspace_id
    existing = store.get(db, ws, "order", request_key)
    if existing is not None:
        return _order_result(ctx, existing, "duplicate", "Duplicate request: this request key was already submitted. No second charge.", [])
    appr = store.get(db, ws, "approval", approval_id)
    if appr is None:
        raise PermissionError("no such approval in this workspace")
    if engine.binding_digest(appr["binding"]) != appr["binding"].get("binding_digest"):
        ctx.stop("haggle", "forged_quote", {"approval_id": approval_id, "why": "approval binding does not match its digest"})
        raise Paused("capability:haggle", "forged_quote: an approval's bound values were altered; Haggle is paused")
    eval_row = db.one("SELECT result_id, stale FROM results WHERE result_id=? AND workspace_id=?", (appr["binding"]["eval_result_id"], ws))
    reasons = transactions.reverify(db, ws, appr, payload.get("seller_checkout"), eval_row)
    if reasons:
        # Another submit can consume the approval between the first lookup and revalidation.
        existing = store.get(db, ws, "order", request_key)
        if existing is not None:
            return _order_result(ctx, existing, "duplicate", "Duplicate request: this request key was already submitted. No second charge.", [])
        return _refused(ctx, appr, reasons)
    order_id = new_id("ord")
    r = transactions.reserve(db, ws, approval_id, request_key, order_id)
    if r["duplicate"] is not None:
        return _order_result(ctx, r["duplicate"], "duplicate", "Duplicate request: this request key was already submitted. No second charge.", [])
    if not r["ok"]:
        return _refused(ctx, appr, r["reasons"])
    return _charge_reserved(ctx, appr, request_key, r["order"], fault)


def _charge_reserved(ctx: Context, appr: dict, request_key: str, reserved: dict, fault: str) -> Result:
    """Charge the sandbox rail once for a reserved order and settle the order whatever the rail answers."""
    db, ws = ctx.db, ctx.workspace_id
    rail = transactions.SandboxRail(db, ws)

    def unauthorized(detail: dict) -> None:
        ctx.stop("haggle", "unauthorized_transaction", detail)
    try:
        charge, trail = transactions.charge_with_ledger_check(rail, request_key, reserved, fault, unauthorized)
    except transactions.StoppedByBuyer as exc:
        # the buyer's own stop landed between the reservation and the charge: nothing charged, hold released,
        # and Haggle stays on (a buyer stop is not an unauthorized transaction)
        order = transactions.settle(db, ws, request_key, None, f"stopped: {exc}", stopped=True)
        return _order_result(ctx, order, "stopped", "You stopped buying before the charge. Nothing was charged and the budget hold "
                             "was released.", [f"stopped: {exc}"])
    except transactions.Unauthorized:
        transactions.settle(db, ws, request_key, None, "refused: no live reservation matched this charge (stop condition)")
        raise Paused("capability:haggle", "unauthorized_transaction: a charge reached the sandbox rail without a live reservation; "
                     "Haggle is paused") from None
    order = transactions.settle(db, ws, request_key, charge, "; ".join(trail))
    if charge:
        return _charged(ctx, appr, request_key, order, trail)
    return _order_result(ctx, order, "not_charged", "The sandbox rail did not take the charge; the budget was released.", trail)


def _charged(ctx: Context, appr: dict, request_key: str, order: dict, trail: list) -> Result:
    """After a sandbox charge: the payment metric, the saving against the first quote, and the to-do."""
    db, ws = ctx.db, ctx.workspace_id
    b = appr["binding"]
    ctx.metric("payment", {"kind": "sandbox_charge", "amount_minor": b["amount_minor"], "currency": b["currency"], "sandbox": True})
    saving = _saving_for(ctx, b)
    order["saving"] = saving
    with db.tx() as c:
        store.put(c, ws, "order", request_key, order)
    if saving.get("counted"):
        ctx.metric("saving", saving["value"])
    _todo_after(ctx, f"haggle:thread:{b['thread_id']}", f"{b['item'].get('title') or 'Purchase'}: submitted in the sandbox",
                f"{engine.fmt(b['amount_minor'], b['currency'])} to {b['seller_id']}. Record the delivery when it arrives.", "View receipt", "handled")
    return _order_result(ctx, order, "charged_sandbox", "Submitted in the sandbox and charged once. No real money moved.", trail)


def _saving_for(ctx: Context, b: dict) -> dict:
    versions = store.quote_versions(ctx.db, ctx.workspace_id, b["thread_id"])
    if not versions:
        return {"counted": False, "why": "no quote history"}
    initial, final = versions[0], next((v for v in versions if v["digest"] == b["quote_digest"]), versions[-1])
    if initial["version"] == final["version"]:
        return {"counted": False, "why": "the first quote was accepted; there is no price difference to count"}
    status = initial.get("status_for_saving") or ("expired" if initial.get("expired_at_evaluation") else "valid")
    val = engine.saving_value({**initial, "status_for_saving": status, "ref": f"{initial['thread_id']}:v{initial['version']}"},
                              {**final, "ref": f"{final['thread_id']}:v{final['version']}"})
    try:
        check_saving(val)
    except SavingError as exc:
        return {"counted": False, "why": str(exc), "value": val}
    if val["amount_minor"] <= 0:
        return {"counted": False, "why": "the final price is not lower than the first valid quote", "value": val}
    return {"counted": True, "value": val, "display": engine.fmt(val["amount_minor"], val["currency"])}


def _refused(ctx: Context, appr: dict, reasons: list) -> Result:
    b = appr["binding"]
    text = "Refused: " + " | ".join(reasons)
    src = f"submission:{appr['approval_id']}"
    ev = Evidence(source=src, kind="computation", quote=text, version=RULE_VERSION, text_range=[0, len(text)], locator={"field": "refusal"})
    data = {"summary": "Not submitted. " + "; ".join(reasons) + ".", "reasons": reasons, "approval_id": appr["approval_id"],
            "charged": False, "label": SANDBOX, "seller_id": b["seller_id"], "amount": engine.money(b["amount_minor"], b["currency"])}
    return Result("haggle", "refused", data, RULE_VERSION, evidence=[ev])


def _order_result(ctx: Context, order: dict, status: str, summary: str, trail: list) -> Result:
    text = (f"Order {order['order_id']} request {order['request_key']}: {order['state']} "
            f"{engine.fmt(order['amount_minor'], order['currency'])} to {order['payee_ref']}")
    src = f"order:{order['order_id']}"
    ev = Evidence(source=src, kind="ledger", quote=text, version=order.get("created_at", ""), text_range=[0, len(text)],
                  locator={"field": "order"}, note=SANDBOX)
    charges = [c for c in store.all_of(ctx.db, ctx.workspace_id, "sandbox_charge") if c.get("approval_id") == order["approval_id"]]
    data = {"summary": summary, "order": order, "trail": trail, "label": SANDBOX, "charges_for_this_approval": len(charges),
            "real_money": "No real money path exists in this build.", "charged": order["state"] in ("charged", "delivered", "tracking", "dispute", "refunded")}
    return Result("haggle", status, data, RULE_VERSION, evidence=[ev], solved=status == "charged_sandbox")


# ---------------------------------------------------------------- delivery and dispute

def _on_delivered(ctx: Context, payload: dict, order: dict, note: str, today: str) -> list:
    order["state"] = "delivered"
    order["delivery"] = {"at": now_iso(), "note": note}
    return ["Record the inspection or trial result"]


def _on_trial_passed(ctx: Context, payload: dict, order: dict, note: str, today: str) -> list:
    order["state"] = "accepted"
    order["trial"] = {"passed": True, "note": note, "at": now_iso()}
    ctx.metric("task_completed", {"kind": "order_accepted", "order_id": order["order_id"], "sandbox": True})
    return []


def _on_trial_failed(ctx: Context, payload: dict, order: dict, note: str, today: str) -> list:
    order["state"] = "dispute"
    order["trial"] = {"passed": False, "note": note, "at": now_iso()}
    order["dispute"] = {"opened": now_iso(), "reason": note or "trial failed", "steps": ["Ask the seller for a return or refund",
                                                                                          "If refused, open a dispute with the platform"]}
    return order["dispute"]["steps"]


def _on_undelivered(ctx: Context, payload: dict, order: dict, note: str, today: str) -> list:
    """Not delivered: a dispute once the expected date has passed, tracking until then."""
    expected = str(payload.get("expected_by") or order.get("expected_by") or "")
    order["expected_by"] = expected or None
    if expected and today > expected:
        order["state"] = "dispute"
        order["dispute"] = {"opened": now_iso(), "reason": f"not delivered by {expected}",
                            "steps": ["Ask the seller for tracking", "Open a dispute with the platform for non-delivery"]}
        return order["dispute"]["steps"]
    order["state"] = "tracking"
    order["tracking"] = {"ref": str(payload.get("tracking") or "")[:80], "checked": now_iso()}
    return ["Check tracking again" + (f" after {expected}" if expected else ""), "Open a dispute if it does not arrive"]


def _on_refund_received(ctx: Context, payload: dict, order: dict, note: str, today: str) -> list:
    """A refund the buyer confirms having received, never more than what was charged."""
    if payload.get("user_confirmed") is not True:
        raise InputError("confirm the refund you actually received (user_confirmed: true)")
    amt = engine.to_minor(payload.get("amount"), order["currency"])
    if amt <= 0 or amt > order["amount_minor"]:
        raise InputError("refund must be more than zero and no more than what was charged")
    order["state"] = "refunded"
    order["refund"] = {"amount_minor": amt, "at": now_iso(), "user_confirmed": True}
    ctx.metric("refund", {"amount_minor": amt, "currency": order["currency"], "user_confirmed": True, "sandbox": True})
    return []


_DELIVERY_EVENTS = {"delivered": _on_delivered, "trial_passed": _on_trial_passed, "trial_failed": _on_trial_failed,
                    "undelivered": _on_undelivered, "refund_received": _on_refund_received}


def _order_by_id(ctx: Context, order_id: Any) -> dict:
    order = None
    for o in store.all_of(ctx.db, ctx.workspace_id, "order"):
        if o["order_id"] == order_id:
            order = o
    if order is None:
        raise PermissionError("no such order in this workspace")
    return order


def h_delivery(ctx: Context, payload: dict) -> Result:
    order = _order_by_id(ctx, payload["order_id"])
    event = payload.get("event")
    if event not in ("delivered", "trial_passed", "trial_failed", "undelivered", "refund_received"):
        raise InputError("event must be delivered, trial_passed, trial_failed, undelivered or refund_received")
    if order["state"] in ("reserved", "not_charged", "stopped_by_buyer"):
        raise InputError("this order was not charged; there is nothing to track")
    note = str(payload.get("note") or "").strip()[:1000]
    today = now_iso()[:10]
    nxt = _DELIVERY_EVENTS[event](ctx, payload, order, note, today)
    order["events"].append({"at": now_iso(), "event": event, "note": note})
    ctx.after(lambda conn, res: store.put(conn, ctx.workspace_id, "order", order["request_key"], order))
    text = f"{event} recorded for order {order['order_id']} on {today}" + (f": {note}" if note else "")
    src = f"order-event:{order['order_id']}:{len(order['events'])}"
    ev = Evidence(source=src, kind="user_input", quote=text, version=today, text_range=[0, len(text)], locator={"field": event})
    if event in ("trial_failed",) or order["state"] == "dispute":
        _todo_after(ctx, f"haggle:order:{order['order_id']}", f"{order['item'].get('title') or 'Order'}: dispute", "; ".join(nxt), "Open dispute steps", "today")
    elif order["state"] in ("accepted", "refunded"):
        _todo_after(ctx, f"haggle:order:{order['order_id']}", f"{order['item'].get('title') or 'Order'}: {order['state']}", "Receipt kept", "View receipt", "handled")
    return Result("haggle", order["state"], {"summary": f"Order is now {order['state']}.", "order": order, "next_steps": nxt, "label": SANDBOX},
                  RULE_VERSION, evidence=[ev])


# ---------------------------------------------------------------- buyer stop

def h_stop(ctx: Context, payload: dict) -> Result:
    po_id = payload.get("po_id")
    pos = {}
    for p in store.all_of(ctx.db, ctx.workspace_id, "po_version"):
        if po_id in (None, "", p["po_id"]):
            if p["po_id"] not in pos or p["version"] > pos[p["po_id"]]["version"]:
                pos[p["po_id"]] = p
    if po_id and not pos:
        raise InputError(f"no purchase order {po_id} in this workspace")
    reason = str(payload.get("reason") or "buyer stopped").strip()[:300]
    report = {"stopped_orders": sorted(pos), "approvals_revoked": [], "reservations_released": []}
    with ctx.db.tx() as c:
        for pid, cur in pos.items():
            if cur.get("state") != "stopped":
                nv = {**{k: v for k, v in cur.items() if not k.startswith("_")}, "version": cur["version"] + 1, "state": "stopped",
                      "stopped_at": now_iso(), "stop_reason": reason, "created_at": now_iso()}
                store.put(c, ctx.workspace_id, "po_version", f"{pid}:{nv['version']}", nv)
            for a in store.all_of(c, ctx.workspace_id, "approval"):
                if a["binding"]["po_id"] == pid and a.get("state") == "live":
                    a["state"] = "revoked_by_buyer"
                    store.put(c, ctx.workspace_id, "approval", a["approval_id"], a)
                    report["approvals_revoked"].append(a["approval_id"])
            for r in store.all_of(c, ctx.workspace_id, "reservation"):
                if r["po_id"] == pid and r.get("state") == "reserved":
                    r["state"] = "released"
                    r["released_by"] = "buyer_stop"
                    store.put(c, ctx.workspace_id, "reservation", r["approval_id"], r)
                    report["reservations_released"].append(r["approval_id"])
    text = f"Stopped by the buyer at {now_iso()}: {reason}"
    ev = Evidence(source="buyer-stop", kind="user_input", quote=text, version=now_iso(), text_range=[0, len(text)])
    data = {"summary": f"Stopped. {len(report['approvals_revoked'])} approval(s) revoked, {len(report['reservations_released'])} reservation(s) released. "
                       "Charges already made stay on the receipt; use delivery and dispute for them.", **report, "label": SANDBOX}
    return Result("haggle", "stopped", data, RULE_VERSION, evidence=[ev])
