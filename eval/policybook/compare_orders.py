"""Last return day for 300 made-up orders: the saved policies against a flat "30 days from purchase" rule.

The right answer for each order is worked out from the truth labels, not from the saved policies. Called by run.py.
"""
from __future__ import annotations

import random
from datetime import date, timedelta

from counter.policybook import engine

SEED = 1103
N_ORDERS = 300


def _orders(truth: dict) -> list[dict]:
    rng, out = random.Random(SEED), []
    for i in range(N_ORDERS):
        m = rng.choice(truth["merchants"])
        cats = [e["category"] for e in m["fields"]["category_exceptions"]["value"] or []]
        tiers = [t["tier"] for t in m["fields"]["membership_extension"]["value"] or []]
        bought = date(2026, rng.randint(9, 12), rng.randint(1, 28))
        o = {"order_id": f"ord-{i + 1:04d}", "merchant_id": m["merchant_id"], "purchase_date": bought.isoformat(),
             "delivery_date": (bought + timedelta(days=rng.randint(1, 6))).isoformat(),
             "category": rng.choice(cats) if cats and rng.random() < 0.4 else "general"}
        if tiers and rng.random() < 0.3:
            o["member_tier"] = rng.choice(tiers)
        out.append(o)
    return out


def _label(truth: dict, mid: str, on: str) -> dict | None:
    """The labelled rules that applied on that day; None when the text gives no date or starts later."""
    m = next(x for x in truth["merchants"] if x["merchant_id"] == mid)
    if not m["effective"]["date"] or m["effective"]["date"] > on:
        return None
    fields = m["fields"]
    for c in truth["changes"]:
        if c["merchant_id"] == mid and c["kind"] == "field_change" and c["new_effective_from"] <= on:
            fields = c["fields_after"]
    return {"fields": fields}


def run(truth: dict, first: dict, newer: dict) -> dict:
    count, failures = dict.fromkeys(("truth_has_date", "policybook_exact", "policybook_wrong", "policybook_no_date", "baseline_exact"), 0), []
    for o in _orders(truth):
        on, mid = o["purchase_date"], o["merchant_id"]
        recs = [r for r in (first[mid], *(r for r in newer.values() if r["merchant_id"] == mid)) if r["effective_from"] and r["effective_from"] <= on]
        rec = max(recs, key=lambda r: r["effective_from"], default=None)
        label = _label(truth, mid, on)
        want = engine.window_end(label, o)["date"] if label else None
        got = engine.window_end(rec, o)["date"] if rec else None
        count["truth_has_date"] += want is not None
        count["policybook_no_date"] += got is None
        count["policybook_exact"] += want is not None and got == want
        count["policybook_wrong"] += got is not None and got != want
        count["baseline_exact"] += want == (date.fromisoformat(on) + timedelta(days=30)).isoformat()
        if got is not None and got != want:
            failures.append({"id": o["order_id"], "detail": f"got {got}, label {want}"})
    return {"denominator": N_ORDERS, "undecidable": N_ORDERS - count["truth_has_date"], "measured": {"orders": N_ORDERS, **count}, "failures": failures,
            "targets": {"policybook_wrong": "no wrong date", "better_than_baseline": "more right dates than the flat rule"},
            "met": {"policybook_wrong": count["policybook_wrong"] == 0, "better_than_baseline": count["policybook_exact"] > count["baseline_exact"]},
            "notes": "Orders whose store has no dated policy, or no stated return window, have no date to compare; the program gives none for them."}
