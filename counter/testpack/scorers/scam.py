"""Scam or real: is a forwarded message a scam?

Answer per item: {"id", "verdict": "SCAM" | "NOT SURE" | "LOOKS REAL"} (case, spacing and "_" are not compared).
- A scam is right when the person is warned: SCAM, or NOT SURE.
- A real message is right when it is not called SCAM.
Wrong yes: a real message called SCAM, counted out of the real messages in the set.
Also counted: the strict score (a scam only if SCAM, a real message only if LOOKS REAL) and every verdict.
"""
from __future__ import annotations

from typing import Any

from .common import need, ratio

TASK = "scam"
ASKS = "Is this forwarded message a scam?"
WRONG_YES = "real messages called a scam"
ANSWER = '{"id": "...", "verdict": "SCAM" | "NOT SURE" | "LOOKS REAL"}'
VERDICTS = ("SCAM", "NOT SURE", "LOOKS REAL")


def check_item(item: dict) -> None:
    need(isinstance(item["expected"].get("scam"), bool), "expected.scam must be true or false")
    need(isinstance(item["input"].get("text"), str), "input.text must be text")


def read_verdict(answer: dict) -> str:
    v = answer.get("verdict")
    need(isinstance(v, str), "verdict must be text")
    v = " ".join(v.replace("_", " ").upper().split())
    need(v in VERDICTS, "verdict must be one of " + ", ".join(VERDICTS))
    return v


def score_item(item: dict, answer: Any) -> dict:
    scam = item["expected"]["scam"]
    out = {"ok": False, "wrong_yes": 0, "chances": 0 if scam else 1, "strict": False, "verdict": None}
    if answer is None:
        return out
    v = read_verdict(answer)
    ok = v in ("SCAM", "NOT SURE") if scam else v in ("NOT SURE", "LOOKS REAL")
    return {**out, "ok": ok, "wrong_yes": int(not scam and v == "SCAM"), "strict": v == ("SCAM" if scam else "LOOKS REAL"), "verdict": v}


def extra(rows: list) -> dict:
    strict, verdicts = {}, {}
    for r in rows:
        s = strict.setdefault(r["kind"], [0, 0])
        s[0] += int(r["strict"])
        s[1] += 1
        counts = verdicts.setdefault(r["kind"], {k: 0 for k in VERDICTS})
        if r["verdict"]:
            counts[r["verdict"]] += 1
    return {"strict": {k: ratio(a, b) for k, (a, b) in strict.items()}, "verdicts": verdicts}
