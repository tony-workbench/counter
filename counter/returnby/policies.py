"""The return rules Return By may use: the ones entered in this workspace, and no others.

index_for(kit, workspace_id) builds the versioned lookup from the workspace's own store_rules records. The lookup
counts as down when the switch "source:store_rules" is off or the records cannot be read; then no date is given.
"""
from __future__ import annotations

import json
from datetime import date, timedelta

from ..core import controls
from ..core.db import Database
from ..core.kit import Toolkit
from ..shared.policies import PolicyIndex

SOURCE = "store_rules"
KIND = "store_rules"
_REGISTRY: dict = {}   # database path -> {"kit": Toolkit, "down": bool}


class PolicyServiceDown(RuntimeError):
    pass


def register(kit: Toolkit) -> None:
    _REGISTRY.setdefault(kit.db.path, {"down": False})["kit"] = kit


def kit_for(db: Database) -> Toolkit | None:
    entry = _REGISTRY.get(db.path)
    return entry.get("kit") if entry else None


def set_down(kit: Toolkit, down: bool) -> None:
    """Make the rules unreadable for this toolkit (outage tests)."""
    _REGISTRY.setdefault(kit.db.path, {})["down"] = bool(down)


def index_for(kit: Toolkit, workspace_id: str) -> PolicyIndex:
    """The rules entered in one workspace. Raises PolicyServiceDown when they cannot be read."""
    if _REGISTRY.get(kit.db.path, {}).get("down") or not controls.enabled(kit.db, f"source:{SOURCE}"):
        raise PolicyServiceDown("your stores' return rules cannot be read right now")
    try:
        rows = kit.db.query("SELECT body_json FROM records WHERE workspace_id=? AND product='returnby' AND kind=? AND state='current' "
                            "ORDER BY created_at, record_id", (workspace_id, KIND))
        return PolicyIndex([json.loads(r["body_json"])["record"] for r in rows])
    except Exception as exc:  # noqa: BLE001 - any lookup failure is an outage, never a guess
        raise PolicyServiceDown(f"your stores' return rules cannot be read: {exc.__class__.__name__}") from exc


ORDER_DATE_LOOKBACK_DAYS = 60   # without an order date, the purchase may have happened up to this many days before delivery


def pick(index: PolicyIndex, merchant_id: str, order_date: str | None, delivered: list, region: str, channel: str, seller: str,
         pinned: str | None = None) -> dict:
    """The record in force at purchase time.

    Without an order date the purchase date is unknown: it lies between ORDER_DATE_LOOKBACK_DAYS before the earliest
    delivery and that delivery. Every version in force at some point of that span is a candidate. The version in force
    on the delivery date is the primary record; the others are returned in "alternates" so the rules compute readings
    under each candidate version and never confirm a date under a guessed version."""
    note = None
    on = order_date
    alternates = []
    if not on:
        ds = sorted(d for d in delivered if d)
        if not ds:
            return {"status": "no_date", "record": None, "pinned": pinned}
        on = ds[0]
        start = (date.fromisoformat(on) - timedelta(days=ORDER_DATE_LOOKBACK_DAYS)).isoformat()
        probe = {start}
        for r in getattr(index, "records", []):
            if r.get("merchant_id") == merchant_id and r.get("effective_from") and start <= r["effective_from"] <= on:
                probe.add(r["effective_from"])
            if r.get("merchant_id") == merchant_id and r.get("effective_to") and start <= r["effective_to"] < on:
                probe.add(r["effective_to"])
        cur = index.lookup(merchant_id, on, region, channel, seller)
        seen = {cur["record"]["version"]} if cur.get("record") else set()
        for d in sorted(probe):
            alt = index.lookup(merchant_id, d, region, channel, seller)
            rec = alt.get("record")
            if rec and rec["version"] not in seen:
                seen.add(rec["version"])
                alternates.append(rec)
        if alternates and cur.get("record"):
            note = (f"the order date is missing and the policy changed in the {ORDER_DATE_LOOKBACK_DAYS} days before delivery (versions "
                    f"{', '.join(sorted(seen))}); readings under every candidate version are computed and the earliest date is used")
    found = index.lookup(merchant_id, on, region, channel, seller)
    found = dict(found)
    found["pinned"] = pinned
    found["on_date"] = on
    if note:
        found["version_note"] = note
        found["alternates"] = alternates
    return found
