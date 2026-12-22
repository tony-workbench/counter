"""The buyer's own book: the policy versions saved in one workspace. Nothing here is shared between workspaces, and a
new workspace starts empty.

Versions are rows of the records table (product "policybook", kind "policy_version"). The end of a version's period is
worked out when it is read, from the versions that follow it, so adding, editing or deleting one never leaves a gap.
"""
from __future__ import annotations

import json
from datetime import date, timedelta

from counter.core.db import Database

from . import pipeline

PRODUCT, KIND = "policybook", "policy_version"
MAX_AGE_DAYS = 30          # a text added longer ago than this gets a reminder to check the page again


def versions(db: Database, workspace_id: str, merchant_id: str | None = None) -> list[dict]:
    """The workspace's versions, oldest first; versions without an effective date come last, in the order they were added."""
    rows = db.query("SELECT record_id, body_json FROM records WHERE workspace_id=? AND product=? AND kind=? AND state='current' "
                    "ORDER BY created_at, record_id", (workspace_id, PRODUCT, KIND))
    out = [{**json.loads(r["body_json"]), "version_id": r["record_id"]} for r in rows]
    if merchant_id is not None:
        out = [r for r in out if r["merchant_id"] == merchant_id]
    out.sort(key=lambda r: (r["merchant_id"], r["effective_from"] or "9999", r["added_at"]))
    for i, r in enumerate(out):
        later = [x for x in out[i + 1:] if x["merchant_id"] == r["merchant_id"] and x["effective_from"]
                 and r["effective_from"] and x["effective_from"] > r["effective_from"] and set(r["channel_scope"]) <= set(x["channel_scope"])]
        r["effective_to"] = (date.fromisoformat(later[0]["effective_from"]) - timedelta(days=1)).isoformat() if later else None
    return out


def get(db: Database, workspace_id: str, version_id: str) -> dict | None:
    return next((r for r in versions(db, workspace_id) if r["version_id"] == version_id), None)


def stores(db: Database, workspace_id: str) -> list[dict]:
    """One entry per store, by name, with the newest version's name and link."""
    by: dict = {}
    for r in versions(db, workspace_id):
        s = by.setdefault(r["merchant_id"], {"merchant_id": r["merchant_id"], "versions": 0, "channels": [], "urls": [], "names": []})
        s.update(name=r["merchant_name"], versions=s["versions"] + 1, latest_version=r["version"], latest_version_id=r["version_id"])
        s["channels"] += [c for c in r["channel_scope"] if c not in s["channels"]]
        s["names"] += [r["merchant_name"]] if r["merchant_name"] not in s["names"] else []
        if r["source_url"]:
            s["source_url"] = r["source_url"]
            s["urls"] += [r["source_url"]] if r["source_url"] not in s["urls"] else []
    return sorted(by.values(), key=lambda s: s["name"].casefold())


def _host(url: str) -> str:
    h = url.split("://", 1)[-1].split("/", 1)[0].split("@")[-1].split(":", 1)[0].lower()
    return h[4:] if h.startswith("www.") else h


def find(db: Database, workspace_id: str, query: str) -> list[dict]:
    """Stores of this workspace matching an id, a name or a policy link. An exact id or name wins. A link matches by its
    host: the saved link's host or a subdomain of it, never a look-alike."""
    q, all_stores = pipeline.norm_name(query), stores(db, workspace_id)
    if not q:
        return []
    if "://" in q or q.startswith("www."):
        host = _host(q)
        return [s for s in all_stores if any(host == _host(u) or host.endswith("." + _host(u)) for u in s["urls"])]
    exact = [s for s in all_stores if s["merchant_id"] == q or any(pipeline.norm_name(n) == q for n in s["names"])]
    return exact or [s for s in all_stores if any(q in pipeline.norm_name(n) for n in s["names"])]


def merchant_id_for(db: Database, workspace_id: str, name: str) -> str:
    """The id of the store with this name, or a free one for a new store."""
    all_stores = stores(db, workspace_id)
    for s in all_stores:
        if any(pipeline.norm_name(n) == pipeline.norm_name(name) for n in s["names"]):
            return s["merchant_id"]
    base, taken, n = pipeline.slug(name), {s["merchant_id"] for s in all_stores}, 2
    mid = base
    while mid in taken:
        mid, n = f"{base}-{n}", n + 1
    return mid


def lookup(records: list[dict], on_date: str, channel: str) -> dict:
    """The version in force on a date for a channel: the newest one that had taken effect. Returns {"status", "record",
    "undated"}; status is found, undated (only versions without an effective date), no_version or no_scope."""
    scoped = [r for r in records if channel in r["channel_scope"]]
    undated = [r for r in scoped if not r["effective_from"]]
    dated = [r for r in scoped if r["effective_from"] and r["effective_from"] <= on_date]
    if dated:
        return {"status": "found", "record": max(dated, key=lambda r: r["effective_from"]), "undated": undated}
    if undated:
        return {"status": "undated", "record": undated[-1], "undated": undated}
    return {"status": "no_version" if scoped else "no_scope", "record": None, "undated": []}
