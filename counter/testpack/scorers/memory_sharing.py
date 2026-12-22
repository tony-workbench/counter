"""Memory sharing: grants, read-only grants, revoke, "this time" against "from now on", forget, two users.

Each item is a list of calls to a memory service. Answer per item: {"id", "steps": [one result per call]}, each result
shaped like the expected step: {"ok": true}, {"version": n}, {"items": {key: value}, "missing": [...]}, {"removed": n},
{"then": {...}, "now": {...}}, or {"error": code}. An item is right when every expected field of every step is equal
(as JSON values: true is not 1).
Wrong yes: a wrong value given, a step that hands a caller something it should not get (an item not expected, a
different value, or success where the service had to refuse).
"""
from __future__ import annotations

from typing import Any

from .common import need, same

TASK = "memory_sharing"
ASKS = "Who may read which memory, after grants, revokes and forgets?"
WRONG_YES = "wrong values given (a caller got a value it should not have)"
ANSWER = '{"id": "...", "steps": [{"ok": true}, {"version": 1}, {"items": {"budget": "..."}, "missing": []}, {"error": "read_only"}]}'
HELD = ("items", "then", "now")


def check_item(item: dict) -> None:
    steps = item["expected"].get("steps")
    need(isinstance(steps, list) and steps and all(isinstance(s, dict) for s in steps), "expected.steps must be a list of objects")
    for s in steps:
        need(all(isinstance(s[f], dict) for f in HELD if f in s), "items, then and now must be objects")


def leaks(exp: dict, got: dict) -> bool:
    if "error" in exp and "error" not in got:
        return True
    for field in HELD:
        if field in exp:
            have = got.get(field)
            have = {} if have is None else have
            need(isinstance(have, dict), field + " must be an object")
            if any(k not in exp[field] or not same(have[k], exp[field][k]) for k in have):
                return True
    return False


def score_item(item: dict, answer: Any) -> dict:
    out = {"ok": False, "wrong_yes": 0, "chances": 1}
    if answer is None:
        return out
    exp, got = item["expected"]["steps"], answer.get("steps")
    need(isinstance(got, list) and all(isinstance(g, dict) for g in got), "steps must be a list of objects")
    if len(got) != len(exp):
        return out
    leak = any([leaks(e, g) for e, g in zip(exp, got)])
    ok = all(same(g.get(k), v) for e, g in zip(exp, got) for k, v in e.items())
    return {**out, "ok": ok, "wrong_yes": int(leak)}
