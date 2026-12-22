"""The booking ledger: resources, slot references, holds, bookings, the busy ranges and the waitlist.

Every function here takes a connection that is already inside a write transaction (`db.tx()`, BEGIN IMMEDIATE), so a
check and the change that follows it can never interleave with another writer. Busy ranges are half-open
[start, end + buffer) per resource; they are checked in the transaction, inserted in resource-id order, and a trigger
on the table refuses an overlapping row whoever writes it.

States of a booking: held -> confirmed | cancelled | expired | check;  check -> confirmed | released;
confirmed -> cancelled. States of a waitlist entry: waiting -> offered -> accepted | declined | expired | checking;
waiting | offered -> removed; waiting -> closed (the slot started); checking -> accepted | released.
One slot has at most one live offer, and a live offer holds the slot, so exactly one person can win it.
Notifications are rows in the outbox, written in the same transaction as the change they tell about.
"""
from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
from datetime import datetime, timedelta
from typing import Any, Optional

from ..core import outbox
from ..core.ids import new_id
from ..core.kit import Toolkit
from . import engine

HOLD_MINUTES = 10      # rule: how long a hold lasts when the resource does not say
OFFER_MINUTES = 10     # rule: how long a waitlist offer lasts when the resource does not say
RESERVED_KEYS = ("waitlist:", "customer:")
REJOIN_FROM = ("removed", "declined", "expired", "released", "closed")

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS slots_resources (
        resource_id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, name TEXT NOT NULL, name_key TEXT NOT NULL,
        zone TEXT NOT NULL, slot_minutes INTEGER NOT NULL, buffer_minutes INTEGER NOT NULL, hold_minutes INTEGER NOT NULL,
        offer_minutes INTEGER NOT NULL, hours_json TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        UNIQUE (workspace_id, name_key))""",
    """CREATE TABLE IF NOT EXISTS slots_refs (
        slot_ref TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, job_ref TEXT NOT NULL, slot_key TEXT NOT NULL,
        resources_json TEXT NOT NULL, start_utc TEXT NOT NULL, end_utc TEXT NOT NULL, zone TEXT NOT NULL,
        created_at TEXT NOT NULL, UNIQUE (workspace_id, job_ref, slot_key))""",
    """CREATE TABLE IF NOT EXISTS slots_bookings (
        booking_id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, job_ref TEXT NOT NULL, slot_ref TEXT NOT NULL,
        slot_key TEXT NOT NULL, hold_key TEXT NOT NULL, state TEXT NOT NULL, via TEXT NOT NULL, start_utc TEXT NOT NULL,
        end_utc TEXT NOT NULL, held_until TEXT, receipt_ref TEXT, note TEXT, entry_id TEXT, created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL, UNIQUE (workspace_id, hold_key))""",
    "CREATE INDEX IF NOT EXISTS slots_bookings_due ON slots_bookings (workspace_id, state, held_until)",
    """CREATE TABLE IF NOT EXISTS slots_busy (
        workspace_id TEXT NOT NULL, resource_id TEXT NOT NULL, start_utc TEXT NOT NULL, busy_until_utc TEXT NOT NULL,
        booking_id TEXT NOT NULL, PRIMARY KEY (workspace_id, resource_id, start_utc), CHECK (start_utc < busy_until_utc))""",
    """CREATE TRIGGER IF NOT EXISTS slots_busy_no_overlap BEFORE INSERT ON slots_busy
        WHEN EXISTS (SELECT 1 FROM slots_busy b WHERE b.workspace_id = NEW.workspace_id AND b.resource_id = NEW.resource_id
                     AND b.start_utc < NEW.busy_until_utc AND NEW.start_utc < b.busy_until_utc)
        BEGIN SELECT RAISE(ABORT, 'slots: this resource is already busy in that time'); END""",
    """CREATE TRIGGER IF NOT EXISTS slots_busy_no_edit BEFORE UPDATE ON slots_busy
        BEGIN SELECT RAISE(ABORT, 'slots: a busy range is removed and written again, never edited'); END""",
    """CREATE TABLE IF NOT EXISTS slots_waitlist (
        entry_id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, slot_key TEXT NOT NULL, slot_ref TEXT NOT NULL,
        job_ref TEXT NOT NULL, person TEXT NOT NULL, seq INTEGER NOT NULL, state TEXT NOT NULL, offer_token TEXT,
        offer_until TEXT, booking_id TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        UNIQUE (workspace_id, slot_key, person))""",
    """CREATE UNIQUE INDEX IF NOT EXISTS slots_waitlist_one_offer ON slots_waitlist (workspace_id, slot_key)
        WHERE state IN ('offered', 'checking')""",
]
TABLES = ("slots_busy", "slots_bookings", "slots_waitlist", "slots_refs", "slots_resources")
# every column of each table, in the order the table declares them
RESOURCE_COLUMNS = ("resource_id, workspace_id, name, name_key, zone, slot_minutes, buffer_minutes, hold_minutes, offer_minutes, "
                    "hours_json, created_at, updated_at")
REF_COLUMNS = "slot_ref, workspace_id, job_ref, slot_key, resources_json, start_utc, end_utc, zone, created_at"
BOOKING_COLUMNS = ("booking_id, workspace_id, job_ref, slot_ref, slot_key, hold_key, state, via, start_utc, end_utc, held_until, "
                   "receipt_ref, note, entry_id, created_at, updated_at")
WAITLIST_COLUMNS = ("entry_id, workspace_id, slot_key, slot_ref, job_ref, person, seq, state, offer_token, offer_until, booking_id, "
                    "created_at, updated_at")
WAITLIST_COLUMNS_OF_W = ", ".join("w." + c for c in WAITLIST_COLUMNS.split(", "))

Row = dict[str, Any]                                   # one stored row, or one view of it
Step = tuple[Optional[Row], Row, bool]                 # (the row or None, why, whether anything changed)
StepWithOffers = tuple[Optional[Row], Row, bool, list[Row]]   # the same, then the waitlist offers the step set off



class KeyReused(RuntimeError):
    """A request key that already belongs to a different slot."""


def setup(kit: Toolkit) -> None:
    with kit.db.tx() as c:
        for stmt in SCHEMA:
            c.execute(stmt)


def forget_workspace(conn: sqlite3.Connection, workspace_id: str) -> None:
    for t in TABLES:
        conn.execute(f"DELETE FROM {t} WHERE workspace_id=?", (workspace_id,))


def why(code: str, ok: bool, **detail: Any) -> dict[str, Any]:
    """The plain-data reason every answer carries."""
    return {"code": code, "ok": ok, **detail}


def notify(conn: sqlite3.Connection, ws: str, etype: str, to: str, key: str, payload: dict[str, Any]) -> None:
    """One outbox row per (event type, subject): a repeated step never tells anyone twice."""
    eid = "evt_" + hashlib.sha256("|".join((ws, etype, key)).encode("utf-8")).hexdigest()[:24]
    outbox.emit(conn, ws, etype, {"notification": True, "to": to, **payload}, event_id=eid)


# ------------------------------------------------------------------------------------------------ resources
def resource_view(row: sqlite3.Row) -> dict[str, Any]:
    r = dict(row)
    return {"resource_id": r["resource_id"], "name": r["name"], "zone": r["zone"], "slot_minutes": r["slot_minutes"],
            "buffer_minutes": r["buffer_minutes"], "hold_minutes": r["hold_minutes"], "offer_minutes": r["offer_minutes"],
            "hours": json.loads(r["hours_json"]), "updated_at": r["updated_at"]}


def save_resource(conn: sqlite3.Connection, ws: str, now_s: str, spec: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    key = spec["name"].casefold()
    row = conn.execute("SELECT resource_id FROM slots_resources WHERE workspace_id=? AND name_key=?", (ws, key)).fetchone()
    values = (spec["name"], spec["zone"], spec["slot_minutes"], spec["buffer_minutes"], spec["hold_minutes"], spec["offer_minutes"],
              json.dumps(spec["hours"], sort_keys=True), now_s)
    if row:
        rid = row["resource_id"]
        conn.execute("UPDATE slots_resources SET name=?, zone=?, slot_minutes=?, buffer_minutes=?, hold_minutes=?, offer_minutes=?, "
                     "hours_json=?, updated_at=? WHERE resource_id=?", (*values, rid))
    else:
        rid = new_id("rsc")
        conn.execute("INSERT INTO slots_resources (name, zone, slot_minutes, buffer_minutes, hold_minutes, offer_minutes, hours_json, "
                     "updated_at, resource_id, workspace_id, name_key, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                     (*values, rid, ws, key, now_s))
    return resource_view(conn.execute(f"SELECT {RESOURCE_COLUMNS} FROM slots_resources WHERE resource_id=?", (rid,)).fetchone()), not row


def resources(conn: sqlite3.Connection, ws: str) -> list[dict[str, Any]]:
    return [resource_view(r) for r in conn.execute(f"SELECT {RESOURCE_COLUMNS} FROM slots_resources WHERE workspace_id=? ORDER BY name_key", (ws,))]


def find_resources(conn: sqlite3.Connection, ws: str, names: list[str]) -> tuple[list[dict[str, Any]], list[str]]:
    """(found, unknown) for names or ids, in the order asked, each resource once."""
    have = resources(conn, ws)
    found, unknown = [], []
    for n in names:
        hit = next((r for r in have if n == r["resource_id"] or n.strip().casefold() == r["name"].casefold()), None)
        if hit is None:
            unknown.append(n)
        elif hit not in found:
            found.append(hit)
    return found, unknown


# ------------------------------------------------------------------------------------------------ slot references
def ref_for(conn: sqlite3.Connection, ws: str, job_ref: str, res: list[dict[str, Any]], start_s: str, end_s: str, zone: str, now_s: str) -> str:
    """The reference of one slot for one job: the same slot asked twice keeps its reference."""
    ids_ = sorted(r["resource_id"] for r in res)
    key = engine.slot_key(ids_, start_s, end_s)
    row = conn.execute("SELECT slot_ref FROM slots_refs WHERE workspace_id=? AND job_ref=? AND slot_key=?", (ws, job_ref, key)).fetchone()
    if row:
        return row["slot_ref"]
    ref = "slot_" + secrets.token_urlsafe(18)
    conn.execute("INSERT INTO slots_refs VALUES (?,?,?,?,?,?,?,?,?)", (ref, ws, job_ref, key, json.dumps(ids_), start_s, end_s, zone, now_s))
    return ref


def get_ref(conn: sqlite3.Connection, slot_ref: str, ws: str | None = None) -> Optional[dict[str, Any]]:
    row = conn.execute(f"SELECT {REF_COLUMNS} FROM slots_refs WHERE slot_ref=?", (slot_ref,)).fetchone()
    if row is None or (ws is not None and row["workspace_id"] != ws):
        return None
    return dict(row)


def ref_resources(conn: sqlite3.Connection, ref: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for rid in json.loads(ref["resources_json"]):       # stored sorted: the fixed order every writer follows
        row = conn.execute(f"SELECT {RESOURCE_COLUMNS} FROM slots_resources WHERE resource_id=? AND workspace_id=?", (rid, ref["workspace_id"])).fetchone()
        if row is not None:
            out.append(resource_view(row))
    return out


def slot_times(ref: dict[str, Any]) -> dict[str, str]:
    tz = engine.zone(ref["zone"])
    return {"local_start": engine.local_text(engine.parse_utc(ref["start_utc"]), tz),
            "local_end": engine.local_text(engine.parse_utc(ref["end_utc"]), tz), "utc_start": ref["start_utc"], "utc_end": ref["end_utc"]}


# ------------------------------------------------------------------------------------------------ busy ranges
BUSY_LABEL = {"held": "held", "confirmed": "booked", "check": "held_for_check"}


def busy(conn: sqlite3.Connection, ws: str, res: list[dict[str, Any]], start_s: str, end: datetime) -> list[dict[str, str]]:
    """Who blocks [start, end + buffer) on these resources, one entry per blocked resource."""
    out = []
    for r in sorted(res, key=lambda x: x["resource_id"]):
        until = engine.iso(engine.busy_until(end, r["buffer_minutes"]))
        row = conn.execute(
            "SELECT k.booking_id, k.state, k.via FROM slots_busy b JOIN slots_bookings k ON k.booking_id=b.booking_id "
            "WHERE b.workspace_id=? AND b.resource_id=? AND b.start_utc<? AND ?<b.busy_until_utc ORDER BY b.start_utc LIMIT 1",
            (ws, r["resource_id"], until, start_s)).fetchone()
        if row is not None:
            label = "offered_to_waitlist" if row["state"] == "held" and row["via"] == "waitlist" else BUSY_LABEL.get(row["state"], row["state"])
            out.append({"resource": r["name"], "state": label})
    return out


def _reserve(conn: sqlite3.Connection, ws: str, res: list[dict[str, Any]], start_s: str, end: datetime, booking_id: str) -> None:
    for r in sorted(res, key=lambda x: x["resource_id"]):
        conn.execute("INSERT INTO slots_busy VALUES (?,?,?,?,?)",
                     (ws, r["resource_id"], start_s, engine.iso(engine.busy_until(end, r["buffer_minutes"])), booking_id))


def _free(conn: sqlite3.Connection, b: dict[str, Any], state: str, now_s: str, receipt_ref: str | None = None) -> None:
    conn.execute("DELETE FROM slots_busy WHERE workspace_id=? AND booking_id=?", (b["workspace_id"], b["booking_id"]))
    conn.execute("UPDATE slots_bookings SET state=?, held_until=NULL, updated_at=?, receipt_ref=COALESCE(?, receipt_ref) WHERE booking_id=?",
                 (state, now_s, receipt_ref, b["booking_id"]))


# ------------------------------------------------------------------------------------------------ bookings
def booking(conn: sqlite3.Connection, ws: str, hold_key: str) -> Optional[dict[str, Any]]:
    row = conn.execute(f"SELECT {BOOKING_COLUMNS} FROM slots_bookings WHERE workspace_id=? AND hold_key=?", (ws, hold_key)).fetchone()
    return dict(row) if row else None


def booking_view(conn: sqlite3.Connection, b: dict[str, Any] | None) -> Optional[dict[str, Any]]:
    if b is None:
        return None
    b = dict(conn.execute(f"SELECT {BOOKING_COLUMNS} FROM slots_bookings WHERE booking_id=?", (b["booking_id"],)).fetchone())
    ref = get_ref(conn, b["slot_ref"])
    return {"booking_id": b["booking_id"], "hold_key": b["hold_key"], "job_ref": b["job_ref"], "slot_ref": b["slot_ref"], "state": b["state"],
            "via": b["via"], **(slot_times(ref) if ref else {"utc_start": b["start_utc"], "utc_end": b["end_utc"]}),
            "held_until": b["held_until"], "receipt_ref": b["receipt_ref"], "note": b["note"], "entry_id": b["entry_id"],
            "resources": [r["name"] for r in ref_resources(conn, ref)] if ref else []}


def _event(b: dict[str, Any], **more: Any) -> dict[str, Any]:
    return {"job_ref": b["job_ref"], "slot_ref": b["slot_ref"], "booking_id": b["booking_id"], "utc_start": b["start_utc"], **more}


def can_hold(conn: sqlite3.Connection, ws: str, now: datetime, ref: dict[str, Any], hold_key: str) -> tuple[Optional[dict[str, Any]], dict[str, Any]]:
    """Whether hold() would go through for this slot and key, without holding. Returns (booking under this key or None, why)."""
    old = booking(conn, ws, hold_key)
    if old:
        if old["slot_ref"] != ref["slot_ref"]:
            raise KeyReused("this hold key already belongs to another slot")
        return old, why("repeat", old["state"] in ("held", "confirmed", "check"), state=old["state"])
    if engine.parse_utc(ref["start_utc"]) <= now:
        return None, why("slot_in_the_past", False)
    blockers = busy(conn, ws, ref_resources(conn, ref), ref["start_utc"], engine.parse_utc(ref["end_utc"]))
    if blockers:
        return None, why("slot_taken", False, blocked_by=blockers, can_join_waitlist=True)
    return None, why("free", True)


def hold(conn: sqlite3.Connection, ws: str, now: datetime, ref: dict[str, Any], hold_key: str, minutes: int | None = None, via: str = "shop",
         check: bool = False, note: str = "", entry_id: str | None = None) -> Step:
    """Hold a slot under a request key. Returns (booking or None, why, changed)."""
    now_s = engine.iso(now)
    old = booking(conn, ws, hold_key)
    if old:
        if old["slot_ref"] != ref["slot_ref"]:
            raise KeyReused("this hold key already belongs to another slot")
        return old, why("repeat", old["state"] in ("held", "confirmed", "check"), state=old["state"]), False
    start, end = engine.parse_utc(ref["start_utc"]), engine.parse_utc(ref["end_utc"])
    if start <= now:
        return None, why("slot_in_the_past", False), False
    res = ref_resources(conn, ref)
    blockers = busy(conn, ws, res, ref["start_utc"], end)
    if blockers:
        return None, why("slot_taken", False, blocked_by=blockers, can_join_waitlist=True), False
    lasts = minutes or min(r["offer_minutes" if entry_id else "hold_minutes"] for r in res)
    until = None if check else engine.iso(min(start, now + timedelta(minutes=lasts)))
    bid = new_id("bkg")
    conn.execute("INSERT INTO slots_bookings VALUES (?,?,?,?,?,?,?,?,?,?,?,NULL,?,?,?,?)",
                 (bid, ws, ref["job_ref"], ref["slot_ref"], ref["slot_key"], hold_key, "check" if check else "held", via,
                  ref["start_utc"], ref["end_utc"], until, note or None, entry_id, now_s, now_s))
    _reserve(conn, ws, res, ref["start_utc"], end, bid)
    b = booking(conn, ws, hold_key)
    if check:
        notify(conn, ws, "slots.check.started", "shop", bid, _event(b, note=note))
        return b, why("held_for_check", True, release_needs="receipt_ref"), True
    if not entry_id:
        notify(conn, ws, "slots.hold.created", "shop", bid, _event(b, held_until=until))
    return b, why("held", True, held_until=until, hold_minutes=lasts, free_on=[r["name"] for r in res]), True


def _set_entry(conn: sqlite3.Connection, entry_id: str | None, state: str, now_s: str) -> None:
    if entry_id:
        conn.execute("UPDATE slots_waitlist SET state=?, updated_at=? WHERE entry_id=?", (state, now_s, entry_id))


def confirm(conn: sqlite3.Connection, ws: str, now: datetime, hold_key: str) -> Step:
    """Confirm a live hold. Call sweep() first in the same transaction: an expired hold is then already 'expired'."""
    now_s = engine.iso(now)
    b = booking(conn, ws, hold_key)
    if b is None:
        return None, why("unknown_hold_key", False), False
    if b["state"] == "confirmed":
        return b, why("repeat", True, state="confirmed"), False
    if b["state"] != "held":
        code = {"expired": "hold_expired", "cancelled": "hold_cancelled", "released": "hold_released", "check": "held_for_check"}[b["state"]]
        return b, why(code, False, state=b["state"]), False
    conn.execute("UPDATE slots_bookings SET state='confirmed', held_until=NULL, updated_at=? WHERE booking_id=?", (now_s, b["booking_id"]))
    _set_entry(conn, b["entry_id"], "accepted", now_s)
    notify(conn, ws, "slots.booking.confirmed", "shop", b["booking_id"], _event(b))
    return b, why("confirmed", True, confirmed_before=b["held_until"]), True


def cancel(conn: sqlite3.Connection, ws: str, now: datetime, hold_key: str) -> StepWithOffers:
    """Cancel a hold or a confirmed booking; the freed slot goes to its waitlist. Returns (booking, why, changed, offers)."""
    now_s = engine.iso(now)
    b = booking(conn, ws, hold_key)
    if b is None:
        return None, why("unknown_hold_key", False), False, []
    if b["state"] == "check":
        return b, why("held_for_check", False, state="check", release_needs="receipt_ref"), False, []
    if b["state"] not in ("held", "confirmed"):
        return b, why("repeat" if b["state"] == "cancelled" else "already_" + b["state"], True, state=b["state"]), False, []
    _free(conn, b, "cancelled", now_s)
    notify(conn, ws, "slots.booking.cancelled", "shop", b["booking_id"], _event(b, was=b["state"]))
    return b, why("cancelled", True, was=b["state"]), True, offer_waiting(conn, ws, now)


def hold_for_check(conn: sqlite3.Connection, ws: str, now: datetime, hold_key: str, ref: dict[str, Any] | None, note: str) -> Step:
    """Keep a slot out of circulation until an operator records what really happened."""
    now_s = engine.iso(now)
    b = booking(conn, ws, hold_key)
    if b is None:
        if ref is None:
            return None, why("unknown_hold_key", False), False
        return hold(conn, ws, now, ref, hold_key, check=True, note=note)
    if b["state"] == "check":
        return b, why("repeat", True, state="check"), False
    if b["state"] != "held":
        return b, why("not_a_live_hold", False, state=b["state"]), False
    conn.execute("UPDATE slots_bookings SET state='check', held_until=NULL, note=?, updated_at=? WHERE booking_id=?",
                 (note or None, now_s, b["booking_id"]))
    _set_entry(conn, b["entry_id"], "checking", now_s)
    notify(conn, ws, "slots.check.started", "shop", b["booking_id"], _event(b, note=note))
    return b, why("held_for_check", True, release_needs="receipt_ref"), True


def resume(conn: sqlite3.Connection, ws: str, now: datetime, hold_key: str, outcome: str, receipt_ref: str) -> StepWithOffers:
    """Close a manual check with the operator's receipt reference: confirm the booking or release the slot."""
    now_s = engine.iso(now)
    b = booking(conn, ws, hold_key)
    if b is None:
        return None, why("unknown_hold_key", False), False, []
    done = {"confirm": "confirmed", "release": "released"}[outcome]
    if b["state"] == done and b["receipt_ref"] == receipt_ref:
        return b, why("repeat", True, state=done), False, []
    if b["state"] != "check":
        return b, why("not_held_for_check", False, state=b["state"]), False, []
    if outcome == "confirm":
        conn.execute("UPDATE slots_bookings SET state='confirmed', receipt_ref=?, updated_at=? WHERE booking_id=?",
                     (receipt_ref, now_s, b["booking_id"]))
        _set_entry(conn, b["entry_id"], "accepted", now_s)
        notify(conn, ws, "slots.check.confirmed", "shop", b["booking_id"], _event(b, receipt_ref=receipt_ref))
        return b, why("confirmed_after_check", True, receipt_ref=receipt_ref), True, []
    _free(conn, b, "released", now_s, receipt_ref)
    _set_entry(conn, b["entry_id"], "released", now_s)
    notify(conn, ws, "slots.check.released", "shop", b["booking_id"], _event(b, receipt_ref=receipt_ref))
    return b, why("released_after_check", True, receipt_ref=receipt_ref), True, offer_waiting(conn, ws, now)


# ------------------------------------------------------------------------------------------------ waitlist
def entry(conn: sqlite3.Connection, ws: str, entry_id: str) -> Optional[dict[str, Any]]:
    row = conn.execute(f"SELECT {WAITLIST_COLUMNS} FROM slots_waitlist WHERE entry_id=? AND workspace_id=?", (entry_id, ws)).fetchone()
    return dict(row) if row else None


def entry_view(conn: sqlite3.Connection, e: dict[str, Any] | None, token: bool = False) -> Optional[dict[str, Any]]:
    if e is None:
        return None
    e = dict(conn.execute(f"SELECT {WAITLIST_COLUMNS} FROM slots_waitlist WHERE entry_id=?", (e["entry_id"],)).fetchone())
    ahead = conn.execute("SELECT COUNT(*) n FROM slots_waitlist WHERE workspace_id=? AND slot_key=? AND state='waiting' AND seq<?",
                         (e["workspace_id"], e["slot_key"], e["seq"])).fetchone()["n"]
    out = {"entry_id": e["entry_id"], "slot_ref": e["slot_ref"], "job_ref": e["job_ref"], "person": e["person"], "state": e["state"],
           "position": ahead + 1 if e["state"] == "waiting" else None, "offer_until": e["offer_until"], "booking_id": e["booking_id"]}
    if token:
        out["offer_token"] = e["offer_token"] if e["state"] == "offered" else None
    return out


def _entry_event(e: dict[str, Any], **more: Any) -> dict[str, Any]:
    return {"job_ref": e["job_ref"], "slot_ref": e["slot_ref"], "entry_id": e["entry_id"], "person": e["person"], **more}


def _entry_key(e: dict[str, Any]) -> str:
    return f"{e['entry_id']}:{e['seq']}"


def join(conn: sqlite3.Connection, ws: str, now: datetime, ref: dict[str, Any], person: str) -> Step:
    now_s = engine.iso(now)
    row = conn.execute(f"SELECT {WAITLIST_COLUMNS} FROM slots_waitlist WHERE workspace_id=? AND slot_key=? AND person=?", (ws, ref["slot_key"], person)).fetchone()
    old = dict(row) if row else None
    if old and old["state"] not in REJOIN_FROM:
        return old, why("repeat", True, state=old["state"]), False
    start, end = engine.parse_utc(ref["start_utc"]), engine.parse_utc(ref["end_utc"])
    if start <= now:
        return None, why("slot_in_the_past", False), False
    blockers = busy(conn, ws, ref_resources(conn, ref), ref["start_utc"], end)
    if not blockers:
        return None, why("slot_is_free", False, do_instead="hold the slot"), False
    seq = conn.execute("SELECT COALESCE(MAX(seq), 0) + 1 n FROM slots_waitlist WHERE workspace_id=?", (ws,)).fetchone()["n"]
    if old:
        eid = old["entry_id"]
        conn.execute("UPDATE slots_waitlist SET state='waiting', seq=?, slot_ref=?, job_ref=?, offer_token=NULL, offer_until=NULL, booking_id=NULL, "
                     "updated_at=? WHERE entry_id=?", (seq, ref["slot_ref"], ref["job_ref"], now_s, eid))
    else:
        eid = new_id("wle")
        conn.execute("INSERT INTO slots_waitlist VALUES (?,?,?,?,?,?,?,'waiting',NULL,NULL,NULL,?,?)",
                     (eid, ws, ref["slot_key"], ref["slot_ref"], ref["job_ref"], person, seq, now_s, now_s))
    e = entry(conn, ws, eid)
    notify(conn, ws, "slots.waitlist.joined", person, _entry_key(e), _entry_event(e))
    return e, why("joined", True, slot_blocked_by=blockers), True


def offer_waiting(conn: sqlite3.Connection, ws: str, now: datetime) -> list[dict[str, Any]]:
    """Offer every free slot that has people waiting to the first of them, in joining order, one person per slot.
    The offer holds the slot until the person answers or the offer runs out."""
    now_s = engine.iso(now)
    rows = conn.execute(f"SELECT {WAITLIST_COLUMNS} FROM slots_waitlist WHERE workspace_id=? AND state='waiting' ORDER BY seq", (ws,)).fetchall()
    settled, offers = set(), []
    for row in rows:
        e = dict(row)
        if e["slot_key"] in settled:
            continue
        settled.add(e["slot_key"])       # only the first person of a slot is looked at in one pass
        ref = get_ref(conn, e["slot_ref"], ws)
        if ref is None or engine.parse_utc(ref["start_utc"]) <= now:
            continue
        if conn.execute("SELECT 1 FROM slots_waitlist WHERE workspace_id=? AND slot_key=? AND state IN ('offered','checking')",
                        (ws, e["slot_key"])).fetchone():
            continue
        b, reason, changed = hold(conn, ws, now, ref, "waitlist:" + _entry_key(e), via="waitlist", entry_id=e["entry_id"])
        if not changed:
            continue
        token = secrets.token_hex(20)
        conn.execute("UPDATE slots_waitlist SET state='offered', offer_token=?, offer_until=?, booking_id=?, updated_at=? WHERE entry_id=?",
                     (token, b["held_until"], b["booking_id"], now_s, e["entry_id"]))
        times = slot_times(ref)
        notify(conn, ws, "slots.waitlist.offered", e["person"], _entry_key(e),
               _entry_event(e, offer_token=token, offer_until=b["held_until"], local_start=times["local_start"], utc_start=times["utc_start"]))
        offers.append({"entry_id": e["entry_id"], "person": e["person"], "slot_ref": e["slot_ref"], "job_ref": e["job_ref"],
                       "offer_until": b["held_until"], "why": why("first_waiting_person_of_a_freed_slot", True, queue_number=e["seq"])})
    return offers


def _offer_booking(conn: sqlite3.Connection, e: dict[str, Any]) -> Optional[dict[str, Any]]:
    row = conn.execute(f"SELECT {BOOKING_COLUMNS} FROM slots_bookings WHERE booking_id=?", (e["booking_id"],)).fetchone()
    return dict(row) if row else None


def answer(conn: sqlite3.Connection, ws: str, now: datetime, entry_id: str, reply: str, token: str) -> StepWithOffers:
    """The offered person's answer. Call sweep() first: an offer past its time is then already 'expired'."""
    now_s = engine.iso(now)
    e = entry(conn, ws, entry_id)
    if e is None:
        return None, why("unknown_entry", False), False, []
    if e["state"] == "waiting":
        return e, why("no_offer_yet", False, state="waiting"), False, []
    if not e["offer_token"] or not secrets.compare_digest(e["offer_token"], token):
        return e, why("wrong_offer_token", False), False, []
    if e["state"] == "offered":
        b = _offer_booking(conn, e)
        if reply == "accept":
            confirm(conn, ws, now, b["hold_key"])
            notify(conn, ws, "slots.waitlist.accepted", e["person"], _entry_key(e), _entry_event(e, booking_id=b["booking_id"]))
            return e, why("accepted", True, answered_before=e["offer_until"]), True, []
        _free(conn, b, "cancelled", now_s)
        _set_entry(conn, entry_id, "declined", now_s)
        notify(conn, ws, "slots.waitlist.declined", e["person"], _entry_key(e), _entry_event(e))
        return e, why("declined", True), True, offer_waiting(conn, ws, now)
    same = {"accept": "accepted", "decline": "declined"}[reply]
    if e["state"] == same:
        return e, why("repeat", True, state=same), False, []
    code = {"expired": "offer_expired", "accepted": "already_accepted", "declined": "offer_declined", "checking": "held_for_check"}
    return e, why(code.get(e["state"], "offer_closed"), False, state=e["state"]), False, []


def remove(conn: sqlite3.Connection, ws: str, now: datetime, entry_id: str) -> StepWithOffers:
    now_s = engine.iso(now)
    e = entry(conn, ws, entry_id)
    if e is None:
        return None, why("unknown_entry", False), False, []
    if e["state"] in ("accepted", "checking"):
        return e, why("already_" + e["state"], False, state=e["state"], do_instead="cancel or resume the booking"), False, []
    if e["state"] not in ("waiting", "offered"):
        return e, why("repeat" if e["state"] == "removed" else "already_" + e["state"], True, state=e["state"]), False, []
    if e["state"] == "offered":
        _free(conn, _offer_booking(conn, e), "cancelled", now_s)
    _set_entry(conn, entry_id, "removed", now_s)
    notify(conn, ws, "slots.waitlist.removed", e["person"], _entry_key(e), _entry_event(e, was=e["state"]))
    return e, why("removed", True, was=e["state"]), True, offer_waiting(conn, ws, now) if e["state"] == "offered" else []


# ------------------------------------------------------------------------------------------------ the clock step
def sweep(conn: sqlite3.Connection, ws: str, now: datetime) -> dict[str, list[dict[str, Any]]]:
    """Everything time alone changes: holds and offers that ran out, waitlists of slots that started, and freed slots
    going to the next person. Every write call runs this first, so no step ever acts on a hold that is past its time."""
    now_s = engine.iso(now)
    out = {"expired_holds": [], "expired_offers": [], "closed_entries": [], "waitlist_offers": []}
    due = conn.execute(f"SELECT {BOOKING_COLUMNS} FROM slots_bookings WHERE workspace_id=? AND state='held' AND held_until<=? ORDER BY held_until, booking_id",
                       (ws, now_s)).fetchall()
    for row in due:
        b = dict(row)
        _free(conn, b, "expired", now_s)
        if b["entry_id"]:
            e = entry(conn, ws, b["entry_id"])
            _set_entry(conn, b["entry_id"], "expired", now_s)
            notify(conn, ws, "slots.waitlist.expired", e["person"], _entry_key(e), _entry_event(e, offer_until=b["held_until"]))
            out["expired_offers"].append({"entry_id": e["entry_id"], "person": e["person"], "slot_ref": e["slot_ref"], "job_ref": e["job_ref"],
                                          "why": why("offer_ran_out", False, offer_until=b["held_until"])})
        else:
            notify(conn, ws, "slots.hold.expired", "shop", b["booking_id"], _event(b, held_until=b["held_until"]))
            out["expired_holds"].append({"hold_key": b["hold_key"], "booking_id": b["booking_id"], "slot_ref": b["slot_ref"],
                                         "job_ref": b["job_ref"], "why": why("hold_ran_out", False, held_until=b["held_until"])})
    late = conn.execute(f"SELECT {WAITLIST_COLUMNS_OF_W} FROM slots_waitlist w JOIN slots_refs r ON r.slot_ref=w.slot_ref "
                        "WHERE w.workspace_id=? AND w.state='waiting' AND r.start_utc<=? ORDER BY w.seq", (ws, now_s)).fetchall()
    for row in late:
        e = dict(row)
        _set_entry(conn, e["entry_id"], "closed", now_s)
        notify(conn, ws, "slots.waitlist.closed", e["person"], _entry_key(e), _entry_event(e))
        out["closed_entries"].append({"entry_id": e["entry_id"], "person": e["person"], "slot_ref": e["slot_ref"], "job_ref": e["job_ref"],
                                      "why": why("slot_started", False)})
    out["waitlist_offers"] = offer_waiting(conn, ws, now)
    return out


# ------------------------------------------------------------------------------------------------ listing, deleting
def listing(conn: sqlite3.Connection, ws: str, now: datetime, job_ref: str | None = None) -> dict[str, list[dict[str, Any]]]:
    now_s = engine.iso(now)
    q, args = (" AND job_ref=?", (ws, job_ref)) if job_ref else ("", (ws,))
    bookings = []
    for row in conn.execute(f"SELECT {BOOKING_COLUMNS} FROM slots_bookings WHERE workspace_id=?" + q + " ORDER BY start_utc, created_at, booking_id", args).fetchall():
        view = booking_view(conn, dict(row))
        view["past_its_time"] = bool(row["state"] == "held" and row["held_until"] <= now_s)     # the next write or tick expires it
        bookings.append(view)
    waits = [entry_view(conn, dict(r), token=True)
             for r in conn.execute(f"SELECT {WAITLIST_COLUMNS} FROM slots_waitlist WHERE workspace_id=?" + q + " ORDER BY seq", args).fetchall()]
    return {"bookings": bookings, "waitlists": waits, "resources": resources(conn, ws)}


def forget_jobs(conn: sqlite3.Connection, ws: str, keys: dict[str, Any]) -> None:
    """Delete the rows of jobs that were deleted, when a restored backup brings them back. No waitlist offer is made
    here: the slots these jobs held were already offered on when the jobs were first deleted."""
    for job_ref in keys.get("job_refs") or []:
        for r in conn.execute("SELECT booking_id FROM slots_bookings WHERE workspace_id=? AND job_ref=?", (ws, job_ref)).fetchall():
            conn.execute("DELETE FROM slots_busy WHERE workspace_id=? AND booking_id=?", (ws, r["booking_id"]))
        for t in ("slots_bookings", "slots_waitlist", "slots_refs"):
            conn.execute(f"DELETE FROM {t} WHERE workspace_id=? AND job_ref=?", (ws, job_ref))


def delete_job(conn: sqlite3.Connection, ws: str, now: datetime, job_ref: str) -> dict[str, Any]:
    """Remove a job's holds, bookings, waitlist entries and slot references; what it frees goes to the waitlists."""
    refs = [r["slot_ref"] for r in conn.execute("SELECT slot_ref FROM slots_refs WHERE workspace_id=? AND job_ref=?", (ws, job_ref))]
    books = [r["booking_id"] for r in conn.execute("SELECT booking_id FROM slots_bookings WHERE workspace_id=? AND job_ref=?", (ws, job_ref))]
    waits = [r["entry_id"] for r in conn.execute("SELECT entry_id FROM slots_waitlist WHERE workspace_id=? AND job_ref=?", (ws, job_ref))]
    for bid in books:
        conn.execute("DELETE FROM slots_busy WHERE workspace_id=? AND booking_id=?", (ws, bid))
    for t in ("slots_bookings", "slots_waitlist", "slots_refs"):
        conn.execute(f"DELETE FROM {t} WHERE workspace_id=? AND job_ref=?", (ws, job_ref))
    return {"slot_refs": refs, "booking_ids": books, "entry_ids": waits, "waitlist_offers": offer_waiting(conn, ws, now)}
