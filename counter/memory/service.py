"""Memory service: say it once, and each agent the user chose knows it.

One memory per workspace, owned by the user. The callers are fixed names: "user", "buyer_agent", "shop_agent" and each
tool's name. A shop's workspace uses the same calls for what a returning customer told it (`subject` is the shop's
reference for that customer); nothing passes from one workspace's memory to another's.

  POST /memory/learn     a sentence, or structured values, as one caller heard them
  POST /memory/recall    what a named agent may know about a list of topics, each value with where it came from
  POST /memory/grant     the user lets agents use topics        POST /memory/revoke   the user takes that back
  POST /memory/forget    erase a topic for every agent, with its history and anything pending
  GET  /memory/pending   values waiting for the user's yes      POST /memory/confirm  the user's yes or no
  GET  /memory/export    everything in this workspace's memory

Who decides what: a model, when one is turned on, only proposes candidates from a sentence; code checks them against
the sentence and decides what is saved, what waits and who sees it (engine.py, extract.py). With no model, fixed
patterns read the sentence. Sensitive topics (allergies, medicines, health, money limits), topics the memory does not
know and anything the user sounded unsure about are never saved without the user's yes. Text in a sentence that reads
as an instruction about the memory changes no rule and is listed in `ignored_instructions`.

The sentence itself is not kept: only the exact words that support a value are. Forget also deletes every earlier
answer of this tool that showed the topic.
"""
from __future__ import annotations

import json
from typing import Any, Callable, Iterable

from .. import PRODUCTS, SERVICES
from ..core.envelope import Evidence, Missing, Result
from ..core.kit import Conflict, Context, Endpoint, InputError, Product
from ..core.model import ModelMalformed, ModelTimeout
from ..core.money import MoneyError
from . import engine, extract
from .engine import USER

RULE_VERSION = "memory-rules-2026.12.1"
NAME = "memory"
AGENTS = ("buyer_agent", "shop_agent")
SCOPE_WORDS = {"this_time": "for this time only", "from_now_on": "from now on"}
REASONS = {"sensitive": "a sensitive topic is never saved without your yes",
           "not_sure": "it did not sound certain",
           "unknown_topic": "the memory does not know this topic, so it is treated as sensitive"}
FORGOTTEN = {"tool": NAME, "forgotten": True, "note": "this answer showed a topic the user has since forgotten; nothing was written again"}


# ------------------------------------------------------------------------------------------------ helpers
def agents(ctx: Context) -> list:
    """The fixed names a caller can have: the two agents and each tool's name."""
    return sorted({*AGENTS, *PRODUCTS, *SERVICES, *ctx.kit.products} - {USER})


def _who(ctx: Context, name: Any, what: str, user_too: bool = True) -> str:
    ok = ([USER] if user_too else []) + agents(ctx)
    if not isinstance(name, str) or name not in ok:
        raise InputError(f"{what} must be one of: " + ", ".join(ok))
    return name


def _by_user(p: dict, doing: str) -> None:
    if p.get("by") != USER:
        raise PermissionError(f"Only the user can {doing}. Send this call with by: {USER}.")


def _topic(name: Any) -> str:
    if not isinstance(name, str) or not extract.TOPIC_NAME.fullmatch(name):
        raise InputError("a topic is a short lowercase name such as " + ", ".join(extract.TOPICS))
    return name


def _topics(v: Any) -> list:
    v = [t.strip() for t in v.split(",") if t.strip()] if isinstance(v, str) else v
    if not isinstance(v, list) or not v or len(v) > engine.MAX_TOPICS:
        raise InputError(f"topics must be a list of 1 to {engine.MAX_TOPICS} topic names")
    return list(dict.fromkeys(_topic(t) for t in v))


def _names(ctx: Context, p: dict) -> list:
    v = p.get("agents") if p.get("agents") is not None else [p.get("agent")]
    if not isinstance(v, list) or not v:
        raise InputError("agents must be a list of agent names")
    return list(dict.fromkeys(_who(ctx, a, "each agent", user_too=False) for a in v))


def _task(p: dict) -> str | None:
    t = p.get("task_id")
    if t is not None and (not isinstance(t, str) or not t.strip() or len(t) > 120):
        raise InputError("task_id must be text of at most 120 characters")
    return t.strip() if t else None


def _run(fn: Callable[..., Any], *a: Any, **k: Any) -> Any:
    try:
        return fn(*a, **k)
    except engine.Refused as exc:
        if exc.code == "not_user":
            raise PermissionError(str(exc)) from None
        if exc.code == "stale_version":
            raise Conflict(str(exc)) from None
        if exc.code == "read_only":
            raise PermissionError(str(exc)) from None
        raise InputError(str(exc)) from None


def _show(value: Any) -> str:
    return value.get("display", str(value)) if isinstance(value, dict) else str(value)


def _question(c: dict, reason: str) -> str:
    said = f" You said: \"{c['words']}\"." if c.get("words") else ""
    assumed = " (currency assumed)" if c.get("currency_assumed") else ""
    return f"Save {c['topic']} as \"{_show(c['value'])}\"{assumed}, {SCOPE_WORDS[c['scope']]}?{said}"


def _evidence(item: dict, heard_by: str) -> list:
    if not item.get("words") or not item.get("words_range"):
        return []
    return [Evidence(source="user", kind="user_input", quote=item["words"], text_range=list(item["words_range"]),
                     locator={"topic": item["topic"], "heard_by": heard_by, "range_in": "the sentence as it was heard"})]


def _data(action: str, subject: str, topics: Iterable[str], **more: Any) -> dict:
    return {"action": action, "tool": NAME, "subject": subject, "topics": sorted(set(topics)), **more}


# ------------------------------------------------------------------------------------------------ POST /memory/learn
def _checked(proposed: list, text: str) -> tuple[list[dict], list[dict]]:
    """(candidates that passed the code check, each once; what was dropped and why) of what a model proposed."""
    cands, dropped = [], []
    for raw in proposed[:50]:
        c, why = extract.check(raw, text)
        if c is None:
            dropped.append({"topic": raw.get("topic") if isinstance(raw, dict) and isinstance(raw.get("topic"), str)
                            and extract.TOPIC_NAME.fullmatch(raw["topic"]) else None, "reason": why, "proposed_by": "model"})
        elif not any(x["topic"] == c["topic"] and x["value"] == c["value"] for x in cands):
            cands.append(c)
    return cands, dropped


def _from_text(ctx: Context, text: str) -> tuple[list[dict], list[dict], dict[str, Any]]:
    """(candidates, dropped, model info) for one sentence."""
    info = {"used": ctx.model is not None, "status": "off" if ctx.model is None else "ok"}
    if ctx.model is not None:
        try:
            reply = ctx.model.read(extract.TASK, extract.instructions(), text)
            proposed = reply.get("candidates") if isinstance(reply, dict) else None
            if not isinstance(proposed, list):
                raise ModelMalformed("no candidates list")
            cands, dropped = _checked(proposed, text)
            return cands, dropped, info
        except ModelTimeout:
            info["status"] = "timed_out"
        except ModelMalformed:
            info["status"] = "malformed"
        info["fell_back_to"] = "fixed patterns"
    return extract.by_patterns(text), [], info


def _from_values(p: dict) -> list:
    values = p["values"]
    if not isinstance(values, dict) or not values or len(values) > engine.MAX_TOPICS:
        raise InputError("values must be an object of topic: value")
    out = []
    for name, v in values.items():
        topic = _topic(name)
        item = v if isinstance(v, dict) and "value" in v else {"value": v}
        known = extract.TOPICS.get(topic)
        scope = item.get("scope") or p.get("scope") or ("from_now_on" if known is None or known["lasting"] else "this_time")
        if scope not in engine.SCOPES:
            raise InputError("scope must be this_time or from_now_on")
        words = item.get("words") or ""
        if not isinstance(words, str) or len(words) > 500:
            raise InputError("words must be text of at most 500 characters")
        cand = {"topic": topic, "scope": scope, "certain": item.get("certain") is not False, "words": words, "words_range": None, "by": "values"}
        if known and known["kind"] == "money":
            try:
                money, assumed = extract.money_value(item["value"])
            except (MoneyError, KeyError, TypeError, ValueError):
                raise InputError(f"{topic} must be an amount such as \"$50\" or {{amount, currency}}") from None
            cand.update(value=money.to_json(), currency_assumed=assumed)
        else:
            if not isinstance(item["value"], str) or not item["value"].strip() or len(item["value"]) > 2000:
                raise InputError(f"{topic} must be text")
            cand["value"] = item["value"].strip()
        out.append(cand)
    return out


def _heard(ctx: Context, p: dict[str, Any]) -> tuple[list[dict], list[dict], dict[str, Any], list]:
    """(candidates, dropped, model info, ignored instructions) of the sentence and the values in the request. The
    sentence is taken out of the request here; a short note takes its place."""
    text, cands, dropped, ignored = p.get("text"), [], [], []
    info = {"used": False, "status": "off"}
    if text in (None, "") and p.get("values") in (None, "", {}):
        raise InputError("send text (one sentence) or values (topic: value)")
    if text not in (None, ""):
        if isinstance(text, dict):
            raise InputError("the sentence of this request was not kept; send it again")
        if not isinstance(text, str) or len(text) > extract.MAX_TEXT:
            raise InputError(f"text must be at most {extract.MAX_TEXT} characters")
        p["text"] = {"stored": False, "note": "the sentence is not kept; only the words that support a value are"}
        cands, dropped, info = _from_text(ctx, text)
        ignored = extract.ignored(text)
    if p.get("values") not in (None, "", {}):
        cands += _from_values(p)
    return cands, dropped, info, ignored


def _wait_for_yes(ctx: Context, c: dict[str, Any], reason: str, heard: tuple[str, str, str | None], waiting: list[dict],
                  missing: list[Missing]) -> None:
    """Put one value aside until the user says yes, and ask. `heard` is (heard by, subject, task)."""
    heard_by, subject, task = heard
    w = _run(engine.add_pending, ctx, heard_by, subject, c, reason, task)
    q = _question(c, reason)
    waiting.append({"pending_id": w["pending_id"], "topic": c["topic"], "value": c["value"], "scope": c["scope"],
                    "reason": reason, "why": REASONS[reason], "question": q, "words": c["words"]})
    missing.append(Missing(f"pending:{w['pending_id']}", REASONS[reason], ask=q, blocking=False))
    ctx.todo(f"memory:{w['pending_id']}", "Memory is waiting for your yes", f"A value for {c['topic']} was heard by {heard_by}.",
             "Answer", "/memory/pending")


def _save_now(ctx: Context, c: dict[str, Any], heard: tuple[str, str, str | None], saved: list[dict], not_saved: list[dict]) -> bool:
    """Save one plain value. False when the memory refused it. `heard` is (heard by, subject, task)."""
    heard_by, subject, task = heard
    try:
        w = engine.remember(ctx, heard_by, subject, c["topic"], c["value"], scope=c["scope"], task_id=task,
                            source="user_said", words=c["words"], words_range=c["words_range"])
    except engine.Refused as exc:
        not_saved.append({"topic": c["topic"], "reason": exc.code})
        return False
    saved.append({"topic": c["topic"], "value": c["value"], "scope": c["scope"], "version": w["version"], "heard_by": heard_by,
                  "kept_in": w["in"], "words": c["words"]})
    return True


def learn(ctx: Context, p: dict[str, Any]) -> Result:
    """What one caller heard. Plain, known, non-sensitive values are saved; the rest waits for the user's yes."""
    heard_by, subject, task = _who(ctx, p["heard_by"], "heard_by"), engine.norm(p.get("subject")), _task(p)
    cands, dropped, info, ignored = _heard(ctx, p)
    saved, waiting, needs_task, not_saved, evidence, missing = [], [], [], [], [], []
    for c in cands:
        known = extract.TOPICS.get(c["topic"])
        if c["scope"] == "this_time" and not task:
            # Without a task there is nothing for "this time" to belong to; say so instead of losing it.
            needs_task.append({"topic": c["topic"], "scope": c["scope"]})
            continue
        reason = "not_sure" if not c["certain"] else "unknown_topic" if known is None else "sensitive" if known["sensitive"] else ""
        if reason:
            _wait_for_yes(ctx, c, reason, (heard_by, subject, task), waiting, missing)
        elif not _save_now(ctx, c, (heard_by, subject, task), saved, not_saved):
            continue
        evidence += _evidence(c, heard_by)
    if needs_task:
        missing.append(Missing("task_id", "a value meant for this time only needs the task it belongs to",
                               ask="Which purchase or task is this for?"))
    if not cands:
        missing.append(Missing("text", "no topic was recognised in this", ask="Which topic is this about, and what should be remembered?",
                               blocking=False))
    status = "needs_input" if needs_task or not cands else "to_confirm" if waiting else "ok"
    return Result(NAME, status, _data("learn", subject, [c["topic"] for c in cands], heard_by=heard_by, task_id=task,
                                      saved=saved, pending=waiting, needs_task_id=needs_task, not_saved=not_saved, dropped=dropped,
                                      ignored_instructions=ignored, model=info, sentence_stored=False),
                  RULE_VERSION, evidence=evidence, missing=missing)


# ------------------------------------------------------------------------------------------------ POST /memory/recall
def recall(ctx: Context, p: dict[str, Any]) -> Result:
    agent, subject, task = _who(ctx, p["agent"], "agent"), engine.norm(p.get("subject")), _task(p)
    topics = _topics(p["topics"])
    got = _run(engine.recall, ctx, agent, subject, topics, task)
    items, evidence = [], []
    for i in got["items"]:
        items.append({**{k: i[k] for k in ("topic", "value", "version", "scope", "task_id", "source", "words", "heard_by", "heard_at", "shared")},
                      "from": f"the user told {i['heard_by']}" if i["heard_by"] != USER else "the user said so directly"})
        evidence += _evidence(i, i["heard_by"])
    missing = [Missing(t, "nothing is saved for this topic, or the user has not shared it with this agent",
                       ask=f"Ask the user about {t}", blocking=False) for t in got["missing"]]
    return Result(NAME, "needs_input" if missing else "ok",
                  _data("recall", subject, topics, agent=agent, task_id=task, items=items, missing=got["missing"]),
                  RULE_VERSION, evidence=evidence, missing=missing)


# ------------------------------------------------------------------------------------------------ grant, revoke
def grant(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    _by_user(p, "share their memory")
    names, topics, write = _names(ctx, p), _topics(p["topics"]), p.get("write", True)
    if not isinstance(write, bool):
        raise InputError("write must be true or false")
    for a in names:
        _run(engine.grant, ctx, USER, a, topics, write)
    return {"tool": NAME, "granted": {"agents": names, "topics": topics, "access": "write" if write else "read"}, "grants": engine.grants(ctx)}


def revoke(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    _by_user(p, "stop sharing their memory")
    names = _names(ctx, p)
    topics = _topics(p["topics"]) if p.get("topics") not in (None, "", []) else None
    done = [_run(engine.revoke, ctx, USER, a, topics) for a in names]
    return {"tool": NAME, "revoked": [{"agent": d["agent"], "topics": d["topics"]} for d in done],
            "asked": topics or "every topic", "grants": engine.grants(ctx),
            "note": "the values stay in the user's memory; these agents no longer get them"}


# ------------------------------------------------------------------------------------------------ forget
def _about(data: dict, subject: str, topic: str) -> bool:
    subjects = data.get("subjects") if isinstance(data.get("subjects"), list) else [data.get("subject")]
    return data.get("tool") == NAME and subject in subjects and topic in (data.get("topics") or [])


def forget(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    """Erase a topic for every agent, with its history, anything pending, and every earlier answer that showed it."""
    _by_user(p, "forget for every agent")
    subject, topic, ws = engine.norm(p.get("subject")), _topic(p["topic"]), ctx.workspace_id
    out = _run(engine.forget, ctx, USER, subject, topic)
    answers = [r["result_id"] for r in ctx.db.query("SELECT result_id, body_json FROM results WHERE workspace_id=? AND product=?", (ws, NAME))
               if _about(json.loads(r["body_json"]).get("data") or {}, subject, topic)]
    with ctx.db.tx() as c:
        # A stored reply to an earlier request would be replayed to a late retry: replace it, so the retry gets a note
        # and writes nothing.
        for r in ctx.db.query("SELECT idem_key, response_json FROM idempotency WHERE workspace_id=?", (ws,)):
            body = json.loads(r["response_json"])
            data = (body.get("data") if isinstance(body.get("data"), dict) else body) if isinstance(body, dict) else {}
            if _about(data, subject, topic) or any(a in r["response_json"] for a in answers):
                c.execute("UPDATE idempotency SET response_json=? WHERE workspace_id=? AND idem_key=?", (json.dumps(FORGOTTEN), ws, r["idem_key"]))
        for rid in out["record_ids"]:
            c.execute("DELETE FROM todos WHERE workspace_id=? AND dedup_key=?", (ws, f"memory:{rid}"))
    ctx.kit.lifecycle.purge_items(ws, result_ids=answers, record_ids=out["record_ids"])
    return {"tool": NAME, "forgotten": {"subject": subject, "topic": topic}, "values_removed": out["removed"],
            "pending_dropped": out["pending_dropped"], "answers_deleted": len(answers),
            "note": "erased for every agent; a copy an agent kept outside this memory is not reached"}


# ------------------------------------------------------------------------------------------------ pending, confirm, export
def pending_list(ctx: Context, p: dict[str, Any] | None = None) -> dict[str, Any]:
    rows = [{"pending_id": w["pending_id"], "topic": w["topic"], "subject": w["subject"], "value": w["value"], "scope": w["scope"],
             "task_id": w["task_id"], "heard_by": w["heard_by"], "reason": w["reason"], "why": REASONS.get(w["reason"], ""),
             "words": w["words"], "question": _question(w, w["reason"])} for w in engine.pending(ctx)]
    return {"tool": NAME, "subjects": sorted({r["subject"] for r in rows}), "topics": sorted({r["topic"] for r in rows}),
            "pending": rows, "count": len(rows)}


def confirm(ctx: Context, p: dict[str, Any]) -> dict[str, Any]:
    _by_user(p, "answer for their memory")
    yes = p["yes"]
    if not isinstance(yes, bool) or not isinstance(p["pending_id"], str):
        raise InputError("send pending_id and yes: true or false")
    out = _run(engine.confirm, ctx, USER, p["pending_id"], yes)
    if out is None:
        raise PermissionError("nothing with this id is waiting in this workspace")
    with ctx.db.tx() as c:
        c.execute("DELETE FROM todos WHERE workspace_id=? AND dedup_key=?", (ctx.workspace_id, f"memory:{p['pending_id']}"))
    keep = {k: out[k] for k in ("value", "scope", "version", "heard_by", "words") if k in out}
    return {"tool": NAME, "subject": out["subject"], "topics": [out["topic"]], "pending_id": out["pending_id"], "saved": out["saved"],
            "topic": out["topic"], **keep, **({"kept_in": out["in"]} if out["saved"] else {})}


def export(ctx: Context, p: dict[str, Any] | None = None) -> dict[str, Any]:
    out = engine.export(ctx)
    everything = out["values"] + out["pending"]
    return {"tool": NAME, "subjects": sorted({v["subject"] for v in everything}), "topics": sorted({v["topic"] for v in everything}),
            **out, "agents": agents(ctx),
            "known_topics": {name: {"kind": t["kind"], "needs_your_yes": t["sensitive"]} for name, t in extract.TOPICS.items()},
            "format": "counter-memory/1"}


def _ep(method: str, path: str, handler: Callable[..., Any], purpose: str, doc: str, required: tuple[str, ...] = (),
        result: bool = False) -> Endpoint:
    return Endpoint(method, path, handler, purpose, required=required, returns_result=result, public_doc=doc)


PRODUCT = Product(
    name=NAME, title="Memory", rule_version=RULE_VERSION, keeps_sent_words=False,
    endpoints=[
        _ep("POST", "/memory/learn", learn, "learn_memory", "What one caller heard: a sentence or topic values. Sensitive or unsure values wait for a yes",
            ("heard_by",), True),
        _ep("POST", "/memory/recall", recall, "recall_memory", "What a named agent may know about a list of topics, each with where it came from",
            ("agent", "topics"), True),
        _ep("POST", "/memory/grant", grant, "grant_memory", "The user lets agents read (and write) topics", ("by", "topics")),
        _ep("POST", "/memory/revoke", revoke, "revoke_memory", "The user stops sharing topics with agents", ("by",)),
        _ep("POST", "/memory/forget", forget, "forget_memory", "Erase a topic for every agent, with its history and anything pending", ("by", "topic")),
        _ep("GET", "/memory/pending", pending_list, "list_pending_memory", "Values waiting for the user's yes"),
        _ep("POST", "/memory/confirm", confirm, "confirm_memory", "The user's yes or no to a waiting value", ("by", "pending_id", "yes")),
        _ep("GET", "/memory/export", export, "export_memory", "Everything in this workspace's memory: values, history, grants and what waits"),
    ],
)
