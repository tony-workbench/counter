"""Bill Split service: who owes what on one invoice or receipt.

  POST /billsplit/split   purpose "split_bill"
    the bill, one of:
      bill          typed: {currency, lines: [{item, price}], subtotal, tax, service, tip, discount, total}; an amount
                    is the text as printed ("14.00") or whole minor units (price_minor, total_minor, ...)
      invoice_text  the text of an invoice or receipt, with currency
      deal_id       a Counter deal this workspace is on: its invoice message is the bill
      photo_base64  a photo; read only when the person running Counter turned a reader on. It is read twice, and a
                    name or amount counts only when both readings give it; where they differ the result asks, with
                    both readings as `choices`
    who had what:
      who           {person: [line numbers, item names, or {"line": n, "parts": k}]}
      rest          the people who share every line nobody else was given (a list, true for everyone, or a group's name)
      people        everyone who pays (a list, or the name of a remembered group)
      message       free text; mapped by a reader, when one is on, into that same structure
    tip: add_tip {"percent": "20"} or {"amount": "5.00"}; tip_confirmed true answers a tip question
    fixes: [{"what": "3" | "subtotal" | "total" | "charge: tax" | "charge #2", "amount": "15.00"}] corrects what the bill
           says; {"what": "3", "item": "Margherita"} corrects a line's name, {"what": "subtotal", "not_printed": true}
           says the paper prints none. A fix is also how one of two differing readings of a photo is picked.
  POST /billsplit/remember, GET /billsplit/habits, POST /billsplit/forget   usual groups and the usual tip

A bill that does not add up is never split: the result names the line that looks misread. A line nobody had, a tip
over 50 percent or a second tip on a printed one is a question, not a guess. Shares are whole minor units that add up
to the total exactly (largest remainder); tax, service and tip follow each person's items in proportion.
"""
from __future__ import annotations

import base64
import binascii
import sqlite3
from typing import Any, Optional

from ..core.envelope import Evidence, Missing, Result
from ..core.kit import Context, Endpoint, InputError, Product
from ..core.lifecycle import delete_photo_result
from ..core.model import ModelMalformed, ModelTimeout
from ..core.money import MINOR_DIGITS, Money
from ..core.reader import read_twice
from . import engine, intake

NAME = "billsplit"
RULE_VERSION = "billsplit-rules-2026.12.2"
GROUP, HABIT = "group", "habit"
DEFAULT_GROUP = "usual"
MAX_PHOTO_BYTES = 8 * 1024 * 1024
TYPE_BILL = ("Type the bill: bill.currency, bill.lines as [{item, price}], and bill.subtotal, bill.tax, bill.service, bill.tip "
             "and bill.total as printed.")
TYPE_WHO = "Say who had what: who as {person: [line numbers]}, and rest for the people who share every other line."
STATUS = {"split": "split", "flag": "does_not_add_up", "ask": "needs_input"}


# ---------------------------------------------------------------- what is remembered
def _habits(ctx: Context) -> dict[str, Any]:
    groups = {r["body"]["name"]: r["body"]["people"] for r in ctx.records(GROUP)}
    tip = next((r["body"].get("usual_tip") for r in ctx.records(HABIT) if r["dedup_key"] == "usual_tip"), None)
    return {"groups": groups, "usual_tip": tip}


def _group_name(name: Any) -> str:
    if not isinstance(name, str) or not name.strip() or len(name) > 60:
        raise InputError("a group needs a short name")
    return " ".join(name.strip().lower().split())


def _tip_text(value: Any) -> str:
    pct = engine._pct(value)
    if pct is None or not 0 <= pct <= engine.MAX_TIP_PCT:
        raise InputError(f"usual_tip is a percentage from 0 to {engine.MAX_TIP_PCT}, such as \"20%\"")
    return f"{pct:g}"


def _keep(ctx: Context, conn: sqlite3.Connection, groups: dict[str, list[str]], usual_tip: str | None) -> dict[str, Any]:
    kept = {}
    for name, people in groups.items():
        ctx.save_record(conn, GROUP, {"name": name, "people": people}, dedup_key=name)
        kept.setdefault("groups", {})[name] = people
    if usual_tip is not None:
        ctx.save_record(conn, HABIT, {"usual_tip": usual_tip}, dedup_key="usual_tip")
        kept["usual_tip"] = usual_tip
    return kept


def _to_remember(p: dict[str, Any]) -> tuple[dict[str, list[str]], Optional[str]]:
    """(groups, usual tip) asked to be kept by this request."""
    r = p.get("remember") if "remember" in p else p
    if r is None:
        return {}, None
    if not isinstance(r, dict):
        raise InputError("remember must be an object with group and people, and/or usual_tip")
    groups = {}
    if r.get("group") is not None or r.get("people") is not None:
        try:
            people = intake.people_list(r.get("people"))
        except intake.BillError as e:
            raise InputError(str(e)) from None
        if not people:
            raise InputError("a group needs its people")
        groups[_group_name(r.get("group") or DEFAULT_GROUP)] = people
    tip = _tip_text(r["usual_tip"]) if r.get("usual_tip") not in (None, "") else None
    return groups, tip


def remember(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    groups, tip = _to_remember(p)
    if not groups and tip is None:
        raise InputError("give a group with its people, a usual_tip, or both")
    with ctx.db.tx() as c:
        kept = _keep(ctx, c, groups, tip)
    return {"remembered": kept, **_habits(ctx)}


def habits(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    return _habits(ctx)


def forget(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    gone = {"groups": [], "usual_tip": False}
    with ctx.db.tx() as c:
        if p.get("group") is not None:
            name = _group_name(p["group"])
            n = c.execute("DELETE FROM records WHERE workspace_id=? AND product=? AND kind=? AND dedup_key=?",
                          (ctx.workspace_id, NAME, GROUP, name)).rowcount
            gone["groups"] += [name] if n else []
        if p.get("usual_tip") is True:
            n = c.execute("DELETE FROM records WHERE workspace_id=? AND product=? AND kind=? AND dedup_key='usual_tip'",
                          (ctx.workspace_id, NAME, HABIT)).rowcount
            gone["usual_tip"] = bool(n)
    if p.get("group") is None and p.get("usual_tip") is not True:
        raise InputError("say what to forget: group (its name) or usual_tip: true")
    return {"forgotten": gone, **_habits(ctx)}


# ---------------------------------------------------------------- the bill
class _Stop(Exception):
    """The request ends here with this result (a question or a refusal), before any split."""

    def __init__(self, result: Result) -> None:
        super().__init__()
        self.result = result


def _needs(reason: str, field: str, question: str, why: str, extra: dict[str, Any] | None = None, read_by: str | None = None) -> Result:
    data = {"outcome": "needs_input", "reason": reason, "question": question, "summary": question, "read_by": read_by, **(extra or {})}
    return Result(NAME, "needs_input", data, RULE_VERSION, missing=[Missing(field, why, question)])


def _mime(data: bytes) -> str:
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return "image/gif" if data[:6] in (b"GIF87a", b"GIF89a") else ""


def _deal_invoice(ctx: Context, deal_id: Any) -> dict[str, Any]:
    from ..deal import thread
    if not isinstance(deal_id, str):
        raise InputError("deal_id must be text")
    try:
        seen = thread.view(ctx.db, ctx.workspace_id, deal_id)
    except sqlite3.OperationalError:
        raise PermissionError("no such deal in this workspace") from None
    msg = next((m for m in reversed(seen["messages"]) if m["kind"] == "invoice" and not m.get("erased")), None)
    if msg is None:
        raise _Stop(_needs("no_invoice", "deal_id", "This deal has no invoice yet. Type the bill, or wait for the shop's invoice.",
                           "the deal has no invoice message"))
    return msg


def _bill(ctx: Context, p: dict[str, Any]) -> tuple[dict[str, Any], str, list[Evidence], dict[str, Any]]:
    """(reading, read_by, evidence, extra data). Raises _Stop with a question when there is no bill to read."""
    try:
        if p.get("bill") is not None:
            return intake.reading_from_bill(p["bill"]), "typed", [], {}
        if p.get("deal_id") is not None:
            msg = _deal_invoice(ctx, p["deal_id"])
            f = msg["fields"]
            reading, skipped = intake.reading_from_text(f["text"], f["currency"])
            ev = Evidence(source=f"deal:{p['deal_id']}#{msg['seq']}", kind="seller_claim", quote=f["text"], permitted_use="seller_claim",
                          version=str(f.get("invoice_ref") or ""), locator={"deal_id": p["deal_id"], "seq": msg["seq"], "kind": "invoice"},
                          note="the shop's invoice on the deal")
            return reading, "deal_invoice", [ev], {"invoice": {"deal_id": p["deal_id"], "seq": msg["seq"], "invoice_ref": f.get("invoice_ref"),
                                                               "total_on_deal": Money(f["total_minor"], f["currency"]).to_json()},
                                                   "skipped_lines": skipped}
        if p.get("invoice_text") is not None:
            if not isinstance(p["invoice_text"], str) or len(p["invoice_text"]) > intake.MAX_TEXT:
                raise InputError(f"invoice_text must be text of at most {intake.MAX_TEXT} characters")
            cur = p.get("currency")
            cur = str(cur).strip().upper() if cur is not None else None
            if cur is not None and cur not in MINOR_DIGITS:
                raise InputError("currency must be one of " + ", ".join(sorted(MINOR_DIGITS)))
            reading, skipped = intake.reading_from_text(p["invoice_text"], cur)
            return reading, "invoice_text", [], {"skipped_lines": skipped}
    except intake.BillError as e:
        raise InputError(str(e)) from None
    return _photo_bill(ctx, p)


def _photo_bytes(ctx: Context, p: dict[str, Any]) -> tuple[Optional[str], bytes]:
    """(reference of a photo kept before or None, the photo's bytes), from photo_ref or photo_base64."""
    kept = p.get("photo_ref")
    raw = p.pop("photo_base64", None)
    if kept:
        return kept, ctx.blobs.get(ctx.db, ctx.workspace_id, kept)
    if raw in (None, ""):
        raise _Stop(_needs("no_bill", "bill", TYPE_BILL, "no bill was given"))
    if not isinstance(raw, str):
        raise InputError("photo_base64 must be the photo's bytes in base64")
    if len(raw) > MAX_PHOTO_BYTES * 4 // 3 + 1024:
        raise _Stop(_needs("photo", "photo_base64", "Send one photo under 8 MB, or type the bill.", "the photo is over 8 MB"))
    try:
        return kept, base64.b64decode(raw.split(",", 1)[1] if raw.startswith("data:") else raw, validate=True)
    except (binascii.Error, ValueError):
        raise InputError("photo_base64 is not valid base64") from None


def _two_readings(ctx: Context, image: bytes, photo: dict[str, Any]) -> tuple[Any, list[dict[str, Any]]]:
    """The photo copied twice by the reader: (the two replies, the two readings). Raises _Stop when a copy is not usable."""
    two = read_twice(ctx.model, intake.READ_TASK, intake.READ_INSTRUCTIONS, images=(image,))
    ctx.cost("model", two.calls)
    try:
        if two.failed is not None:
            raise two.failed
        both = [intake.reading_from_bill(r, from_reader=True) for r in (two.first, two.second)]
    except (ModelTimeout, ModelMalformed, intake.BillError) as e:
        why = "the reader did not answer in time" if isinstance(e, ModelTimeout) else "the reader's copy of the photo was not usable"
        raise _Stop(_needs("unread_photo", "bill", "I couldn't read the photo. " + TYPE_BILL, why,
                           {"photo": {**photo, "read": False, "why": why}}, "model")) from None
    return two, both


def _photo_bill(ctx: Context, p: dict[str, Any]) -> tuple[dict[str, Any], str, list[Evidence], dict[str, Any]]:
    kept, image = _photo_bytes(ctx, p)
    mime = _mime(image)
    if not mime or len(image) > MAX_PHOTO_BYTES:
        raise _Stop(_needs("photo", "photo_base64", "That isn't a photo I can open. Send a JPEG or PNG under 8 MB, or type the bill.",
                           "not a photo"))
    if ctx.model is None:
        raise _Stop(_needs("no_reader", "bill", TYPE_BILL, "no photo reader is on; the photo was not kept",
                           {"photo": {"read": False, "why": "no reader is on; the photo was not kept"}}))
    if not kept:
        kept = ctx.blobs.put(ctx.db, ctx.workspace_id, image, "billsplit-photo", mime)
        p["photo_ref"] = kept
    photo = {"read": True, "photo_ref": kept, "bytes": len(image), "media_type": mime, "readings": 2}
    two, both = _two_readings(ctx, image, photo)
    typed = p["currency"].strip().upper() if isinstance(p.get("currency"), str) and p["currency"].strip().upper() in MINOR_DIGITS else None
    said = [r["currency"] for r in both]
    cur = (said[0] or typed) if said[0] == said[1] else typed            # a currency only one reading gave is not used
    differ = [] if said[0] == said[1] or typed else [{"what": "currency", "part": "currency", "about": "the currency", "readings": said}]
    both = [{**r, "currency": cur} for r in both]
    reading, found = intake.agree(*[engine.fold_item_discounts(r) for r in both])
    differ += found
    notes = [str(u)[:200] for r in (two.first, two.second) for u in (r.get("unclear") if isinstance(r.get("unclear"), list) else [])
             if isinstance(u, str)]
    extra = {"photo": photo, "unclear": list(dict.fromkeys(notes))[:20]}
    if reading is None:                 # not the same rows: there is nothing to fix value by value, only two bills to choose from
        differ = [{**d, "readings": [intake.typed_bill(r) for r in both]} if d["part"] == "bill" else d for d in differ]
        raise _Stop(_differs(reading, differ, extra))
    return reading, "model", [], {**extra, "readings_differ": differ}


# ---------------------------------------------------------------- two readings that differ
def _shown(v: Any, cur: str | None) -> str:
    if v in (None, ""):
        return "none printed"
    return Money(v, cur).fmt() if isinstance(v, int) and cur in MINOR_DIGITS else str(v)


def _choice_send(d: dict[str, Any], v: Any) -> Optional[dict[str, Any]]:
    """The request fields that pick reading `v` of the value `d` is about; None when it cannot be picked that way."""
    if d["part"] == "bill":
        return {"bill": v}
    if d["part"] == "currency":
        return {"currency": v} if v else None
    if d["part"] == "item":
        return {"fixes": [{"what": d["what"], "item": v}]} if v else None
    if v in (None, ""):
        return {"fixes": [{"what": d["what"], "not_printed": True}]} if d["part"] in ("subtotal", "total") else None
    return {"fixes": [{"what": d["what"], **({"amount_minor": v} if isinstance(v, int) else {"amount": v})}]}


def _choices(d: dict[str, Any]) -> list[dict[str, Any]]:
    """The two readings of one value as answers to offer: what was read, and the request fields that pick it."""
    return [{"value": v, "send": _choice_send(d, v)} for v in d["readings"]]


def _picked(d: dict[str, Any], fixes: list[dict[str, Any]]) -> bool:
    """True when a typed fix settles this difference."""
    for fx in fixes:
        if str(fx.get("what", "")).strip().lower() != d["what"]:
            continue
        if d["part"] == "item":
            if fx.get("item"):
                return True
        elif fx.get("amount") not in (None, "") or (fx.get("not_printed") and d["part"] in ("subtotal", "total")):
            return True
    return False


def _differs(reading: dict[str, Any] | None, differ: list[dict[str, Any]], extra: dict[str, Any]) -> Result:
    """The question for every value the two readings of a photo differ on, each with both readings."""
    cur = (reading or {}).get("currency")
    missing, listed = [], []
    for d in differ:
        choices = _choices(d)
        if d["part"] == "bill":
            field, ask = "bill", ("I read the photo twice and the two readings do not show the same lines. Which one matches the paper? "
                                  "Pick it, or type the bill.")
        else:
            field = "currency" if d["part"] == "currency" else "fixes"
            a, b = (_shown(v, cur) for v in d["readings"])
            ask = f"I read the photo twice and got two readings of {d['about']}: {a} and {b}. Which one is printed?"
        missing.append(Missing(field, f"the two readings of the photo differ on {d['about']}", ask, choices=choices))
        listed.append({"what": d["what"], "part": d["part"], "about": d["about"], "choices": choices})
    data = {"outcome": "needs_input", "reason": "readings_differ", "question": missing[0].ask, "summary": missing[0].ask, "read_by": "model",
            **{k: v for k, v in extra.items() if k != "readings_differ"}, "readings_differ": listed, "bill": reading}
    return Result(NAME, "needs_input", data, RULE_VERSION, missing=missing)


def _typed_corrections(reading: dict[str, Any], fixes: list[dict[str, Any]]) -> dict[str, Any]:
    """A line's name as the person typed it, and a subtotal or total the person says is not printed."""
    r = engine._copy(reading)
    for fx in fixes:
        what = str(fx.get("what", "")).strip().lower()
        if fx.get("item") and what.isdigit() and 1 <= int(what) <= len(r["lines"]):
            r["lines"][int(what) - 1]["item"] = fx["item"]
        if fx.get("not_printed") and what in ("subtotal", "total"):
            r[what] = None
    return r


# ---------------------------------------------------------------- who had what
def _as_text(v: Any) -> Any:
    """A reader's bare number is the digits it copied, never minor units."""
    return repr(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else v


def _fixes(given: Any, from_reader: bool = False) -> list[dict[str, Any]]:
    """[{"what", "amount"}]: an amount is text as printed, or whole minor units when typed as amount_minor."""
    if given is None:
        return []
    if not isinstance(given, list) or len(given) > 50:
        if from_reader:
            return []
        raise InputError("fixes must be a list of {what, amount}")
    out = []
    for fx in given:
        if not isinstance(fx, dict):
            if from_reader:
                continue
            raise InputError("fixes must be a list of {what, amount}")
        amount = _as_text(fx.get("amount")) if from_reader else fx.get("amount")
        minor = None if from_reader else fx.get("amount_minor")
        more = {}
        if not from_reader:                 # only the person's own typed fix may name a line or say an amount is not printed
            if isinstance(fx.get("item"), str) and fx["item"].strip():
                more["item"] = fx["item"].strip()[:200]
            if fx.get("not_printed") is True:
                more["not_printed"] = True
        if isinstance(minor, int) and not isinstance(minor, bool):
            amount = minor
        elif not isinstance(amount, str) or not amount.strip():
            if from_reader:
                continue
            if not more:
                raise InputError("a fix needs its amount as printed, in quotes (\"15.00\"), or whole minor units as amount_minor")
            amount = None
        out.append({"what": str(fx.get("what", ""))[:80], **({} if amount is None else {"amount": amount}), **more})
    return out


def _tip_asked(tip: Any) -> Optional[dict[str, Any]]:
    """{"percent": "20"} or {"amount": "5.00" | minor units}, from add_tip; None when no tip was asked for."""
    if tip is None or tip == "":
        return None
    if isinstance(tip, str) and tip.strip().endswith("%"):
        return {"percent": tip.strip()}
    if not isinstance(tip, dict):
        raise InputError("add_tip is {\"percent\": \"20\"} or {\"amount\": \"5.00\"}")
    if tip.get("percent") not in (None, ""):
        if isinstance(tip["percent"], (bool, float)):
            raise InputError("add_tip.percent is a number of percent as text, such as \"20\"")
        return {"percent": str(tip["percent"])}
    minor = tip.get("amount_minor")
    if isinstance(minor, int) and not isinstance(minor, bool):
        return {"amount": minor}
    if isinstance(tip.get("amount"), str) and tip["amount"].strip():
        return {"amount": tip["amount"]}
    raise InputError("add_tip.amount is text as printed (\"5.00\"), or whole minor units as amount_minor")


def _group(value: Any, known: dict[str, Any], what: str) -> tuple[list[str], Optional[str]]:
    """A list of names, or the people of a remembered group named by `value`."""
    if isinstance(value, str):
        name = _group_name(value)
        if name not in known["groups"]:
            raise _Stop(_needs("unknown_group", what, f"Who is in \"{name}\"? Give the names, or remember the group first.",
                               f"no group named {name} is remembered"))
        return list(known["groups"][name]), name
    return intake.people_list(value, what), None


def _mapping(ctx: Context, p: dict[str, Any], reading: dict[str, Any], known: dict[str, Any]) -> tuple[dict[str, Any], str, Optional[str], dict[str, str]]:
    """(mapping, mapped_by, group used, habits said in the message). Raises _Stop when nobody said who had what."""
    used = None
    tip = _tip_asked(p.get("add_tip"))
    base = {"tip": tip, "tip_confirmed": p.get("tip_confirmed") is True, "fixes": _fixes(p.get("fixes"))}
    typed = any(p.get(k) is not None for k in ("who", "rest", "people"))
    if typed:
        m = intake.mapping_from_who(p["who"], reading) if p.get("who") is not None else {"people": [], "lines": []}
        people, used = _group(p.get("people"), known, "people") if p.get("people") is not None else ([], None)
        m["people"] = list(dict.fromkeys(people + m["people"]))
        rest = p.get("rest")
        if rest is True:
            rest = m["people"]
        elif rest is not None and rest is not False:
            rest, g = _group(rest, known, "rest")
            used = used or g
        m["rest"] = rest or None
        if p.get("who") is None and not m["rest"]:
            raise _Stop(_needs("no_who", "who", TYPE_WHO, "people were named, but not who had which line"))
        return {**m, **base}, "typed", used, {}
    message = p.get("message")
    if message is None or message == "":
        raise _Stop(_needs("no_who", "who", TYPE_WHO, "nobody said who had what"))
    if not isinstance(message, str) or len(message) > 4000:
        raise InputError("message must be text of at most 4000 characters")
    if ctx.model is None:
        raise _Stop(_needs("no_reader", "who", TYPE_WHO, "no reader is on to map a message; say it as a table",
                           {"lines": [{"line": i + 1, "item": engine.line_name(reading, i)} for i in range(len(reading["lines"]))]}))
    groups = "; ".join(f"{name} = {', '.join(people)}" for name, people in sorted(known["groups"].items()))
    ctx.cost("model")
    try:
        reply = ctx.model.read(intake.MAP_TASK, intake.MAP_INSTRUCTIONS.format(known=intake.KNOWN.format(groups=groups) if groups else ""),
                               text=f"Bill lines:\n{intake.lines_text(reading['lines'])}\n\nMessage: {message}")
        if not isinstance(reply, dict):
            raise ModelMalformed("not an object")
    except (ModelTimeout, ModelMalformed) as e:
        why = "the reader did not answer in time" if isinstance(e, ModelTimeout) else "the reader's reply was not usable"
        raise _Stop(_needs("unmapped_message", "who", "I couldn't work out who had what from the message. " + TYPE_WHO, why)) from None
    m = {k: reply.get(k) for k in ("people", "lines", "rest")}
    said_tip = reply.get("tip") if isinstance(reply.get("tip"), dict) else {}
    m["tip"] = tip if tip is not None else {k: _as_text(said_tip.get(k)) for k in ("percent", "amount") if said_tip.get(k) not in (None, "")}
    m["tip_confirmed"] = base["tip_confirmed"] or reply.get("tip_confirmed") is True
    m["fixes"] = base["fixes"] + _fixes(reply.get("fixes"), from_reader=True)
    return m, "model", None, intake.habits_said(message, reply)


# ---------------------------------------------------------------- the result
def _who_table(out: dict[str, Any], cur: str) -> list[dict[str, Any]]:
    r = out["reading"]
    return [{"line": i + 1, "item": engine.line_name(r, i), "amount": engine.money(out["line_amounts"][i], cur), "parts": w}
            for i, w in enumerate(out["who"])]


def _finish(ctx: Context, out: dict[str, Any], read_by: str, evidence: list[Evidence], extra: dict[str, Any], mapped_by: str | None = None,
            known: dict[str, Any] | None = None, used: str | None = None, keep: tuple[dict[str, list[str]], Optional[str]] | None = None) -> Result:
    data = {"outcome": STATUS[out["status"]], "read_by": read_by, "mapped_by": mapped_by, "summary": out["message"], **extra}
    missing = []
    cur = out.get("currency")
    if out["status"] == "split":
        shares = [{"person": s["person"], "share": engine.money(s["amount"], cur), "share_minor": s["amount"],
                   "lines": [i + 1 for i in s["items"]], "had": s["had"]} for s in out["shares"]]
        data.update(currency=cur, adds_up=True, bill_total=engine.money(out["bill_total"], cur), tip_added=engine.money(out["tip"], cur),
                    tip_note=out["tip_note"], total=engine.money(out["total"], cur), shares=shares, who=_who_table(out, cur),
                    nothing_assigned=out["nothing_assigned"], note=out["note"], bill=out["reading"],
                    used={"group": used, "usual_tip": (known or {}).get("usual_tip") if "usual tip" in out["tip_note"] else None})
        evidence = list(evidence) + [Evidence(source="billsplit arithmetic", kind="computation", quote=out["message"],
                                              version=RULE_VERSION, note="exact shares as fractions, rounded by largest remainder")]
    elif out["status"] == "flag":
        s = out["sums"]
        data.update(currency=cur, adds_up=False, reason=out["reason"], gap=engine.money(out["gap"], cur), suspect=out["suspect"],
                    either=out["either"],
                    sums={"items": engine.money(s["items"], cur), "subtotal": s["subtotal"] is not None and engine.money(s["subtotal"], cur) or None,
                          "charges": [{"label": lab, "amount": engine.money(v, cur)} for lab, v in s["charges"]],
                          "total": s["total"] is not None and engine.money(s["total"], cur) or None,
                          "adds_to": engine.money(s["adds_to"], cur)})
        missing.append(Missing("fixes", "the bill as read does not add up", out["message"]))
    else:
        data.update(reason=out["reason"], question=out["message"], lines=out.get("lines"))
        missing.append(Missing(out.get("field") or "bill", out["reason"], out["message"]))
    res = Result(NAME, STATUS[out["status"]], data, RULE_VERSION, evidence=list(evidence), missing=missing, solved=out["status"] == "split")
    if keep and (keep[0] or keep[1] is not None):
        box = {}
        ctx.after(lambda conn, r: box.update(_keep(ctx, conn, keep[0], keep[1])))
        data["remembered"] = box
    return res


def _deal_flag(reading: dict[str, Any], deal_total: dict[str, Any], total: int | None, msg: str) -> dict[str, Any]:
    """The flag for a bill whose total is not the invoice total the deal carries."""
    cur = reading["currency"]
    return {"status": "flag", "reason": "deal_total", "gap": deal_total["minor"] - (total or 0), "suspect":
            {"kind": "total", "read_as": engine.money(total, cur) if total is not None else None}, "either": [],
            "sums": {"items": 0, "subtotal": None, "charges": [], "total": total, "adds_to": deal_total["minor"]},
            "currency": cur, "message": msg}


def _invoice_text_off(reading: dict[str, Any], fixes: list[dict[str, Any]], first: dict[str, Any],
                      deal_total: dict[str, Any] | None) -> Optional[dict[str, Any]]:
    """The flag when a deal's invoice text states another total than the deal carries; None when they agree."""
    if not deal_total or first["status"] == "flag" or first.get("reason") in ("unreadable", "currency"):
        return None
    parsed = engine.parse_reading(engine.apply_fixes(reading, fixes))["total"]
    if parsed == deal_total["minor"]:
        return None
    cur = reading["currency"]
    msg = (f"The invoice text says the total is {Money(parsed, cur).fmt() if parsed is not None else 'not printed'}, but the deal "
           f"carries {deal_total['display']}. Which is right? I won't split a bill that doesn't add up.")
    return _deal_flag(reading, deal_total, parsed, msg)


def _split_off_invoice(reading: dict[str, Any], out: dict[str, Any], deal_total: dict[str, Any] | None) -> Optional[dict[str, Any]]:
    """The flag when a split of a deal's invoice does not come to the invoice total; None when it does."""
    if not (deal_total and out["status"] == "split" and out["total"] != deal_total["minor"]):
        return None
    # what is split is the invoice total the deal carries, also after a tip or a correction said with the split
    cur = reading["currency"]
    why = f"a tip of {Money(out['tip'], cur).fmt()} was added" if out["tip"] else "a correction changed the bill's total"
    msg = (f"This split comes to {Money(out['total'], cur).fmt()} because {why}, but the deal's invoice is {deal_total['display']}. "
           "The shares of a deal's invoice add up to the invoice total: send the split again without it.")
    return _deal_flag(reading, deal_total, out["total"], msg)


def _habits_to_keep(said: dict[str, str], groups: dict[str, list[str]], tip_kept: str | None) -> Optional[str]:
    """Add the usual group the message stated to `groups`; returns the usual tip to keep, stated or asked for."""
    if said.get("split_with"):
        try:
            groups.setdefault(DEFAULT_GROUP, intake.people_list([x for x in said["split_with"].replace(" and ", ",").split(",")]))
        except intake.BillError:
            pass
    if said.get("usual_tip") and tip_kept is None:
        pct = engine._pct(said["usual_tip"])
        tip_kept = f"{pct:g}" if pct is not None and 0 <= pct <= engine.MAX_TIP_PCT else None
    return tip_kept


def _split(ctx: Context, p: dict[str, Any], known: dict[str, Any]) -> Result:
    groups, tip_kept = _to_remember(p) if p.get("remember") is not None else ({}, None)
    reading, read_by, evidence, extra = _bill(ctx, p)
    reading = engine.fold_item_discounts(reading)
    fixes = _fixes(p.get("fixes"))
    reading = _typed_corrections(reading, fixes)
    differ = extra.pop("readings_differ", None) or []
    if differ:                           # a photo read twice: a value the readings differ on waits for the person's pick
        still = [d for d in differ if not _picked(d, fixes)]
        if still:
            return _differs(reading, still, extra)
        extra["settled_by_you"] = [d["about"] for d in differ]
    first = engine.settle(reading, {"fixes": fixes})
    deal_total = (extra.get("invoice") or {}).get("total_on_deal")
    off = _invoice_text_off(reading, fixes, first, deal_total)
    if off is not None:
        return _finish(ctx, off, read_by, evidence, extra)
    can_map = isinstance(p.get("message"), str) and p["message"].strip() and ctx.model is not None \
        and not any(p.get(k) is not None for k in ("who", "rest", "people"))
    stuck = first["status"] == "flag" or first.get("reason") in ("currency", "unreadable", "zero_total", "no_items")
    if stuck and not (can_map and first.get("reason") != "currency"):      # only a message may hold the correction
        return _finish(ctx, first, read_by, evidence, extra)
    try:
        mapping, mapped_by, used, said = _mapping(ctx, p, reading, known)
    except intake.BillError as e:
        raise InputError(str(e)) from None
    except _Stop:
        if stuck:                    # the bill's own problem comes before the question of who had what
            return _finish(ctx, first, read_by, evidence, extra)
        raise
    tip_kept = _habits_to_keep(said, groups, tip_kept)
    usual_tip = tip_kept if tip_kept is not None else known["usual_tip"]
    # a deal's invoice is paid as invoiced: the usual tip of a restaurant bill is never put on top of it
    out = engine.settle(reading, mapping, None if deal_total else usual_tip)
    off = _split_off_invoice(reading, out, deal_total)
    if off is not None:
        return _finish(ctx, off, read_by, evidence, extra)
    known = {**known, "usual_tip": usual_tip}
    return _finish(ctx, out, read_by, evidence, extra, mapped_by, known, used, (groups, tip_kept))


def split(ctx: Context, p: dict[str, Any]) -> Result:
    known = _habits(ctx)
    try:
        return _split(ctx, p, known)
    except _Stop as stop:
        return stop.result


def delete(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    """Delete one split with the photo it was read from; a restored backup does not bring it back."""
    return delete_photo_result(ctx, NAME, p)


PRODUCT = Product(
    name=NAME, title="Bill Split", rule_version=RULE_VERSION,
    endpoints=[
        Endpoint("POST", "/billsplit/split", split, "split_bill",
                 public_doc="Everyone's share of one invoice or receipt, in minor units that add up to the total"),
        Endpoint("POST", "/billsplit/remember", remember, "remember_split_habits", returns_result=False,
                 public_doc="Remember a usual group (group, people) and the usual tip (usual_tip) for this workspace"),
        Endpoint("GET", "/billsplit/habits", habits, "view_split_habits", returns_result=False,
                 public_doc="The groups and the usual tip this workspace remembers"),
        Endpoint("POST", "/billsplit/forget", forget, "forget_split_habits", returns_result=False,
                 public_doc="Forget a remembered group (group) or the usual tip (usual_tip: true)"),
        Endpoint("POST", "/billsplit/delete", delete, "delete_split", required=("result_id",), returns_result=False,
                 public_doc="Delete one split: the result, the photo it was read from, its fixes and what was sent out for it"),
    ],
)
