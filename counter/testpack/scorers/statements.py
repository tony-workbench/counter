"""Statements: find the subscriptions in a bank or card statement.

One item is one statement; the kinds are counted per planted series inside it: monthly, yearly, price_increase,
trial_to_paid, and lookalike (rent, loans, groceries: must not be reported).
Answer per item: {"id", "findings": [{"lines": [1-based file lines], "cadence": "monthly" | "yearly" | "weekly",
"change": "none" | "price_increase" | "trial_to_paid", "price": latest price, "stopped": true (optional)}]}.
- A planted subscription is found only if a finding has exactly its lines, its cadence, its kind of change and its
  latest price (within one cent). Two findings with the same lines make the answer unreadable.
- A look-alike is right only if none of its lines is in any finding.
Wrong yes: false subscriptions, every finding that is not exactly the lines of a planted subscription, counted out of
the findings given.
Also counted: money found per month in cents, worked out here from each right finding's price and cadence (a finding
that stopped billing is left out), never taken from the answer.
"""
from __future__ import annotations

from fractions import Fraction
from typing import Any

from .common import decimal, is_int, need

TASK = "statements"
ASKS = "Which charges on this statement are subscriptions?"
WRONG_YES = "false subscriptions (a finding that is not a planted subscription)"
ANSWER = ('{"id": "...", "findings": [{"lines": [4, 7, 14], "cadence": "monthly", "change": "none", "price": 9.99, '
          '"stopped": false}]}')
CHANGE = {"monthly": "none", "yearly": "none", "price_increase": "price_increase", "trial_to_paid": "trial_to_paid"}
PER_MONTH = {"weekly": Fraction(52, 12), "monthly": Fraction(1), "yearly": Fraction(1, 12)}
CENT = decimal("0.01")


def _lines(v: Any) -> tuple:
    need(isinstance(v, list) and all(is_int(n) for n in v), "lines must be a list of whole numbers")
    return tuple(sorted(v))


def check_item(item: dict) -> None:
    series = item["expected"].get("series")
    need(isinstance(series, list), "expected.series must be a list")
    seen = set()
    for s in series:
        need(isinstance(s, dict) and (s.get("kind") in CHANGE or s.get("kind") == "lookalike"), "a series needs a known kind")
        lines = _lines(s.get("lines"))
        need(lines and lines not in seen, "each series needs lines of its own")
        seen.add(lines)
        if s["kind"] != "lookalike":
            need(s.get("cadence") in PER_MONTH, "a planted series needs a cadence")
            need(decimal(s.get("current_price")) >= 0, "a planted series needs its latest price")


def half_up(x: Fraction) -> int:
    return (2 * x.numerator + x.denominator) // (2 * x.denominator)


def score_item(item: dict, answer: Any) -> dict:
    series = item["expected"]["series"]
    if answer is None:
        return {"units": [(s["kind"], False) for s in series], "wrong_yes": 0, "chances": 0, "monthly_minor": 0}
    findings = answer.get("findings")
    need(isinstance(findings, list) and all(isinstance(f, dict) for f in findings), "findings must be a list of objects")
    by_lines = {}
    for f in findings:
        lines = _lines(f.get("lines"))
        need(lines not in by_lines, "two findings have the same lines")
        need(f.get("stopped") in (None, True, False), "stopped must be true or false")
        by_lines[lines] = f
    reported = {n for lines in by_lines for n in lines}
    planted = {tuple(sorted(s["lines"])) for s in series if s["kind"] != "lookalike"}
    units, monthly = [], 0
    for s in series:
        lines = tuple(sorted(s["lines"]))
        if s["kind"] == "lookalike":
            units.append((s["kind"], not (reported & set(lines))))
            continue
        f, ok = by_lines.get(lines), False
        if f is not None and f.get("price") is not None and not isinstance(f["price"], (bool, str)):
            price = decimal(f["price"])
            ok = (f.get("cadence") == s["cadence"] and f.get("change") == CHANGE[s["kind"]]
                  and abs(price - decimal(s["current_price"])) <= CENT)
            if ok and f.get("stopped") is not True:
                monthly += half_up(Fraction(price) * 100 * PER_MONTH[s["cadence"]])
        units.append((s["kind"], ok))
    return {"units": units, "wrong_yes": sum(1 for lines in by_lines if lines not in planted), "chances": len(by_lines),
            "monthly_minor": monthly}


def extra(rows: list) -> dict:
    return {"found_monthly_minor": sum(r["monthly_minor"] for r in rows)}
