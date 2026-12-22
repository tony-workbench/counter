"""Structured message interface: chat interface and structured messages for other software.

A message is a JSON object. It reaches the same business layer as HTTP and the SDK.

  {"type": "request", "id": "m1", "call": "GET /policies", "purpose": "look_up_policy", "payload": {...}}
  {"type": "correct", "id": "m2", "result_id": "res_...", "corrections": {"items.0.delivered_on": "2026-12-03"}}
  {"type": "todos", "id": "m3"}
  {"type": "route", "id": "m4", "text": "Order #123 delivered Dec 1"}
  {"type": "describe"}  -> lists every call, its purpose and its required inputs (for other software)

Replies: {"type": "result" | "error" | "todos" | "route" | "describe", "in_reply_to": id, ...}.
"""
from __future__ import annotations

from . import router
from .core.kit import Toolkit


def own_stores(kit: Toolkit, token: str) -> list[dict]:
    """The stores in the caller's own book; none without a session."""
    from .core.workspaces import AuthError
    from .policybook import store
    try:
        return store.stores(kit.db, kit.session(token)["workspace_id"])
    except AuthError:
        return []


def describe(kit: Toolkit) -> dict:
    calls = []
    for (method, path), (product, ep) in sorted(kit.routes.items()):
        calls.append({"call": f"{method} {path}", "product": product.name, "purpose": ep.purpose,
                      "required": list(ep.required), "doc": ep.public_doc})
    return {"type": "describe", "protocol": "counter-chat/1", "calls": calls}


def handle(kit: Toolkit, token: str, msg: dict) -> dict:
    from .core import log
    from .core.kit import InputError
    from .server import error_body
    mid = msg.get("id")
    kind = msg.get("type")
    try:
        if kind == "describe":
            return {**describe(kit), "in_reply_to": mid}
        if kind == "route":
            return {"type": "route", "in_reply_to": mid, **router.classify(msg.get("text", ""), msg.get("filename", ""), own_stores(kit, token))}
        if kind == "todos":
            return {"type": "todos", "in_reply_to": mid, **kit.todos(token)}
        if kind == "correct":
            return {"type": "result", "in_reply_to": mid, **kit.correct(token, msg["result_id"], msg.get("corrections", {}))}
        if kind == "request":
            call = msg["call"]
            if not isinstance(call, str) or len(call.split(" ", 1)) != 2:
                raise InputError('call must be a method and a path, such as "POST /returns/resolve"')
            method, path = call.split(" ", 1)
            out = kit.call(token, method, path, msg.get("payload", {}), purpose=msg.get("purpose"), idem_key=msg.get("idempotency_key"))
            return {"type": "result", "in_reply_to": mid, "result": out}
        return {"type": "error", "in_reply_to": mid, "error": "unknown_type", "message": f"unknown message type {kind!r}"}
    except KeyError as exc:
        return {"type": "error", "in_reply_to": mid, "error": "input_error", "message": f"missing field {exc}"}
    except Exception as exc:  # noqa: BLE001
        code, err = error_body(exc)
        if code == 500:
            log.error(exc, "chat " + (kind if kind in ("describe", "route", "todos", "correct", "request") else "message"))
        return {"type": "error", "in_reply_to": mid, "status": code, **err}
