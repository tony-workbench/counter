"""What Shop Desk keeps in one workspace: rule sets and tickets, as rows of the shared records table, and the answers
it gave, as rows of the shared results table. Nothing is shared between workspaces, and a new workspace starts empty.

A rule set is one version of the approved rules of one store on one channel. Publishing adds a version; the newest
version answers new questions, and older versions stay so that an old answer still points at the text it used.
A ticket is the owner's inbox entry for one conversation (store and thread id).
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from counter.core.kit import Context

PRODUCT, RULES, TICKET = "shopdesk", "rule_set", "ticket"
STATES = ("waiting", "owner", "closed")


def _slug(text: str) -> str:
    return "-".join(re.findall(r"[a-z0-9]+", text.lower()))


def store_key(name: str) -> str:
    """The same key for the same store name, whatever its letter case, spacing or punctuation."""
    clean = " ".join(name.split())
    return _slug(clean) or "s-" + hashlib.sha256(clean.casefold().encode("utf-8")).hexdigest()[:12]


def channel_key(channel: str) -> str:
    return _slug(channel)


def thread_key(skey: str, thread_id: str) -> str:
    return "thr_" + hashlib.sha256(f"{skey}\n{thread_id}".encode("utf-8")).hexdigest()[:24]


def todo_key(tkey: str) -> str:
    return f"shopdesk:{tkey}"


def rule_sets(ctx: Context, skey: str | None = None, channel: str | None = None) -> list[dict[str, Any]]:
    """This workspace's rule sets, by store, channel and version; `current` marks the newest version of each pair."""
    out = [{**r["body"], "rule_set_id": r["record_id"]} for r in ctx.records(RULES)]
    out = [r for r in out if (skey is None or r["store_key"] == skey) and (channel is None or r["channel"] == channel)]
    out.sort(key=lambda r: (r["store_key"], r["channel"], r["version"]))
    newest = {}
    for r in out:
        newest[(r["store_key"], r["channel"])] = r["version"]
    for r in out:
        r["current"] = newest[(r["store_key"], r["channel"])] == r["version"]
    return out


def current(ctx: Context, skey: str, channel: str) -> dict[str, Any] | None:
    return next((r for r in rule_sets(ctx, skey, channel) if r["current"]), None)


def tickets(ctx: Context, skey: str | None = None) -> list[dict[str, Any]]:
    out = [{**r["body"], "record_id": r["record_id"]} for r in ctx.records(TICKET)]
    return [t for t in out if skey is None or t["store_key"] == skey]


def ticket(ctx: Context, tkey: str) -> dict[str, Any] | None:
    return next((t for t in tickets(ctx) if t["thread_key"] == tkey), None)


def results(ctx: Context) -> list[tuple[str, dict[str, Any]]]:
    """(result_id, body) of every Shop Desk result of this workspace, oldest first."""
    rows = ctx.db.query("SELECT result_id, body_json FROM results WHERE workspace_id=? AND product=? ORDER BY checked_at, result_id",
                        (ctx.workspace_id, PRODUCT))
    return [(r["result_id"], json.loads(r["body_json"])) for r in rows]
