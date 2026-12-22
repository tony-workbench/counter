"""The rules of the memory: where a value lives, who may read it, which version comes back, and what forget erases.

One memory per workspace, owned by the user. A caller is "user" or the fixed name of an agent. A value lives in one of
two places:
- the user's own memory, read by the user and by the agents the user granted that topic; or
- the private notes of the agent that heard it, when the user has not granted that agent the topic. Nobody else reads them.

Rules, all code:
- Only the user grants and revokes. A grant names one agent and one topic and says whether the agent may also write.
  An agent that is not named for a topic gets nothing of the user's memory for it.
- A value has a topic, the user's own words, who heard it, a version and a scope. "from_now_on" is one lasting slot per
  topic. "this_time" stays with the agent and the task that heard it, even inside the user's memory: no other agent
  and no other task gets it back.
- Recall returns the newest "this_time" value of this agent and task if there is one, otherwise the newest lasting
  value, otherwise nothing.
- An agent with a read-only grant cannot change a lasting value; it may still keep its own "this_time" values.
- A value waiting for the user's yes (pending) is not a value: nothing returns it until the user says yes.
- Forget erases a topic for every agent: each slot with all its versions, and anything pending for it.

Storage is the workspace's own rows in the shared `records` table, reached through the call's Context, so nothing can
pass from one workspace's memory to another's.
"""
from __future__ import annotations

import json
import sqlite3
from typing import Any

from ..core.ids import now_iso
from ..core.kit import Context

USER = "user"
SCOPES = ("this_time", "from_now_on")
SOURCES = ("user_said", "user_confirmed", "agent")
MAX_VALUE = 8000      # characters of one saved value, as JSON
MAX_TOPICS = 100      # topics in one recall, grant or revoke
MAX_VERSIONS = 50     # versions kept per slot; older ones are dropped


class Refused(Exception):
    """A refused call. `code` is short and stable: not_user, read_only, stale_version, bad_request."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def norm(subject: Any) -> str:
    """Who a value is about: "self" for the user, or a short reference (a shop's returning customer)."""
    return str(subject or "self").strip().lower()[:80] or "self"


def _few(topics: Any) -> list:
    if not isinstance(topics, (list, tuple)) or not topics or not all(isinstance(t, str) and t for t in topics):
        raise Refused("bad_request", "name at least one topic")
    if len(topics) > MAX_TOPICS:
        raise Refused("bad_request", f"name at most {MAX_TOPICS} topics at a time")
    return list(dict.fromkeys(topics))


def _delete(conn: sqlite3.Connection, ctx: Context, record_id: str) -> None:
    conn.execute("DELETE FROM records WHERE record_id=? AND workspace_id=? AND product=?", (record_id, ctx.workspace_id, ctx.product.name))


# ------------------------------------------------------------------------------------------------ sharing
def access(ctx: Context, agent: str, topic: str) -> str | None:
    """None, "read" or "write": what the user let this agent do with this topic."""
    for r in ctx.records("grant"):
        if r["body"]["agent"] == agent and r["body"]["topic"] == topic:
            return "write" if r["body"]["write"] else "read"
    return None


def place(ctx: Context, caller: str, topic: str, write: bool = False, scope: str = "from_now_on") -> str:
    """Whose memory this caller's value for this topic lives in: "user" or the agent's own name."""
    if caller == USER:
        return USER
    a = access(ctx, caller, topic)
    if a is None:
        return caller
    # A read-only agent may still keep its own "this_time" values: nobody else ever gets them.
    if write and a != "write" and scope != "this_time":
        raise Refused("read_only", f"the user shared {topic} with this agent to read only")
    return USER


def grant(ctx: Context, by: str, agent: str, topics: Any, write: bool = True) -> dict:
    """The user lets one agent use these topics. Only the user may call this."""
    if by != USER:
        raise Refused("not_user", "only the user can share their memory")
    if not isinstance(agent, str) or not agent or agent == USER:
        raise Refused("bad_request", "name an agent")
    topics = _few(topics)
    with ctx.db.tx() as c:
        for t in topics:
            ctx.save_record(c, "grant", {"agent": agent, "topic": t, "write": bool(write), "at": now_iso()}, f"{agent}|{t}")
    return {"agent": agent, "topics": topics, "write": bool(write)}


def revoke(ctx: Context, by: str, agent: str, topics: Any = None) -> dict:
    """Stop sharing topics (every topic when None) with an agent. Values stay in the user's memory."""
    if by != USER:
        raise Refused("not_user", "only the user can stop sharing")
    if not isinstance(agent, str) or not agent:
        raise Refused("bad_request", "name an agent")
    topics = None if topics is None else _few(topics)
    gone = []
    with ctx.db.tx() as c:
        for r in ctx.records("grant"):
            if r["body"]["agent"] == agent and (topics is None or r["body"]["topic"] in topics):
                _delete(c, ctx, r["record_id"])
                gone.append(r["body"]["topic"])
    return {"agent": agent, "topics": sorted(gone), "asked": topics or "every topic"}


def grants(ctx: Context) -> list:
    return sorted(({"agent": r["body"]["agent"], "topic": r["body"]["topic"], "access": "write" if r["body"]["write"] else "read"}
                   for r in ctx.records("grant")), key=lambda g: (g["agent"], g["topic"]))


# ------------------------------------------------------------------------------------------------ slots
def _slot_key(space: str, subject: str, topic: str, scope: str, agent: str | None, task: str | None) -> str:
    return json.dumps([space, subject, topic, scope, agent, task])


def _slots(ctx: Context, subject: str, topic: str, space: str | None = None) -> list:
    return [r for r in ctx.records("slot") if r["body"]["subject"] == subject and r["body"]["topic"] == topic
            and (space is None or r["body"]["space"] == space)]


def _live(slot_body: dict) -> dict | None:
    return slot_body["versions"][-1] if slot_body["versions"] else None


def remember(ctx: Context, caller: str, subject: Any, topic: str, value: Any, scope: str = "from_now_on", task_id: str | None = None,
             source: str = "agent", words: str = "", words_range: list[int] | None = None, expected_version: int | None = None) -> dict:
    """Save one version of a value as `caller` heard it. Returns where it went and its version."""
    if scope not in SCOPES:
        raise Refused("bad_request", "scope must be this_time or from_now_on")
    if scope == "this_time" and not task_id:
        raise Refused("bad_request", "a this_time value needs task_id")
    if source not in SOURCES:
        raise Refused("bad_request", "source must be one of " + ", ".join(SOURCES))
    if value is None or value == "":
        raise Refused("bad_request", "value is required; use forget to remove")
    if len(json.dumps(value)) > MAX_VALUE:
        raise Refused("bad_request", f"a value is at most {MAX_VALUE} characters")
    if not isinstance(caller, str) or not caller or not isinstance(topic, str) or not topic:
        raise Refused("bad_request", "name who heard it and the topic")
    subject = norm(subject)
    with ctx.db.tx() as c:
        space = place(ctx, caller, topic, write=True, scope=scope)
        agent, task = (caller, str(task_id)) if scope == "this_time" else (None, None)
        key = _slot_key(space, subject, topic, scope, agent, task)
        old = next((r for r in ctx.records("slot") if r["dedup_key"] == key), None)
        body = old["body"] if old else {"space": space, "subject": subject, "topic": topic, "scope": scope, "agent": agent,
                                       "task_id": task, "versions": []}
        current = body["versions"][-1]["version"] if body["versions"] else 0
        if expected_version is not None and expected_version != current:
            raise Refused("stale_version", f"expected version {expected_version}, current is {current}")
        version = {"version": current + 1, "value": value, "words": words or "", "words_range": words_range, "source": source,
                   "heard_by": caller, "at": now_iso()}
        body["versions"] = (body["versions"] + [version])[-MAX_VERSIONS:]
        ctx.save_record(c, "slot", body, key)
    return {"topic": topic, "subject": subject, "scope": scope, "version": version["version"], "shared": space == USER and caller != USER,
            "in": "your memory" if space == USER else f"{caller}'s own notes", "heard_by": caller}


def _pick(ctx: Context, caller: str, subject: str, topic: str, task_id: str | None) -> dict | None:
    """The one rule: this agent's value for this task if there is one, otherwise the lasting value, otherwise nothing."""
    space = place(ctx, caller, topic)
    rows = _slots(ctx, subject, topic, space)
    if task_id:
        for r in rows:
            b = r["body"]
            if b["scope"] == "this_time" and b["agent"] == caller and b["task_id"] == str(task_id) and _live(b):
                return {"slot": b, "space": space}
    for r in rows:
        if r["body"]["scope"] == "from_now_on" and _live(r["body"]):
            return {"slot": r["body"], "space": space}
    return None


def recall(ctx: Context, caller: str, subject: Any, topics: Any, task_id: str | None = None) -> dict:
    """What `caller` may know about these topics now. A topic with nothing saved and a topic that is not shared with the
    caller look the same: both are `missing`."""
    subject, topics = norm(subject), _few(topics)
    items, missing = [], []
    for t in topics:
        hit = _pick(ctx, caller, subject, t, task_id)
        if hit is None:
            missing.append(t)
            continue
        b, v = hit["slot"], _live(hit["slot"])
        items.append({"topic": t, "subject": subject, "value": v["value"], "version": v["version"], "scope": b["scope"],
                      "task_id": b["task_id"], "source": v["source"], "words": v["words"], "words_range": v["words_range"],
                      "heard_by": v["heard_by"], "heard_at": v["at"], "shared": hit["space"] == USER and caller != USER})
    return {"items": items, "missing": missing}


# ------------------------------------------------------------------------------------------------ pending
def add_pending(ctx: Context, caller: str, subject: Any, cand: dict, reason: str, task_id: str | None = None) -> dict:
    """Keep a value aside until the user says yes. It is not a value yet: recall never returns it."""
    body = {"heard_by": caller, "subject": norm(subject), "topic": cand["topic"], "value": cand["value"], "scope": cand["scope"],
            "task_id": str(task_id) if task_id else None, "words": cand.get("words") or "", "words_range": cand.get("words_range"),
            "reason": reason, "at": now_iso()}
    with ctx.db.tx() as c:
        pid, _ = ctx.save_record(c, "pending", body)
    return {"pending_id": pid, **body}


def pending(ctx: Context) -> list:
    return [{"pending_id": r["record_id"], **r["body"]} for r in ctx.records("pending")]


def confirm(ctx: Context, by: str, pending_id: str, yes: bool) -> dict | None:
    """The user's answer. Yes saves the value as the agent that heard it; no drops it. Either way it leaves the queue.
    None when nothing with this id is waiting in this workspace."""
    if by != USER:
        raise Refused("not_user", "only the user can answer for their memory")
    with ctx.db.tx() as c:          # two answers at the same moment: the second finds nothing waiting
        row = next((r for r in ctx.records("pending") if r["record_id"] == pending_id), None)
        if row is None:
            return None
        b = row["body"]
        if not yes:
            _delete(c, ctx, pending_id)
            return {"pending_id": pending_id, "saved": False, "topic": b["topic"], "subject": b["subject"]}
        w = remember(ctx, b["heard_by"], b["subject"], b["topic"], b["value"], scope=b["scope"], task_id=b["task_id"],
                     source="user_confirmed", words=b["words"], words_range=b["words_range"])
        _delete(c, ctx, pending_id)   # only once it is saved
        return {"pending_id": pending_id, "saved": True, "value": b["value"], "words": b["words"], **w}


# ------------------------------------------------------------------------------------------------ forget, export
def forget(ctx: Context, by: str, subject: Any, topic: str) -> dict:
    """Erase a topic for every agent: the user's value, every agent's own notes and "this_time" values, every version of
    each, and anything waiting for a yes."""
    if by != USER:
        raise Refused("not_user", "only the user can forget for every agent")
    subject = norm(subject)
    gone, waiting, live = [], [], 0
    with ctx.db.tx() as c:
        for r in _slots(ctx, subject, topic):
            live += 1 if _live(r["body"]) else 0
            _delete(c, ctx, r["record_id"])
            gone.append(r["record_id"])
        for r in ctx.records("pending"):
            if r["body"]["subject"] == subject and r["body"]["topic"] == topic:
                _delete(c, ctx, r["record_id"])
                waiting.append(r["record_id"])
    return {"topic": topic, "subject": subject, "removed": live, "pending_dropped": len(waiting), "record_ids": gone + waiting}


def export(ctx: Context) -> dict:
    """Everything in this workspace's memory, for the user: every value with its history, who may read what, and what waits."""
    values = []
    for r in ctx.records("slot"):
        b, v = r["body"], _live(r["body"])
        if v is None:
            continue
        values.append({"topic": b["topic"], "subject": b["subject"], "scope": b["scope"], "task_id": b["task_id"],
                       "kept_in": "your memory" if b["space"] == USER else f"{b['space']}'s own notes",
                       "only_for": b["agent"], "value": v["value"], "version": v["version"], "words": v["words"],
                       "heard_by": v["heard_by"], "heard_at": v["at"], "source": v["source"],
                       "history": [{k: x[k] for k in ("version", "value", "words", "heard_by", "at", "source")} for x in b["versions"]]})
    values.sort(key=lambda x: (x["subject"], x["topic"], x["scope"], x["kept_in"], str(x["only_for"]), str(x["task_id"])))
    return {"values": values, "grants": grants(ctx), "pending": pending(ctx)}
