"""Listing service: the shop's copy kit for one product.

The owner sends the product's fact card (name, price, link, image description, facts) and, if they like, a photo:
  POST /listing/draft     check the card and write copy for X, LinkedIn and Instagram
  POST /listing/approve   approve one exact draft by its token; the export files appear only then
Around them: the saved kits, one kit, the channel limits, and deleting a kit.

The copy states only what the owner confirmed. Each line of each channel points at the card line it rests on. A reader,
when one is turned on, does two small things: it copies what a photo shows (notes and a visible price, never used as
copy) and it offers wording for a fact. The photo is read twice, and a visible price counts only when both readings
give it; where they differ the owner is asked, with both readings as `choices`. A wording is kept only when the confirmed fact is in it as written; a reader
that is wrong, late or malformed leaves the owner's own words in place. A fact, a photo or a reply that reads like an
instruction is data: it is listed in `ignored_instructions` and nothing else happens with it.

The photo is read once and not kept. Editing the card makes a new draft with a new token and clears the approval.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
from sqlite3 import Connection
from typing import Any, Callable

from counter.core.envelope import Evidence, Missing, Result
from counter.core.ids import new_id, now_iso
from counter.core.kit import Conflict, Context, Endpoint, InputError, Product
from counter.core.model import ModelMalformed, ModelTimeout
from counter.core.reader import TwoReadings, money_units, read_twice

from . import engine, store
from .engine import RULE_VERSION
from .store import Source

NAME = store.PRODUCT
MAX_PHOTO_BYTES = 8 * 1024 * 1024
STATES = ("needs_owner", "ready_for_approval", "approved")
_HIDDEN = ("_record_id",)


# ------------------------------------------------------------------------------------------------ helpers
def _kit_id(workspace_id: str, key: str) -> str:
    """One kit per product name in a workspace, so a new draft of the same product replaces the earlier one."""
    return "kit_" + hashlib.sha256((workspace_id + "\0" + key).encode("utf-8")).hexdigest()[:20]


def _own_kit(src: Source, ctx: Context, kit_id: Any) -> dict:
    kit = store.get(src, ctx.workspace_id, "kit", str(kit_id))
    if kit is None:
        raise PermissionError("no such kit in this workspace")
    return kit


def _view(kit: dict) -> dict:
    return {k: v for k, v in kit.items() if k not in _HIDDEN}


def _mime(data: bytes) -> str:
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    return ""


def _photo(p: dict) -> bytes | None:
    """The photo's bytes, or None. It is taken out of the request so it is never stored."""
    raw = p.pop("photo_base64", None)
    if raw is None or raw == "":
        return None
    if not isinstance(raw, str):
        raise InputError("photo_base64 must be the photo's bytes in base64")
    if len(raw) > MAX_PHOTO_BYTES * 4 // 3 + 1024:
        return b"\0" * (MAX_PHOTO_BYTES + 1)
    try:
        return base64.b64decode(raw.split(",", 1)[1] if raw.startswith("data:") else raw, validate=True)
    except (binascii.Error, ValueError):
        raise InputError("photo_base64 is not valid base64") from None


def _evidence(kit_id: str, token: str | None, card_lines: list, channels: dict) -> list:
    """One entry per card line the copy uses: the confirmed line, its place in the fact card, and where it is used."""
    used = {}
    for channel, body in channels.items():
        for line in body["lines"]:
            for key in line["rests_on"]:
                used.setdefault(key, [])
                if channel not in used[key]:
                    used[key].append(channel)
    out = []
    for row in card_lines:
        if row["id"] in used or (row["id"] == "alt" and channels):
            where = used.get(row["id"], ["alt.txt"])
            out.append(Evidence(f"listing:kit/{kit_id}/fact-card", "user_input", row["text"], (token or "")[:16], list(row["range"]),
                                locator={"field": row["id"], "used_in": where},
                                note=f"confirmed by the owner; {row['id']} is stated in " + ", ".join(where)))
    return out


def _unreadable(ctx: Context, image: bytes, mime: str) -> str:
    """Why this photo is not given to a reader, or "" when it is."""
    if len(image) > MAX_PHOTO_BYTES or not image:
        return "the photo is over 8 MB"
    if not mime:
        return "not a JPEG, PNG, WebP or GIF image"
    if ctx.model is None:
        return "no photo reader is turned on"
    return ""


def _compared(two: TwoReadings, image: bytes, mime: str, asks: bool, missing: list[Missing],
              ignored: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any], str]:
    """(photo, notes, visible price) from two readings of one photo. A price counts only when both readings give it."""
    got, again = engine.photo_notes(two.first), engine.photo_notes(two.second)
    ignored += got["ignored"] + [row for row in again["ignored"] if row not in got["ignored"]]
    said = [g["price"] or g["price_unclear"] for g in (got, again)]
    same = money_units()(said[0]) == money_units()(said[1])         # "$29" and "$29.00" are one price
    seen = got["price"] if same else ""
    photo = {"read": True, "kept": False, "bytes": len(image), "media_type": mime, "why": ""}
    notes = {"description": got["description"], "visible_price": said[0] if same else "",
             "status": "unverified; never used in the copy"}
    if not same:
        notes["visible_price_readings"] = said
        if asks:
            shown = [s or "no price" for s in said]
            missing.append(Missing("photo_price", f"the photo was read twice and the two readings of its price differ: {shown[0]} and {shown[1]}",
                                   "Which price is printed on the photo? Pick one, type it as photo_price, or set price_decision to "
                                   "use_approved_price",
                                   choices=[{"value": s, "send": {"photo_price": s} if s else {"price_decision": "use_approved_price"}}
                                            for s in said]))
    elif got["price_unclear"] and asks:
        missing.append(Missing("photo_price", f"the photo shows a price that cannot be compared: {got['price_unclear']}",
                               "Type the price printed on the photo as photo_price, written like $29, or set price_decision "
                               "to use_approved_price"))
    return photo, notes, seen


def _read_photo(ctx: Context, image: bytes | None, typed_price: str, decision: str) -> tuple:
    """(photo, notes, missing, ignored, visible price). The reader copies; nothing it says becomes copy."""
    missing, ignored, notes, seen = [], [], None, ""
    if image is None:
        return None, None, missing, ignored, seen
    mime = _mime(image)
    why = _unreadable(ctx, image, mime)
    photo = {"read": False, "kept": False, "why": why}
    asks = not typed_price and decision != "use_approved_price"
    if not why:
        two = read_twice(ctx.model, engine.PHOTO_TASK, engine.PHOTO_INSTRUCTIONS, images=(image,))
        ctx.cost("model", two.calls)
        if isinstance(two.failed, ModelTimeout):
            photo["why"] = "the reader did not answer in time"
        elif two.failed is not None:
            photo["why"] = "the reader's reply was malformed"
        else:
            photo, notes, seen = _compared(two, image, mime, asks, missing, ignored)
    if not photo["read"] and not typed_price and decision != "use_approved_price":
        missing.append(Missing("photo_price", f"the photo was not read ({photo['why']}), so a price printed on it is unchecked",
                               "Type the price printed on the photo as photo_price, or set price_decision to use_approved_price "
                               "if it shows none or your price is the right one"))
    return photo, notes, missing, ignored, seen


# ------------------------------------------------------------------------------------------------ draft
def _reader_wording(ctx: Context, p: dict[str, Any], card: dict[str, Any], built: dict[str, Any], missing: list[Missing],
                    ignored: list[dict[str, Any]]) -> tuple[dict[str, Any], list]:
    """(the kit built with a reader's wording where it passes the checks, the wording that was dropped). Without a
    reader, or when it is late or malformed, the kit stays as built from the owner's own words."""
    wants_reader = p.get("wording") != "plain" and ctx.model is not None and any(c not in card["overrides"] for c in engine.CHANNELS)
    if not (wants_reader and built["stamp"]):
        return built, []
    ctx.cost("model")
    try:
        reply = ctx.model.read(engine.WORDING_TASK, engine.WORDING_INSTRUCTIONS, text=engine.wording_request(built["card"]))
        if not isinstance(reply, dict):
            raise ModelMalformed("the reader's reply is not the form asked for")
    except (ModelTimeout, ModelMalformed) as exc:
        late = isinstance(exc, ModelTimeout)
        missing.append(Missing("wording", "the reader did not answer in time" if late else "the reader's reply was malformed",
                               "The copy uses your facts as you wrote them. Draft again for other wording, or approve this one",
                               blocking=False))
        return built, []
    for extra in sorted(set(reply) - set(engine.CHANNELS))[:10]:
        ignored.append({"where": "reader reply", "text": f"the reader's reply carried \"{str(extra)[:40]}\"",
                        "why": "the reader only offers wording for confirmed facts; anything else it says is not used"})
    built = engine.build(card, reply)
    return built, built["dropped"]


def _save_kit(conn: Connection, ws: str, kit_id: str, token: str | None, data: dict[str, Any], card: dict[str, Any], res: Result) -> None:
    """Save the kit under the write lock. The same exact kit sent again keeps its approval; any change clears it."""
    old = store.get(conn, ws, "kit", kit_id)
    if old is not None and token and old.get("token") == token and old.get("state") == "approved":
        data.update(state="approved", files=old["files"], approved_at=old["approved_at"], unchanged=True,
                    summary=f"Copy kit for {card['name']}: approved, nothing changed")
        res.status = "approved"
    elif old is not None:
        rows = conn.execute("SELECT result_id, body_json FROM results WHERE workspace_id=? AND product=? AND stale=0", (ws, NAME)).fetchall()
        for r in rows:
            if r["result_id"] != res.result_id and (json.loads(r["body_json"]).get("data") or {}).get("kit_id") == kit_id:
                conn.execute("UPDATE results SET stale=1, stale_reason=? WHERE result_id=? AND workspace_id=?",
                             ("replaced by a newer draft of this kit", r["result_id"], ws))
    store.put(conn, ws, "kit", kit_id, {**data, "result_id": res.result_id, "card": card,
                                        "created_at": (old or {}).get("created_at") or now_iso(), "updated_at": now_iso()})


def draft(ctx: Context, p: dict[str, Any]) -> Result:
    ws = ctx.workspace_id
    if p.get("wording") not in (None, "plain", "reader"):
        raise InputError("wording is plain or reader")
    image = _photo(p)
    try:
        card = engine.clean(p)
    except engine.ListingError as exc:
        raise InputError(str(exc)) from None
    key = engine.product_key(card["name"])
    kit_id = _kit_id(ws, key)
    photo, notes, missing, ignored, seen = _read_photo(ctx, image, card["photo_price"], card["price_decision"])
    if seen and not card["photo_price"]:
        card["photo_price"] = seen

    built, dropped = _reader_wording(ctx, p, card, engine.build(card), missing, ignored)
    card = built["card"]
    ignored = built["ignored"] + ignored
    missing = [Missing(q["field"], q["reason"], q["ask"], q["blocking"]) for q in built["problems"]] + missing
    blocked = any(m.blocking for m in missing)
    channels = {} if blocked else built["channels"]
    token = None if blocked else built["stamp"]
    reader_lines = sum(1 for c in channels.values() for ln in c["lines"] if ln["wording"] == "reader")
    wording_by = "reader, checked against the fact card" if reader_lines else "owner"
    lines = engine.card_lines(card)
    state = "needs_owner" if blocked else "ready_for_approval"
    summary = (f"Copy kit for {card['name']}: " + ("three channel drafts wait for your approval" if not blocked else
                                                    f"{sum(1 for m in missing if m.blocking)} question(s) for the owner before any copy is written"))
    data = {"summary": summary, "kit_id": kit_id, "product_key": key, "state": state, "token": token,
            "name": card["name"], "price": card["price"], "url": card["url"], "alt": card["alt"] or card["name"],
            "photo_price": card["photo_price"], "price_decision": card["price_decision"], "blocked": card["blocked"],
            "facts": [{"id": f"F{i}", "text": f} for i, f in enumerate(card["facts"], 1)],
            "fact_card": {"text": engine.card_text(card), "lines": lines},
            "channels": channels, "limits": dict(engine.LIMITS), "wording_by": wording_by, "dropped_wording": dropped,
            "ignored_instructions": ignored, "photo": photo, "photo_notes": notes, "files": {}, "approved_at": None,
            "reader_on": ctx.model is not None}
    evidence = _evidence(kit_id, token, lines, channels)
    res = Result(NAME, state, data, RULE_VERSION, evidence=evidence, missing=missing, result_id=new_id("res"),
                 sources=[("listing-rules", RULE_VERSION)])

    def commit(conn: Connection, _res: Result) -> None:
        _save_kit(conn, ws, kit_id, token, data, card, res)

    ctx.after(commit)
    return res


# ------------------------------------------------------------------------------------------------ approve
def approve(ctx: Context, p: dict[str, Any]) -> Result:
    """Approve one exact draft. The token names the card and the copy the owner looked at; a newer draft has another."""
    ws = ctx.workspace_id
    token = p["token"]
    if not isinstance(token, str):
        raise InputError("token must be the token of the draft you are approving")

    def checked(kit: dict[str, Any]) -> dict[str, Any]:
        if kit["state"] == "needs_owner" or not kit.get("token"):
            raise Conflict("this kit has open questions; settle them and draft again before approving")
        if kit["token"] != token:
            raise Conflict("the fact card or the copy changed since this token was given; look at the newest draft and approve that")
        return kit

    kit = checked(_own_kit(ctx.db, ctx, p["kit_id"]))
    card = kit["card"]
    data = {k: v for k, v in _view(kit).items() if k not in ("card", "result_id", "created_at", "updated_at", "unchanged")}
    data.update(state="approved", files=engine.files_of(card, kit["channels"]), approved_at=kit.get("approved_at") or now_iso(),
                summary=f"Copy kit for {card['name']}: approved, four files ready")
    res = Result(NAME, "approved", data, RULE_VERSION, solved=True, result_id=new_id("res"),
                 evidence=_evidence(kit["kit_id"], token, kit["fact_card"]["lines"], kit["channels"]),
                 sources=[("listing-rules", RULE_VERSION)])

    def commit(conn: Connection, _res: Result) -> None:
        now_kit = checked(_own_kit(conn, ctx, p["kit_id"]))
        store.put(conn, ws, "kit", now_kit["kit_id"], {**now_kit, "state": "approved", "files": data["files"],
                                                       "approved_at": data["approved_at"], "summary": data["summary"], "updated_at": now_iso()})

    ctx.after(commit)
    return res


# ------------------------------------------------------------------------------------------------ read back, delete
def list_kits(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    kits = store.all_of(ctx.db, ctx.workspace_id, "kit")
    return {"count": len(kits), "kits": [{k: kit.get(k) for k in ("kit_id", "name", "price", "state", "summary", "updated_at", "approved_at")}
                                         for kit in kits]}


def get_kit(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    return _view(_own_kit(ctx.db, ctx, p["kit_id"]))


def limits(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    return {"channels": list(engine.CHANNELS), "limits": dict(engine.LIMITS), "link_weight_on_x": engine.URL_WEIGHT,
            "max_facts": engine.MAX_FACTS, "max_photo_bytes": MAX_PHOTO_BYTES, "reader_on": ctx.model is not None,
            "note": "working limits; the channel itself has the last word", "_no_meter": True}


def delete_kit(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    """Delete a kit: its fact card, its copy, its files and every result made for it."""
    ws = ctx.workspace_id
    kit = _own_kit(ctx.db, ctx, p["kit_id"])
    rows = ctx.db.query("SELECT result_id, body_json FROM results WHERE workspace_id=? AND product=?", (ws, NAME))
    results = [r["result_id"] for r in rows if (json.loads(r["body_json"]).get("data") or {}).get("kit_id") == kit["kit_id"]]
    ctx.kit.lifecycle.purge_items(ws, result_ids=results, record_ids=[kit["_record_id"]], refs=[kit["kit_id"]], drop_reminders=True)
    return {"deleted": True, "kit_id": kit["kit_id"], "results_deleted": len(results)}


def _ep(method: str, path: str, handler: Callable[[Context, dict[str, Any]], Any], purpose: str, doc: str,
        required: tuple[str, ...] = (), result: bool = False) -> Endpoint:
    return Endpoint(method, path, handler, purpose, required=required, returns_result=result, public_doc=doc)


PRODUCT = Product(
    name="listing", title="Listing", rule_version=RULE_VERSION,
    endpoints=[
        _ep("POST", "/listing/draft", draft, "draft_listing_copy",
            "Write copy for three channels from a product's confirmed facts; anything unconfirmed comes back as a question",
            ("name", "facts"), True),
        _ep("POST", "/listing/approve", approve, "approve_listing_copy",
            "Approve one exact draft by its token and get the export files", ("kit_id", "token"), True),
        _ep("GET", "/listing/kits", list_kits, "list_listing_kits", "List your copy kits"),
        _ep("GET", "/listing/kit", get_kit, "view_listing_kit", "One copy kit with its fact card, channels and files", ("kit_id",)),
        _ep("GET", "/listing/limits", limits, "view_channel_limits", "The length limit of each channel and whether a reader is on"),
        _ep("POST", "/listing/delete", delete_kit, "delete_listing_kit", "Delete a copy kit and every result made for it", ("kit_id",)),
    ],
)
