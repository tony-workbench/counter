"""Slots service: the shop's scheduling tool.

The shop names its resources and their weekly opening hours, asks which slots are free for a job, holds one, confirms
or cancels it, and keeps a waitlist per slot. When a booking is cancelled the slot is offered to the first person
waiting, then the next, one at a time. Time only moves when a call is made: every write call first applies what the
clock changed, and POST /slots/tick does only that.

  POST /slots/resources        add or change a resource
  POST /slots/offer            free slots for a job, and the reason for every slot that is not offered
  POST /slots/hold | /confirm | /cancel      (hold with check_only: true answers whether the hold would go through, and holds nothing)
  POST /slots/waitlist/join | /waitlist/answer | /waitlist/remove
  POST /slots/hold_for_check | /resume     keep a slot until an operator records a receipt reference
  POST /slots/tick             apply expiries
  GET  /slots/list             this workspace's bookings and waitlists
  POST /slots/jobs/delete      a job with everything kept about it
  POST /slots/customer/book    the one call another workspace may make: a slot reference and a hold key

Everything else stays in the caller's workspace. Nothing is read from or written to an outside calendar, and a
notification is a row in the outbox, never a message.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, timedelta
from typing import Any, Callable, Iterable, Optional
from zoneinfo import ZoneInfo

from ..core.envelope import Evidence, Missing, Result
from ..core.ids import now
from ..core.kit import Conflict, Context, Endpoint, InputError, Product, boolean, items, obj, text, whole
from . import book, engine

RULE_VERSION = "slots-rules-2026.12.1"
MAX_SLOTS = 200
DEFAULT_SLOTS = 50
MAX_TEXT = 240
FREE_CHECKS = ["exists_in_local_time", "starts_in_the_future", "inside_opening_hours_of_every_resource", "no_overlap_with_buffer"]
CUSTOMER_STEPS = ("hold", "confirm", "cancel", "view")


# ------------------------------------------------------------------------------------------------ helpers
def _text(p: dict[str, Any], key: str, required: bool = True, limit: int = 200) -> str:
    v = p.get(key)
    if v in (None, ""):
        if required:
            raise InputError(f"missing input: {key}")
        return ""
    if not isinstance(v, str) or not v.strip() or len(v) > limit:
        raise InputError(f"{key} must be text of at most {limit} characters")
    return v.strip()


def _whole(p: dict[str, Any], key: str, low: int, high: int, default: int | None = None) -> Optional[int]:
    if p.get(key) is None:
        return default
    try:
        return engine.whole(p[key], key, low, high)
    except engine.SlotInputError as exc:
        raise InputError(str(exc)) from None


def _shop_key(p: dict[str, Any]) -> str:
    key = _text(p, "hold_key")
    if key.startswith(book.RESERVED_KEYS):
        raise InputError("a hold key cannot start with " + " or ".join(book.RESERVED_KEYS))
    return key


def _result(status: str, action: str, data: dict[str, Any], missing: Iterable[Missing] = (), evidence: Iterable[Evidence] = ()) -> Result:
    return Result("slots", status, {"action": action, **data}, RULE_VERSION, evidence=list(evidence), missing=list(missing))


def _answer(action: str, reason: dict[str, Any], **data: Any) -> Result:
    return _result("ok" if reason["ok"] else "refused", action, {**data, "why": reason})


def _ask(action: str, missing: list[Missing], **data: Any) -> Result:
    return _result("needs_input", action, {**data, "why": book.why("needs_input", False, fields=[m.field for m in missing])}, missing)


def _advanced(swept: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    """What the clock changed before this step, left out when nothing did."""
    return {"clock_changes": swept} if any(swept.values()) else {}


# ------------------------------------------------------------------------------------------------ resources
def set_resource(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    """Add a resource, or change the one with this name. Bookings already made keep their times."""
    try:
        spec = {"name": _text(p, "name", limit=120), "zone": engine.zone(p.get("zone")).key,
                "slot_minutes": engine.whole(p.get("slot_minutes"), "slot_minutes", 5, engine.MAX_MINUTES),
                "buffer_minutes": engine.whole(p.get("buffer_minutes"), "buffer_minutes", 0, engine.MAX_MINUTES),
                "hold_minutes": _whole(p, "hold_minutes", 1, engine.MAX_MINUTES, book.HOLD_MINUTES),
                "offer_minutes": _whole(p, "offer_minutes", 1, engine.MAX_MINUTES, book.OFFER_MINUTES),
                "hours": engine.clean_hours(p.get("hours"))}
    except engine.SlotInputError as exc:
        raise InputError(str(exc)) from None
    with ctx.db.tx() as c:
        view, created = book.save_resource(c, ctx.workspace_id, engine.iso(now()), spec)
    return {"saved": True, "created": created, "resource": view,
            "time_limits": {"hold_minutes": "given" if p.get("hold_minutes") is not None else "rule default",
                            "offer_minutes": "given" if p.get("offer_minutes") is not None else "rule default"}}


# ------------------------------------------------------------------------------------------------ offer
def _day(p: dict[str, Any], key: str) -> Optional[date]:
    v = p.get(key)
    if v in (None, ""):
        return None
    try:
        if not isinstance(v, str) or len(v) != 10:
            raise ValueError
        return date.fromisoformat(v)
    except ValueError:
        raise InputError(f"{key} must be YYYY-MM-DD") from None


def _at(p: dict[str, Any]) -> Optional[datetime]:
    """An exact start asked for: local wall time, or a time with its UTC offset."""
    v = p.get("at")
    if v in (None, ""):
        return None
    try:
        if not isinstance(v, str) or len(v) < 16:
            raise ValueError
        return datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        raise InputError("at must be a local time YYYY-MM-DDTHH:MM, with a UTC offset when the hour repeats") from None


def _slot_view(c: sqlite3.Connection, ws: str, job: str, res: list[dict[str, Any]], tz: ZoneInfo, cand: dict[str, Any], duration: int, now_s: str) -> dict[str, Any]:
    start = cand["utc"]
    end = start + timedelta(minutes=duration)
    return {"slot_ref": book.ref_for(c, ws, job, res, engine.iso(start), engine.iso(end), res[0]["zone"], now_s),
            "local_start": engine.local_text(start, tz), "local_end": engine.local_text(end, tz), "zone": res[0]["zone"],
            "utc_start": engine.iso(start), "utc_end": engine.iso(end),
            "local_time_happens_twice": cand["occurrence"] is not None, "occurrence": cand["occurrence"],
            "resources": [{"resource_id": r["resource_id"], "name": r["name"], "zone": r["zone"],
                           "local_start": engine.local_text(start, engine.zone(r["zone"])),
                           "busy_until_utc": engine.iso(engine.busy_until(end, r["buffer_minutes"]))} for r in res]}


def _offer_ask(p: dict[str, Any]) -> dict[str, Any]:
    """What an offer call asks for, read in a fixed order, with whatever is still missing."""
    names, missing = p.get("resources"), []
    if names in (None, "", []):
        missing.append(Missing("resources", "the job does not say which resources it needs", ask="Which resources does this job need?"))
    elif not isinstance(names, list) or not all(isinstance(n, str) and n.strip() for n in names) or len(names) > 20:
        raise InputError("resources must be a list of up to 20 resource names or ids")
    duration = _whole(p, "duration_minutes", 1, engine.MAX_MINUTES)
    if duration is None:
        missing.append(Missing("duration_minutes", "the job's length is not given", ask="How many minutes does this job take?"))
    at, first, last = _at(p), _day(p, "date_from"), _day(p, "date_to")
    if at is None and (first is None or last is None):
        missing.append(Missing("date_from" if first is None else "date_to", "the days to look at are not given",
                               ask="Between which dates (YYYY-MM-DD) should the slot be?"))
    limit = _whole(p, "limit", 1, MAX_SLOTS, DEFAULT_SLOTS)
    return {"names": names, "missing": missing, "duration": duration, "at": at, "first": first, "last": last, "limit": limit}


def _offer_resources(c: sqlite3.Connection, ws: str, names: Any, missing: list[Missing]) -> list[dict[str, Any]]:
    """The resources the job names; a name this workspace does not have is added to `missing`."""
    res, unknown = book.find_resources(c, ws, names) if isinstance(names, list) else ([], [])
    if unknown:
        have = [r["name"] for r in book.resources(c, ws)]
        missing.append(Missing("resources", "no resource of this workspace is called " + ", ".join(u[:60] for u in unknown),
                               ask="Add it with POST /slots/resources" + (", or pick from: " + ", ".join(have[:20]) if have else "")))
    return res


def _offer_span(ask: dict[str, Any], tz: ZoneInfo) -> list[date]:
    """The local days to look at: the day of an exact start when one is asked for, else the range given."""
    at, first, last = ask["at"], ask["first"], ask["last"]
    if at is not None:
        first = last = (at.astimezone(tz) if at.tzinfo else at).date()
    try:
        return engine.days(first, last)
    except engine.SlotInputError as exc:
        raise InputError(str(exc)) from None


def _skip(skipped: list[dict[str, Any]], cand: dict[str, Any], code: str, detail: dict[str, Any] | None = None, **more: Any) -> None:
    """Note one slot that is not offered, with its reason, up to MAX_SLOTS of them."""
    if len(skipped) < MAX_SLOTS:
        skipped.append({"local_start": engine.wall_text(cand["wall"]), "utc_start": engine.iso(cand["utc"]) if cand["utc"] else None,
                        "occurrence": cand["occurrence"], "can_join_waitlist": False, **more, "why": book.why(code, False, **(detail or {}))})


def _place(c: sqlite3.Connection, q: dict[str, Any], found: dict[str, Any], cand: dict[str, Any]) -> bool:
    """Put one grid start among the offered slots or the skipped ones. True when the limit of offered slots is reached."""
    at, res, tz, duration, skipped = q["at"], q["res"], q["tz"], q["duration"], found["not_offered"]
    if at is not None and (cand["utc"] != at if at.tzinfo else cand["wall"] != at.replace(second=0, microsecond=0)):
        return False
    if at is not None and not at.tzinfo and cand["occurrence"]:
        found["twice"].append(engine.local_text(cand["utc"], tz))
    if cand["code"]:
        _skip(skipped, cand, cand["code"])
        return False
    start = cand["utc"]
    end = start + timedelta(minutes=duration)
    if start <= q["moment"]:
        _skip(skipped, cand, "in_the_past")
        return False
    closed = [r["name"] for r in res[1:] if not engine.within_hours(r["hours"], engine.zone(r["zone"]), start, end)]
    if closed:
        _skip(skipped, cand, "resource_closed", {"resources": closed})
        return False
    blockers = book.busy(c, q["ws"], res, engine.iso(start), end)
    if blockers:
        view = _slot_view(c, q["ws"], q["job"], res, tz, cand, duration, q["now_s"])
        _skip(skipped, cand, blockers[0]["state"], {"blocked_by": blockers}, slot_ref=view["slot_ref"])
        if skipped and skipped[-1].get("slot_ref") == view["slot_ref"]:
            skipped[-1]["can_join_waitlist"] = True
        return False
    if len(found["slots"]) >= q["limit"]:
        return True
    found["slots"].append({**_slot_view(c, q["ws"], q["job"], res, tz, cand, duration, q["now_s"]), "why": book.why("free", True, checks=FREE_CHECKS)})
    return False


def _scan(c: sqlite3.Connection, q: dict[str, Any], span: list[date]) -> dict[str, Any]:
    """Every grid start of the days in `span`, sorted into offered and not offered; stops at the limit."""
    found = {"slots": [], "not_offered": [], "truncated": False, "twice": []}
    res = q["res"]
    for day in span:
        for cand in engine.candidates(res[0]["hours"], q["tz"], res[0]["slot_minutes"], day, q["duration"]):
            if _place(c, q, found, cand):
                found["truncated"] = True
                return found
    return found


def _offer_result(p: dict[str, Any], query: dict[str, Any], res: list[dict[str, Any]], found: dict[str, Any],
                  swept: dict[str, list[dict[str, Any]]], at: datetime | None) -> Result:
    slots, skipped, twice = found["slots"], found["not_offered"], found["twice"]
    shown = [{"resource_id": r["resource_id"], "name": r["name"], "zone": r["zone"], "slot_minutes": r["slot_minutes"],
              "buffer_minutes": r["buffer_minutes"]} for r in res]
    data = {**query, "resources": shown, "slots": slots, "not_offered": skipped, "truncated": found["truncated"],
            "counts": {"offered": len(slots), "not_offered": len(skipped)}, **_advanced(swept)}
    if len(twice) == 2:
        return _ask("offer", [Missing("at", "this local time happens twice on that day, when the clocks go back",
                                      ask="Send the time with its UTC offset: " + " or ".join(twice))],
                    **{**data, "slots": [], "counts": {"offered": 0, "not_offered": len(skipped)}, "choices": twice})
    if at is not None and not slots and not skipped:
        skipped.append({"local_start": p["at"], "utc_start": None, "occurrence": None, "can_join_waitlist": False,
                        "why": book.why("not_a_slot_start_in_opening_hours", False)})
        data["counts"]["not_offered"] = 1
    evidence = [Evidence(source="resource:" + r["resource_id"], kind="user_input", version=r["updated_at"],
                         note="zone, slot length, buffer and opening hours entered for this resource") for r in res]
    reason = book.why("slots_found" if slots else "no_free_slot", True, offered=len(slots), not_offered=len(skipped))
    return _result("ok", "offer", {**data, "why": reason}, evidence=evidence)


def offer(ctx: Context, p: dict[str, Any]) -> Result:
    """Free slots for a job that needs every listed resource at once for `duration_minutes`."""
    job, ws = _text(p, "job_ref"), ctx.workspace_id
    ask = _offer_ask(p)
    missing, duration, at = ask["missing"], ask["duration"], ask["at"]
    moment = now()
    now_s = engine.iso(moment)
    query = {"job_ref": job, "duration_minutes": duration, "date_from": p.get("date_from"), "date_to": p.get("date_to"), "at": p.get("at")}
    with ctx.db.tx() as c:
        swept = book.sweep(c, ws, moment)
        res = _offer_resources(c, ws, ask["names"], missing)
        if missing:
            return _ask("offer", missing, **query, slots=[], not_offered=[])
        tz = engine.zone(res[0]["zone"])
        span = _offer_span(ask, tz)
        found = _scan(c, {"ws": ws, "job": job, "res": res, "tz": tz, "at": at, "duration": duration, "limit": ask["limit"],
                          "moment": moment, "now_s": now_s}, span)
    return _offer_result(p, query, res, found, swept, at)


# ------------------------------------------------------------------------------------------------ hold, confirm, cancel
def _own_ref(c: sqlite3.Connection, ws: str, slot_ref: str) -> Optional[dict[str, Any]]:
    return book.get_ref(c, slot_ref, ws)


def hold(ctx: Context, p: dict[str, Any]) -> Result:
    key, slot_ref, ws = _shop_key(p), _text(p, "slot_ref"), ctx.workspace_id
    minutes = _whole(p, "hold_minutes", 1, engine.MAX_MINUTES)
    if p.get("check_only") not in (None, True, False):
        raise InputError("check_only must be true or false")
    moment = now()
    try:
        with ctx.db.tx() as c:
            swept = book.sweep(c, ws, moment)
            ref = _own_ref(c, ws, slot_ref)
            if ref is None:
                return _answer("hold", book.why("unknown_slot_ref", False), changed=False, booking=None, **_advanced(swept))
            if p.get("check_only") is True:     # would this hold go through: nothing is held
                b, reason = book.can_hold(c, ws, moment, ref, key)
                return _answer("hold_check", reason, changed=False, job_ref=ref["job_ref"], booking=book.booking_view(c, b),
                               slot=book.slot_times(ref), **_advanced(swept))
            b, reason, changed = book.hold(c, ws, moment, ref, key, minutes)
            return _answer("hold", reason, changed=changed, job_ref=ref["job_ref"], booking=book.booking_view(c, b), **_advanced(swept))
    except book.KeyReused as exc:
        raise Conflict(str(exc)) from None


def _guard_offer_hold(key: str) -> None:
    if key.startswith("waitlist:"):
        raise InputError("this slot is on offer to a waiting person: use /slots/waitlist/answer or /slots/waitlist/remove")


def _key(p: dict[str, Any]) -> str:
    key = _text(p, "hold_key")
    _guard_offer_hold(key)
    return key


def confirm(ctx: Context, p: dict[str, Any]) -> Result:
    key, ws, moment = _key(p), ctx.workspace_id, now()
    with ctx.db.tx() as c:
        swept = book.sweep(c, ws, moment)
        b, reason, changed = book.confirm(c, ws, moment, key)
        return _answer("confirm", reason, changed=changed, job_ref=b["job_ref"] if b else None, booking=book.booking_view(c, b), **_advanced(swept))


def cancel(ctx: Context, p: dict[str, Any]) -> Result:
    key, ws, moment = _key(p), ctx.workspace_id, now()
    with ctx.db.tx() as c:
        swept = book.sweep(c, ws, moment)
        b, reason, changed, offers = book.cancel(c, ws, moment, key)
        return _answer("cancel", reason, changed=changed, job_ref=b["job_ref"] if b else None, booking=book.booking_view(c, b),
                       waitlist_offers=offers, **_advanced(swept))


# ------------------------------------------------------------------------------------------------ manual check
def hold_for_check(ctx: Context, p: dict[str, Any]) -> Result:
    """Not sure a booking went through elsewhere: keep the slot, with no time limit, until /slots/resume."""
    key, ws, moment = _text(p, "hold_key"), ctx.workspace_id, now()
    slot_ref, note = _text(p, "slot_ref", required=False), _text(p, "note", required=False, limit=MAX_TEXT)
    if key.startswith("customer:") and slot_ref:
        raise InputError("a hold key cannot start with customer:")
    try:
        with ctx.db.tx() as c:
            swept = book.sweep(c, ws, moment)
            ref = _own_ref(c, ws, slot_ref) if slot_ref else None
            if slot_ref and ref is None:
                return _answer("hold_for_check", book.why("unknown_slot_ref", False), changed=False, booking=None, **_advanced(swept))
            b, reason, changed = book.hold_for_check(c, ws, moment, key, ref, note)
            return _answer("hold_for_check", reason, changed=changed, job_ref=b["job_ref"] if b else None,
                           booking=book.booking_view(c, b), **_advanced(swept))
    except book.KeyReused as exc:
        raise Conflict(str(exc)) from None


def resume(ctx: Context, p: dict[str, Any]) -> Result:
    """Close a manual check. Nothing changes until the operator gives the outcome and a receipt reference."""
    key, ws, moment = _text(p, "hold_key"), ctx.workspace_id, now()
    outcome, receipt, missing = p.get("outcome"), _text(p, "receipt_ref", required=False, limit=MAX_TEXT), []
    if outcome in (None, ""):
        missing.append(Missing("outcome", "the result of the check is not given", ask="Did the booking go through? Answer confirm or release"))
    elif outcome not in ("confirm", "release"):
        raise InputError("outcome must be confirm or release")
    if not receipt:
        missing.append(Missing("receipt_ref", "no receipt reference is recorded for this check",
                               ask="What is the reference of the receipt, or of the record that shows there is no booking?"))
    with ctx.db.tx() as c:
        swept = book.sweep(c, ws, moment)
        if missing:
            b = book.booking(c, ws, key)
            return _ask("resume", missing, changed=False, job_ref=b["job_ref"] if b else None, booking=book.booking_view(c, b))
        b, reason, changed, offers = book.resume(c, ws, moment, key, outcome, receipt)
        return _answer("resume", reason, changed=changed, job_ref=b["job_ref"] if b else None, booking=book.booking_view(c, b),
                       waitlist_offers=offers, **_advanced(swept))


# ------------------------------------------------------------------------------------------------ waitlist
def waitlist_join(ctx: Context, p: dict[str, Any]) -> Result:
    slot_ref, person, ws, moment = _text(p, "slot_ref"), _text(p, "person", limit=120), ctx.workspace_id, now()
    with ctx.db.tx() as c:
        swept = book.sweep(c, ws, moment)
        ref = _own_ref(c, ws, slot_ref)
        if ref is None:
            return _answer("waitlist_join", book.why("unknown_slot_ref", False), changed=False, entry=None, **_advanced(swept))
        e, reason, changed = book.join(c, ws, moment, ref, person)
        return _answer("waitlist_join", reason, changed=changed, job_ref=ref["job_ref"], entry=book.entry_view(c, e), **_advanced(swept))


def waitlist_answer(ctx: Context, p: dict[str, Any]) -> Result:
    entry_id, token, ws, moment = _text(p, "entry_id"), _text(p, "offer_token"), ctx.workspace_id, now()
    if p.get("answer") not in ("accept", "decline"):
        raise InputError("answer must be accept or decline")
    with ctx.db.tx() as c:
        swept = book.sweep(c, ws, moment)
        e, reason, changed, offers = book.answer(c, ws, moment, entry_id, p["answer"], token)
        view = book.entry_view(c, e)
        b = book.booking_view(c, {"booking_id": view["booking_id"]}) if view and view["state"] == "accepted" else None
        return _answer("waitlist_answer", reason, changed=changed, job_ref=e["job_ref"] if e else None, entry=view, booking=b,
                       waitlist_offers=offers, **_advanced(swept))


def waitlist_remove(ctx: Context, p: dict[str, Any]) -> Result:
    entry_id, ws, moment = _text(p, "entry_id"), ctx.workspace_id, now()
    with ctx.db.tx() as c:
        swept = book.sweep(c, ws, moment)
        e, reason, changed, offers = book.remove(c, ws, moment, entry_id)
        return _answer("waitlist_remove", reason, changed=changed, job_ref=e["job_ref"] if e else None, entry=book.entry_view(c, e),
                       waitlist_offers=offers, **_advanced(swept))


# ------------------------------------------------------------------------------------------------ clock, list, delete
def tick(ctx: Context, p: dict[str, Any]) -> Result:
    moment = now()
    with ctx.db.tx() as c:
        swept = book.sweep(c, ctx.workspace_id, moment)
    changed = sum(len(v) for v in swept.values())
    return _answer("tick", book.why("clock_applied" if changed else "nothing_was_due", True, at=engine.iso(moment)), changed=bool(changed), **swept)


def list_all(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    job = _text(p, "job_ref", required=False)
    with ctx.db.tx() as c:
        out = book.listing(c, ctx.workspace_id, now(), job or None)
    return {**out, "counts": {"bookings": len(out["bookings"]), "waitlists": len(out["waitlists"]), "resources": len(out["resources"])}}


def delete_job(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    """Delete a job: its holds, bookings, waitlist entries, slot references, results and notifications."""
    job, ws, moment = _text(p, "job_ref"), ctx.workspace_id, now()
    with ctx.db.tx() as c:
        gone = book.delete_job(c, ws, moment, job)
    needles = [*gone["slot_refs"], *gone["booking_ids"], *gone["entry_ids"]]
    results = []
    for r in ctx.db.query("SELECT result_id, body_json FROM results WHERE workspace_id=? AND product='slots'", (ws,)):
        data = json.loads(r["body_json"]).get("data") or {}
        if data.get("job_ref") == job or any(n in r["body_json"] for n in needles):
            results.append(r["result_id"])
    ctx.kit.lifecycle.purge_items(ws, result_ids=results, refs=needles, drop_reminders=True, product_rows={"slots": {"job_refs": [job]}})
    return {"deleted": True, "job_ref": job, "bookings_deleted": len(gone["booking_ids"]), "waitlist_entries_deleted": len(gone["entry_ids"]),
            "slot_refs_deleted": len(gone["slot_refs"]), "results_deleted": len(results), "waitlist_offers": gone["waitlist_offers"]}


# ------------------------------------------------------------------------------------------------ the customer's call
def _customer_reply(step: str, code: str, ok: bool, b: dict[str, Any] | None = None, ref: dict[str, Any] | None = None) -> Result:
    slot = {k: v for k, v in book.slot_times(ref).items()} if ref else None
    return _result("ok" if ok else "refused", "customer_" + step,
                   {"state": b["state"] if b else None, "held_until": b["held_until"] if b else None, "slot": slot, "why": {"code": code, "ok": ok}})


def _customer_step(c: sqlite3.Connection, shop: str, moment: datetime, ref: dict[str, Any], stored: str, step: str,
                   mine: dict[str, Any] | None) -> Optional[tuple[Optional[dict[str, Any]], dict[str, Any]]]:
    """Take the customer's step on the shop's book: (booking, why), or None when the hold key is not theirs to act on."""
    if step == "hold":
        b, reason, _ = book.hold(c, shop, moment, ref, stored, via="customer")
        return b, reason
    if mine is None:
        return None
    if step == "confirm":
        b, reason, _ = book.confirm(c, shop, moment, stored)
        return b, reason
    if step == "cancel":
        b, reason, _, _ = book.cancel(c, shop, moment, stored)
        return b, reason
    return mine, book.why("state", True)


def _customer_book(c: sqlite3.Connection, slot_ref: str, stored: str, step: str, moment: datetime) -> Result:
    ref = book.get_ref(c, slot_ref)
    if ref is None:
        return _customer_reply(step, "unknown_slot_ref", False)
    shop = ref["workspace_id"]
    book.sweep(c, shop, moment)
    mine = book.booking(c, shop, stored)
    if mine is not None and (mine["slot_ref"] != slot_ref or mine["via"] != "customer"):
        return _customer_reply(step, "unknown_hold_key", False, ref=ref)
    done = _customer_step(c, shop, moment, ref, stored, step, mine)
    if done is None:
        return _customer_reply(step, "unknown_hold_key", False, ref=ref)
    b, reason = done
    b = book.booking(c, shop, stored) if b else None
    return _customer_reply(step, reason["code"], reason["ok"], b, ref)


def customer_book(ctx: Context, p: dict[str, Any]) -> Result:
    """The one call that reaches another workspace's slots. The caller sends a slot reference the shop gave it and a
    hold key of its own choosing, and learns the state and the times of that one booking, nothing else."""
    slot_ref, key, step = _text(p, "slot_ref"), _text(p, "hold_key"), p.get("step") or "hold"
    if step not in CUSTOMER_STEPS:
        raise InputError("step must be one of " + ", ".join(CUSTOMER_STEPS))
    if len(key) < 8:
        raise InputError("hold_key must be at least 8 characters")
    stored, moment = "customer:" + key, now()
    try:
        with ctx.db.tx() as c:
            return _customer_book(c, slot_ref, stored, step, moment)
    except book.KeyReused:
        return _customer_reply(step, "unknown_hold_key", False)


# ------------------------------------------------------------------------------------------------ product
# Type and upper bound of every input, checked at the gateway before the handler (core/kit.check_fields).
_REF, _KEY, _MINUTES, _NOTE = text(200), text(200), whole(1, engine.MAX_MINUTES), text(MAX_TEXT)
FIELDS = {
    ("POST", "/slots/resources"): {"name": text(120), "zone": text(64), "slot_minutes": whole(5, engine.MAX_MINUTES),
                                   "buffer_minutes": whole(0, engine.MAX_MINUTES), "hold_minutes": _MINUTES, "offer_minutes": _MINUTES,
                                   "hours": obj()},
    ("POST", "/slots/offer"): {"job_ref": _REF, "resources": (items(20), text(0)), "duration_minutes": _MINUTES, "date_from": text(40),
                               "date_to": text(40), "at": text(40), "limit": whole(1, MAX_SLOTS)},
    ("POST", "/slots/hold"): {"slot_ref": _REF, "hold_key": _KEY, "hold_minutes": _MINUTES, "check_only": boolean()},
    ("POST", "/slots/confirm"): {"hold_key": _KEY},
    ("POST", "/slots/cancel"): {"hold_key": _KEY},
    ("POST", "/slots/waitlist/join"): {"slot_ref": _REF, "person": text(120)},
    ("POST", "/slots/waitlist/answer"): {"entry_id": _REF, "answer": text(16), "offer_token": text(200)},
    ("POST", "/slots/waitlist/remove"): {"entry_id": _REF},
    ("POST", "/slots/tick"): {},
    ("POST", "/slots/hold_for_check"): {"hold_key": _KEY, "slot_ref": _REF, "note": _NOTE},
    ("POST", "/slots/resume"): {"hold_key": _KEY, "outcome": text(40), "receipt_ref": _NOTE},
    ("GET", "/slots/list"): {"job_ref": _REF},
    ("POST", "/slots/jobs/delete"): {"job_ref": _REF},
    ("POST", "/slots/customer/book"): {"slot_ref": _REF, "hold_key": _KEY, "step": text(16)},
}


def _ep(method: str, path: str, handler: Callable[[Context, dict[str, Any]], Any], purpose: str, doc: str, required: tuple[str, ...] = (),
        result: bool = True) -> Endpoint:
    return Endpoint(method, path, handler, purpose, required=required, returns_result=result, public_doc=doc,
                    fields=FIELDS.get((method, path), {}))


PRODUCT = Product(
    name="slots", title="Slots", rule_version=RULE_VERSION, setup=book.setup, on_workspace_exit=book.forget_workspace, on_items_delete=book.forget_jobs,
    endpoints=[
        _ep("POST", "/slots/resources", set_resource, "set_slot_resource", "Add or change a resource: zone, slot length, buffer, weekly opening hours",
            ("name", "zone", "slot_minutes", "buffer_minutes", "hours"), False),
        _ep("POST", "/slots/offer", offer, "offer_slots", "List the free slots for a job, and why every other slot is not offered", ("job_ref",)),
        _ep("POST", "/slots/hold", hold, "hold_slot", "Hold a slot for a set number of minutes under a request key", ("slot_ref", "hold_key")),
        _ep("POST", "/slots/confirm", confirm, "confirm_slot", "Confirm a hold that has not expired", ("hold_key",)),
        _ep("POST", "/slots/cancel", cancel, "cancel_slot", "Cancel a hold or a booking; the slot goes to its waitlist", ("hold_key",)),
        _ep("POST", "/slots/waitlist/join", waitlist_join, "join_slot_waitlist", "Put a person on a taken slot's waitlist", ("slot_ref", "person")),
        _ep("POST", "/slots/waitlist/answer", waitlist_answer, "answer_slot_offer", "Record the offered person's accept or decline",
            ("entry_id", "answer", "offer_token")),
        _ep("POST", "/slots/waitlist/remove", waitlist_remove, "leave_slot_waitlist", "Take a person off a waitlist", ("entry_id",)),
        _ep("POST", "/slots/tick", tick, "advance_slot_clock", "Apply what time changed: expired holds and offers, the next person in line"),
        _ep("POST", "/slots/hold_for_check", hold_for_check, "hold_slot_for_check", "Keep a slot until an operator has checked an uncertain booking",
            ("hold_key",)),
        _ep("POST", "/slots/resume", resume, "resume_slot_check", "Confirm or release a slot held for a check, with a receipt reference", ("hold_key",)),
        _ep("GET", "/slots/list", list_all, "list_slots", "This workspace's bookings, waitlists and resources", (), False),
        _ep("POST", "/slots/jobs/delete", delete_job, "delete_slot_job", "Delete a job with its holds, bookings, waitlist entries and results",
            ("job_ref",), False),
        _ep("POST", "/slots/customer/book", customer_book, "book_slot_as_customer",
            "Hold, confirm, cancel or view one slot of a shop with the slot reference it gave you and your own hold key", ("slot_ref", "hold_key")),
    ],
)
