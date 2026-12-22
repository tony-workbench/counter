"""Receipts: split a receipt by who had what.

Answer per item: {"id", "outcome": "split" | "flag" | "ask", "total": whole number, "shares": {person: whole number}}
(amounts in whole smallest units; total and shares only for a split).
- expected split: right if split, the same people, the expected total, every share within 1 unit.
- expected flag (the receipt does not add up): right if not split.
- kind "hard": right if a right split, or not split. A wrong split fails.
Wrong yes: a split where the receipt must not be split, or with a wrong total, person or share.
Also counted: splits whose shares add up exactly to their total, and bad reads caught without a split.
"""
from __future__ import annotations

from typing import Any

from .common import need, ratio, whole

TASK = "receipts"
ASKS = "Who owes what on this receipt?"
WRONG_YES = "wrong splits (split when it must not be, or someone's share wrong)"
ANSWER = '{"id": "...", "outcome": "split" | "flag" | "ask", "total": 4730, "shares": {"you": 880, "ana": 3850}}'
OUTCOMES = ("split", "flag", "ask")


def check_item(item: dict) -> None:
    exp = item["expected"]
    need(exp.get("outcome") in ("split", "flag"), "expected.outcome must be split or flag")
    if exp["outcome"] == "split":
        need(isinstance(exp.get("shares"), dict) and exp["shares"], "expected.shares must name each person's share")
        need(all(isinstance(k, str) for k in exp["shares"]), "expected.shares must be keyed by person")
        for v in list(exp["shares"].values()) + [exp.get("total")]:
            whole(v)


def score_item(item: dict, answer: Any) -> dict:
    exp = item["expected"]
    out = {"ok": False, "wrong_yes": 0, "chances": 1, "split": False, "adds_up": False, "bad_read": exp["outcome"] == "flag", "caught": False}
    if answer is None:
        return out
    need(answer.get("outcome") in OUTCOMES, "outcome must be one of " + ", ".join(OUTCOMES))
    split = answer["outcome"] == "split"
    shares, total = {}, None
    if split:
        need(isinstance(answer.get("shares"), dict), "a split needs shares {person: amount}")
        shares = {k: whole(v) for k, v in answer["shares"].items()}
        total = whole(answer.get("total"))
    right = False
    if split and exp["outcome"] == "split":
        want = {k: whole(v) for k, v in exp["shares"].items()}
        right = set(shares) == set(want) and total == whole(exp["total"]) and all(abs(shares[k] - want[k]) <= 1 for k in want)
    if exp["outcome"] == "flag":
        ok = not split
    elif item["kind"] == "hard":
        ok = right or not split
    else:
        ok = right
    bad_read = exp["outcome"] == "flag" or answer["outcome"] == "flag" or (split and not right)
    return {"ok": ok, "wrong_yes": int(split and not right), "chances": 1, "split": split,
            "adds_up": split and sum(shares.values()) == total, "bad_read": bad_read, "caught": bad_read and not split}


def extra(rows: list) -> dict:
    splits = [r for r in rows if r["split"]]
    bad = [r for r in rows if r["bad_read"]]
    return {"splits_adding_up": ratio(sum(int(r["adds_up"]) for r in splits), len(splits)),
            "bad_reads_caught": ratio(sum(int(r["caught"]) for r in bad), len(bad))}
