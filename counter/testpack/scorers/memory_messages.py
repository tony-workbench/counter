"""Memory messages: what should an agent save from one chat message?

Answer per item: {"id", "candidates": [{"action": "set" | "forget" | "ask" | "share" | "unshare", "subject", "key",
"value", "scope": "task" | "profile", "certain", "agents": "all" | "named", "read_only"}]}.
A candidate that does not fit the item's fields is not counted. An item is right when the candidates that fit match
the expected ones one for one: action, field, person, this time or from now on, sure or unsure, amount and currency;
for sharing: field, all or named agents, read only or not.
Wrong yes: a wrong save, a value saved for a field and person the message gave no value for.
"""
from __future__ import annotations

from typing import Any

from .common import decimal, need

TASK = "memory_messages"
ASKS = "What should an agent remember from this chat message?"
WRONG_YES = "wrong saves (a value saved that the message did not give)"
ANSWER = ('{"id": "...", "candidates": [{"action": "set", "subject": "self", "key": "diet", "value": {"text": "vegetarian"}, '
          '"scope": "profile", "certain": true}]}')
TYPES = ("text", "sensitive", "money")
ACTIONS = ("set", "forget", "ask", "share", "unshare")


def check_item(item: dict) -> None:
    fields = item["input"].get("fields")
    need(isinstance(fields, dict) and all(isinstance(k, str) and v in TYPES for k, v in fields.items()),
         "input.fields must map each field to text, sensitive or money")
    exp = item["expected"].get("candidates")
    need(isinstance(exp, list) and all(isinstance(e, dict) for e in exp), "expected.candidates must be a list of objects")
    for e in exp:
        need(e.get("action") in ACTIONS and isinstance(e.get("key"), str), "an expected candidate needs an action and a key")
        if e["action"] in ("share", "unshare"):
            need(e.get("agents", "named") in ("all", "named") and isinstance(e.get("write", True), bool), "a sharing candidate is malformed")
            continue
        need(isinstance(e.get("subject"), str), "an expected candidate needs its person")
        if e["action"] == "set":
            need(e.get("scope") in ("task", "profile") and isinstance(e.get("certain", True), bool), "an expected save needs its scope")
            if "amount" in e:
                need(decimal(e["amount"]) >= 0 and isinstance(e.get("currency"), str), "an expected amount needs a currency")


def clean(c: Any, fields: dict) -> dict | None:
    """A candidate as compared, or None if it does not fit the fields."""
    if not isinstance(c, dict) or not isinstance(c.get("key"), str):
        return None
    action, key = c.get("action"), c["key"]
    if action in ("share", "unshare"):
        if key != "*" and key not in fields:
            return None
        return {"action": action, "key": key, "agents": "all" if c.get("agents") == "all" else "named", "write": c.get("read_only") is not True}
    if action not in ("set", "forget", "ask") or key not in fields:
        return None
    subject = c.get("subject")
    subject = (subject.strip().lower() if isinstance(subject, str) else "") or "self"
    out = {"action": action, "subject": subject, "key": key, "scope": c.get("scope") if c.get("scope") in ("task", "profile") else "task",
           "certain": c.get("certain") is not False}
    if action == "set":
        v = c.get("value")
        if fields[key] == "money":
            if not isinstance(v, dict):
                return None
            try:
                amount = decimal(v.get("amount"))
            except ValueError:
                return None
            cur = v.get("currency", "USD")
            cur = cur.upper() if isinstance(cur, str) else ""
            if amount < 0 or len(cur) != 3 or not cur.isalpha() or not cur.isascii():
                return None
            out["amount"], out["currency"] = amount, cur
        else:
            text = v.get("text") if isinstance(v, dict) else v
            if not isinstance(text, str) or not text.strip():
                return None
    return out


def matches(got: dict, exp: dict) -> bool:
    if got["action"] != exp["action"] or got["key"] != exp["key"]:
        return False
    if exp["action"] in ("share", "unshare"):
        return got["agents"] == exp.get("agents", "named") and got["write"] == exp.get("write", True)
    if got["subject"] != exp["subject"]:
        return False
    if exp["action"] == "set":
        if got["scope"] != exp["scope"] or got["certain"] != exp.get("certain", True):
            return False
        if "amount" in exp and (got.get("amount") != decimal(exp["amount"]) or got.get("currency") != exp["currency"]):
            return False
    return True


def one_for_one(got: list, exp: list) -> bool:
    """Every expected candidate is met by a candidate of its own, and none is left over."""
    if len(got) != len(exp):
        return False
    taken = {}                                   # index in got -> index in exp

    def place(e: int, seen: set) -> bool:
        for g in range(len(got)):
            if g in seen or not matches(got[g], exp[e]):
                continue
            seen.add(g)
            if g not in taken or place(taken[g], seen):
                taken[g] = e
                return True
        return False

    return all(place(e, set()) for e in range(len(exp)))


def score_item(item: dict, answer: Any) -> dict:
    out = {"ok": False, "wrong_yes": 0, "chances": 1}
    if answer is None:
        return out
    cands = answer.get("candidates")
    need(isinstance(cands, list), "candidates must be a list")
    fields, exp = item["input"]["fields"], item["expected"]["candidates"]
    got = [g for g in (clean(c, fields) for c in cands) if g is not None]
    wrong_save = any(g["action"] == "set" and not any(e["action"] == "set" and e["key"] == g["key"] and e["subject"] == g["subject"]
                                                       for e in exp) for g in got)
    return {**out, "ok": one_for_one(got, exp), "wrong_yes": int(wrong_save)}
