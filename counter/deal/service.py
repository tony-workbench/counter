"""The counter's routes: open a counter, start a deal, send a message, read the thread, leave.

Every route answers only for the workspace whose token made the call. A deal has two workspaces on it, the buyer's and
the shop's; each reads the whole thread of a deal it is on and nothing of any other deal. What a message may carry is
fixed per kind in `thread.KINDS`, and the order of a purchase is checked in `thread._check_order`.
"""
from __future__ import annotations

from typing import Any, Callable

from ..core.kit import Context, Endpoint, InputError, Product, boolean, obj, text, whole
from . import thread

RULE_VERSION = "deal-rules-2026.12.1"
Handler = Callable[[Context, dict[str, Any]], dict[str, Any]]


def _wrap(fn: Handler) -> Handler:
    def handler(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
        try:
            return fn(ctx, p)
        except thread.DealError as e:
            raise InputError(str(e)) from None
    return handler


@_wrap
def open_counter(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    return thread.open_counter(ctx.db, ctx.workspace_id, p.get("title"))


@_wrap
def list_counters(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    return {"counters": thread.counters(ctx.db, ctx.workspace_id)}


@_wrap
def close_counter(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    return thread.close_counter(ctx.db, ctx.workspace_id, p.get("counter_id"))


@_wrap
def start(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    return thread.start(ctx.db, ctx.workspace_id, p.get("code"), p.get("subject"))


@_wrap
def send(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    return thread.send(ctx.db, ctx.workspace_id, p.get("deal_id"), p.get("kind"), p.get("fields"), p.get("reply_to"), p.get("request_key"))


@_wrap
def view(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    after = p.get("after", 0)
    if isinstance(after, str) and after.isdigit():
        after = int(after)
    return thread.view(ctx.db, ctx.workspace_id, p.get("deal_id"), after)


@_wrap
def list_deals(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    return {"deals": thread.deals(ctx.db, ctx.workspace_id)}


@_wrap
def leave(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    if p.get("confirm") is not True:
        raise InputError("leaving erases your messages on this deal and closes it: send confirm: true")
    out = thread.leave(ctx.db, ctx.workspace_id, p.get("deal_id"))
    ctx.kit.lifecycle.purge_items(ctx.workspace_id, product_rows={"deal": {"left": [out["deal_id"]]}})   # so a restored backup erases it again
    return out


@_wrap
def check(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    return thread.note_check(ctx.db, ctx.workspace_id, p.get("deal_id"), p.get("seq"), p.get("tool"), p.get("result_id"))


def kinds(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    return {"kinds": [{"kind": k, "from": v["from"], "fields": sorted(v["fields"]), "required": list(v["required"])} for k, v in thread.KINDS.items()]}


# Type and upper bound of every input, checked at the gateway before the handler (core/kit.check_fields). A number in a
# GET arrives as text, so `after` takes both.
_ID, _SEQ = text(200), whole(0, 10 ** 9)
FIELDS = {
    ("POST", "/deal/counters/open"): {"title": text(120)},
    ("POST", "/deal/counters/close"): {"counter_id": _ID},
    ("POST", "/deal/start"): {"code": text(200), "subject": text(200)},
    ("GET", "/deal/thread"): {"deal_id": _ID, "after": (_SEQ, text(12))},
    ("POST", "/deal/send"): {"deal_id": _ID, "kind": text(40), "fields": obj(), "reply_to": _SEQ, "request_key": text(80)},
    ("POST", "/deal/check"): {"deal_id": _ID, "seq": _SEQ, "tool": text(40), "result_id": _ID},
    ("POST", "/deal/leave"): {"deal_id": _ID, "confirm": boolean()},
}


def _ep(method: str, path: str, handler: Handler, purpose: str, doc: str, required: tuple[str, ...] = ()) -> Endpoint:
    return Endpoint(method, path, handler, purpose, required=required, returns_result=False, public_doc=doc,
                    fields=FIELDS.get((method, path), {}))


PRODUCT = Product(
    name="deal", title="The counter", rule_version=RULE_VERSION,
    setup=lambda kit: thread.setup(kit.db),
    on_workspace_exit=thread.forget_workspace,
    on_items_delete=thread.forget_left,
    endpoints=[
        _ep("POST", "/deal/counters/open", open_counter, "open_counter", "A shop opens a counter and gets the code that buyers start deals with", ("title",)),
        _ep("GET", "/deal/counters", list_counters, "list_counters", "The counters this workspace opened"),
        _ep("POST", "/deal/counters/close", close_counter, "close_counter", "Stop new deals at a counter", ("counter_id",)),
        _ep("POST", "/deal/start", start, "start_deal", "A buyer starts a deal at the counter a code opens", ("code", "subject")),
        _ep("GET", "/deal/list", list_deals, "list_deals", "The deals this workspace is on, as buyer or as shop"),
        _ep("GET", "/deal/thread", view, "view_deal", "One deal: your side, the stage of the purchase and the messages", ("deal_id",)),
        _ep("POST", "/deal/send", send, "send_message", "Put one message of a fixed kind on a deal", ("deal_id", "kind")),
        _ep("POST", "/deal/check", check, "note_check", "Remember which of your saved results checked a message; only you see it",
            ("deal_id", "seq", "tool", "result_id")),
        _ep("POST", "/deal/leave", leave, "leave_deal", "Leave a deal: your messages are erased from it and it closes", ("deal_id",)),
        _ep("GET", "/deal/kinds", kinds, "list_message_kinds", "The kinds of message, who sends each and the fields it may carry"),
    ],
)
