"""Code decides: which charges repeat, how often, at what price, and what that costs.

Input: charges from statement.py and a name and kind for each description from names.py. Rules (all here):
- Charges are grouped by merchant name. A merchant with any description read as a bill (rent, loans, transfers) never
  becomes a finding. One read as a plan-billed service ("subscription") is judged by the rules below; one read as a
  purchase or unknown is judged too and comes back apart, as a "maybe", for someone to confirm.
- $0.00 charges at the start are a free trial; the interval is measured from the first paid charge, which must come
  within 45 days of the last $0.00 one.
- Same price: each charge is within 2 percent or 5 minor units (5 cents) of the run.
- Steady interval: every gap is weekly (5-9 days), monthly (25-36, one skipped month allowed) or yearly (345-390), and
  at least half the gaps are the plain interval. Enough charges: weekly 4, monthly 3, yearly 2.
- Prices may step up: a single lower first charge, or a first price at or under half the final one held for at most
  three charges, then two or more at the full price, is a trial that turned paid. Any other step up (old price held at
  least twice) is a price increase. A price that wanders or goes down is not a subscription.
- One merchant, two plans at once (two prices interleaved): each price is judged on its own.
- A plan with no charge for longer than its interval plus grace (14 days weekly, 45 monthly, 400 yearly) before the
  statement ends has stopped and is left out of the total.
- Cost: monthly price x 12 a year; yearly price / 12 a month; weekly price x 52 a year and that / 12 a month.
Every finding lists the statement lines it came from. All arithmetic is in whole minor units and exact fractions.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any, Iterable

CADENCES = {  # name: (allowed gaps in days, charges per year)
    "weekly": ([(5, 9)], 52),
    "monthly": ([(25, 36), (54, 67)], 12),
    "yearly": ([(345, 390)], 1),
}
MIN_CHARGES = {"weekly": 4, "monthly": 3, "yearly": 2}
GRACE = {"weekly": 14, "monthly": 45, "yearly": 400}   # days without a charge before a plan looks stopped
TRIAL_MAX = 3            # a trial price is held for at most this many charges ...
TRIAL_HALF = 2           # ... and is at most the final price divided by this
TRIAL_GAP_DAYS = 45
FLAT_MINOR = 5           # 5 cents
PERCENT = 2              # or 2 percent, whichever is larger


def same_price(amount: int | Fraction, level: int | Fraction) -> bool:
    """Whether `amount` is within 2 percent or 5 minor units of `level`; the 2 percent is taken of `level`."""
    return abs(amount - level) * 100 <= max(FLAT_MINOR * 100, PERCENT * level)


def median(values: Iterable[int]) -> Fraction:
    v = sorted(values)
    mid = len(v) // 2
    return Fraction(v[mid]) if len(v) % 2 else Fraction(v[mid - 1] + v[mid], 2)


@dataclass
class Finding:
    merchant: str
    cadence: str
    price: int                   # the latest price, minor units
    monthly: int
    yearly: int
    charges: list                # the Charge objects that prove it, in time order
    change: str = "none"         # "none", "price_increase" or "trial_to_paid"
    old_price: int | None = None
    since: str = ""              # date of the first charge at the latest price
    stopped: bool = False        # no charge for longer than one billing interval plus grace before the statement ends
    kinds: set = field(default_factory=set)

    @property
    def lines(self) -> list:
        return sorted(c.line for c in self.charges)


def key(name: str) -> str:
    """One spelling per merchant: "The Daily Paper", "Daily Paper" and "daily-paper" share a key."""
    words = name.lower().split()
    if len(words) > 1 and words[0] == "the":
        words = words[1:]
    return "".join(c for c in "".join(words) if c.isalnum())


def cadence_of(days: list) -> str | None:
    """The one interval every gap fits, or None. At least half the gaps must be the plain interval."""
    gaps = [(b - a).days for a, b in zip(days, days[1:])]
    if not gaps:
        return None
    for name, (ranges, _) in CADENCES.items():
        if all(any(lo <= g <= hi for lo, hi in ranges) for g in gaps):
            lo, hi = ranges[0]
            if sum(lo <= g <= hi for g in gaps) * 2 >= len(gaps):
                return name
    return None


def runs(amounts: list) -> list:
    """Split a time-ordered list of prices into runs of the same price (indexes)."""
    out = [[0]]
    for i in range(1, len(amounts)):
        if same_price(amounts[i], median(amounts[j] for j in out[-1])):
            out[-1].append(i)
        else:
            out.append([i])
    return out


def judge(charges: list) -> dict | None:
    """One merchant's charges (time order) as one subscription, or None."""
    lead = 0
    while lead < len(charges) - 1 and charges[lead].amount == 0:
        lead += 1              # $0.00 trial charges start a plan; the steady interval begins at the first paid one
    days = [c.day for c in charges[lead:]]
    cad = cadence_of(days)
    if cad is None or len(charges) < MIN_CHARGES[cad] or (lead and (days[0] - charges[lead - 1].day).days > TRIAL_GAP_DAYS):
        return None
    amts = [c.amount for c in charges]
    rs = runs(amts)
    levels = [median(amts[j] for j in r) for r in rs]
    last = levels[-1]
    if last <= 0:
        return None
    if len(rs) == 1:
        return {"cadence": cad, "change": "none", "price": amts[-1], "old": None, "since": rs[0][0]}
    if len(rs) > 3 or any(b <= a for a, b in zip(levels, levels[1:])):
        return None   # wanders, or goes down: not a plan price
    if any(len(r) < 2 for r in rs[1:-1]):
        return None
    first = rs[0]
    intro = len(first) == 1 or (levels[0] * TRIAL_HALF <= last and len(first) <= TRIAL_MAX)
    if intro and len(rs[-1]) >= 2 and len(rs) == 2:
        return {"cadence": cad, "change": "trial_to_paid", "price": amts[-1], "old": levels[0], "since": rs[-1][0]}
    if len(first) >= 2:
        return {"cadence": cad, "change": "price_increase", "price": amts[-1], "old": levels[-2], "since": rs[-1][0]}
    return None


def by_price(charges: list) -> list:
    """Split one merchant's charges into price groups, for a merchant that bills two plans at once."""
    groups: list = []
    for c in sorted(charges, key=lambda c: c.amount):
        if groups and abs(c.amount - median(x.amount for x in groups[-1])) * 100 <= max(FLAT_MINOR * 100, PERCENT * c.amount):
            groups[-1].append(c)
        else:
            groups.append([c])
    return [sorted(g, key=lambda c: (c.day, c.line)) for g in groups]


def costs(price: int, cadence: str) -> tuple:
    """(a month, a year) in minor units; the month of a weekly or yearly plan is the year divided by 12, to the nearest unit."""
    yearly = price * CADENCES[cadence][1]
    return round(Fraction(yearly, 12)), yearly


def finding(name: str, charges: list, verdict: dict[str, Any], kinds: Iterable[str] = ()) -> Finding:
    monthly, yearly = costs(verdict["price"], verdict["cadence"])
    return Finding(merchant=name, cadence=verdict["cadence"], price=verdict["price"], monthly=monthly, yearly=yearly,
                   charges=list(charges), change=verdict["change"],
                   old_price=round(verdict["old"]) if verdict["old"] is not None else None,
                   since=charges[verdict["since"]].day.isoformat(), kinds=set(kinds))


def company(name: str) -> str:
    words = [w for w in name.lower().split() if w != "the"]
    w = "".join(c for c in (words[0] if words else "") if c.isalnum())
    return w if len(w) >= 3 else ""


def fill_gaps(groups: dict, shown: dict, kinds: dict) -> None:
    """One plan sometimes bills under two names of its company. Two names with the same first word join only when,
    together, they make one steady weekly or monthly plan by the same rules a single name must pass."""
    changed = True
    while changed:
        changed = False
        for a in sorted(groups, key=lambda k: -len(groups[k])):
            if "bill" in kinds[a] or not company(shown[a]):
                continue
            for b in [b for b in groups if b != a and company(shown[b]) == company(shown[a]) and "bill" not in kinds[b]]:
                v = judge(sorted(groups[a] + groups[b], key=lambda c: (c.day, c.line)))
                if v and v["cadence"] != "yearly":   # two charges a year apart under two names is chance, not a plan
                    groups[a] += groups.pop(b)
                    kinds[a] |= kinds.pop(b)
                    changed = True
                    break
            if changed:
                break


def find(charges: list, names: dict) -> tuple:
    """(sure, maybe, steady_bills) for one statement.

    `sure`: findings of merchants read as a subscription. `maybe`: merchants read as a purchase or unknown whose charges
    form a steady plan by every rule; the caller reports one only after a model or the user says it is a plan.
    `steady_bills`: how many merchants read as rent, a loan or a transfer billed steadily and were left out."""
    groups: dict = {}
    shown: dict = {}
    kinds: dict = {}
    for c in charges:
        n = names.get(c.text) or {"name": c.text, "kind": "unknown"}
        k = key(n["name"])
        if not k:
            continue
        groups.setdefault(k, []).append(c)
        shown.setdefault(k, n["name"])
        kinds.setdefault(k, set()).add(n["kind"])
    fill_gaps(groups, shown, kinds)
    sure, maybe, steady_bills = [], [], 0
    for k, cs in groups.items():
        cs = sorted(cs, key=lambda c: (c.day, c.line))
        v = judge(cs)
        if "bill" in kinds[k]:
            steady_bills += 1 if v else 0
            continue
        if "subscription" not in kinds[k]:
            if v:
                maybe.append(finding(shown[k], cs, v, kinds[k]))
            continue
        if v:
            sure.append(finding(shown[k], cs, v, kinds[k]))
            continue
        for g in by_price(cs):       # two plans from one merchant, each at its own price
            v = judge(g)
            if v and v["change"] == "none":
                sure.append(finding(shown[k], g, v, kinds[k]))
    return sure, maybe, steady_bills


def mark_stopped(findings: list, charges: list) -> list:
    """Set `stopped` on each finding from the last day of the statement; still-billing plans first, dearest first."""
    end = max((c.day for c in charges), default=None)
    for f in findings:
        f.stopped = end is not None and (end - f.charges[-1].day).days > GRACE[f.cadence]
    return sorted(findings, key=lambda f: (f.stopped, -f.yearly, f.merchant))


def totals(findings: list) -> dict:
    """Cost of the plans still running; a plan that stopped billing before the statement ends is not counted."""
    live = [f for f in findings if not f.stopped]
    return {"monthly": sum(f.monthly for f in live), "yearly": sum(f.yearly for f in live), "count": len(live)}
