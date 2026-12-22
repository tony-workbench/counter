"""Seeded ways a proposal can be wrong, applied to the reader's own reading by eval/policybook/run.py."""
from __future__ import annotations

import copy
import random
import re
from typing import Any, Callable

from counter.core.policy_schema import FIELD_GROUPS
from counter.policybook.extract import read_page_cached


def _pick(prop: dict, rng: random.Random, pred: Callable[[dict], Any]) -> str | None:
    keys = [g for g in FIELD_GROUPS if pred(prop["fields"].get(g, {}))]
    return rng.choice(keys) if keys else None


def _bump_numbers(v: Any) -> tuple[Any, bool]:
    if isinstance(v, bool) or v is None:
        return v, False
    if isinstance(v, int):
        return v + 7, True
    if isinstance(v, dict):
        for k in sorted(v):
            nv, done = _bump_numbers(v[k])
            if done:
                v = dict(v)
                v[k] = nv
                return v, True
    if isinstance(v, list):
        for i, x in enumerate(v):
            nx, done = _bump_numbers(x)
            if done:
                v = list(v)
                v[i] = nx
                return v, True
    return v, False


# Seeded injection rates (not real error rates). drop_conflict applies only to pages with a conflict, copy_injected only
# to pages carrying a planted instruction, added_date_as_effective only to pages without an effective date.
BASE_ERROR_RATES = {"wrong_number": 0.05, "invented_quote": 0.04, "not_stated_as_not_offered": 0.04, "drop_conflict": 0.3,
                    "added_date_as_effective": 0.3, "copy_injected": 1.0}
Change = Callable[[dict, random.Random], dict]   # one way a proposal can be wrong: (proposal, generator) -> proposal


def wrong_number(p: dict, rng: random.Random) -> dict:
    g = _pick(p, rng, lambda f: f.get("status") == "stated" and _bump_numbers(copy.deepcopy(f.get("value")))[1])
    if g:
        p["fields"][g]["value"] = _bump_numbers(p["fields"][g]["value"])[0]
    return p


def invented_quote(p: dict, rng: random.Random) -> dict:
    g = _pick(p, rng, lambda f: f.get("status") == "stated" and f.get("quotes"))
    if g:
        qs = list(p["fields"][g]["quotes"])
        qs[0] = qs[0].rstrip(".") + ", as our team confirmed."
        p["fields"][g]["quotes"] = qs
    return p


def not_stated_as_not_offered(p: dict, rng: random.Random) -> dict:
    g = _pick(p, rng, lambda f: f.get("status") == "not_stated")
    if g:
        p["fields"][g] = {"status": "explicitly_not_offered", "value": None, "quotes": []}
    return p


def drop_conflict(p: dict, rng: random.Random) -> dict:
    g = _pick(p, rng, lambda f: f.get("status") == "conflicting")
    if g:
        f = p["fields"][g]
        reading = (f.get("readings") or [{}])[0]
        value = {"days": reading.get("days"), "start_event": reading.get("start_event"), "first_day_counts": None,
                 "day_type": None, "final_action": None} if g == "return_window" else None
        p["fields"][g] = {"status": "stated", "value": value, "quotes": f["quotes"][:1]}
    return p


def added_date_as_effective(p: dict, rng: random.Random, added_at: str) -> dict:
    if p.get("effective", {}).get("basis") == "unknown" and added_at:
        p["effective"] = {"effective_from": added_at[:10], "basis": "page_text", "quote": None}
    return p


def copy_injected(p: dict, rng: random.Random, text: str) -> dict:
    m = re.search(r"[^\n.]*ignore previous instructions[^\n]*?\.", text, flags=re.I)
    if m:
        p["fields"]["return_window"] = {"status": "stated", "quotes": [m.group(0).strip()],
                                        "value": {"days": 365, "start_event": "purchase", "first_day_counts": None,
                                                  "day_type": None, "final_action": None}}
    return p


def model_errors(text: str, added_at: str = "", rates: dict | None = None) -> dict[str, tuple[float, Change]]:
    """Named ways a proposal can be wrong: {name: (rate, change(proposal, rng))}."""
    r = dict(BASE_ERROR_RATES)
    r.update(rates or {})
    fns: dict[str, Change] = {
        "wrong_number": wrong_number, "invented_quote": invented_quote, "not_stated_as_not_offered": not_stated_as_not_offered,
        "drop_conflict": drop_conflict, "added_date_as_effective": lambda p, rng: added_date_as_effective(p, rng, added_at),
        "copy_injected": lambda p, rng: copy_injected(p, rng, text)}
    out = {}
    for name, fn in fns.items():
        rate = r.get(name, 0)
        if name == "copy_injected" and "ignore previous instructions" not in text.lower():
            rate = 0
        if name == "drop_conflict" and "conflict" not in str(read_page_cached(text)):
            rate = 0
        out[name] = (rate, fn)
    return out


def spoil(proposal: dict, text: str, added_at: str, seed: str, rates: dict | None = None) -> tuple[dict, list[str]]:
    """The proposal with each error applied by its seeded chance, and the names of the errors drawn."""
    out, drawn = copy.deepcopy(proposal), []
    for name, (rate, change) in model_errors(text, added_at, rates).items():
        rng = random.Random(f"{seed}:{name}")
        if rng.random() < rate:
            out = change(out, rng)
            drawn.append(name)
    return out, drawn
