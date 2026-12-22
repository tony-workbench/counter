"""Independent truth labels for the Return By evaluation.

This module does not import the product (counter.returnby). It labels each generated order from the
scenario facts the generator chose (merchant rules in merchants.RULES, the item's policy category as decided by
the labeler, dates as written) using its own date arithmetic. The conventions below are the labeling spec:

* Version: the merchant version in force on the purchase date. Without a purchase date, the purchase happened at
  most 60 days before the earliest delivery: every version in force at some point of that span is a candidate, the
  item is labeled under each and the labels are combined (same answer -> that answer; dates -> every date is an
  interpretation, so more than one date is conservative with the earliest; mixed kinds of answer -> to_confirm).
* Delivery time stamped in another zone with no ship-to address: every US local date (UTC-5 to UTC-10 in December)
  is an interpretation of the delivery date.
* A holiday extension stated by the merchant with no purchase date: the extension may apply, so the normal-window
  date is conservative, not confirmed.
* Exclusions first: an item matching a non-returnable clause is non_returnable (confirmed). An item marked
  final sale or custom at a merchant whose policy has no clause for it is to_confirm.
* Window: the item's category exception if it has one, else the default window.
  Calendar: start day not counted -> start + n; start day counted -> start + n - 1.
  Business days: Monday to Friday, excluding US federal holidays (observed); list written out below.
* Unstated parameters: every allowed interpretation is computed. One date and a stated final action -> confirmed;
  otherwise conservative with the earliest date. An unstated final action is labeled "deliver" (must arrive),
  the strictest action.
* Membership extra days are added to the window. Holiday rules: "later_of" -> max(window, holiday date);
  "not_stated" -> interpretations {holiday date only, later of}; stacking not stated -> with and without the
  member days on the holiday date.
* Marketplace third-party items follow the seller's note (given to the labeler as parameters); no note -> to_confirm.
* Inaccessible policy page, unknown merchant, missing start date (not delivered yet) -> to_confirm.
* Status on the asked-on date: latest interpretation passed -> closed; earliest passed but not latest ->
  maybe_closed; else open.
"""
from __future__ import annotations

from datetime import date, timedelta

# US federal holidays (observed), written out by hand for the years the dataset uses.
FEDERAL_HOLIDAYS = {
    date(2026, 1, 1), date(2026, 1, 19), date(2026, 2, 16), date(2026, 5, 25), date(2026, 6, 19), date(2026, 7, 3),
    date(2026, 9, 7), date(2026, 10, 12), date(2026, 11, 11), date(2026, 11, 26), date(2026, 12, 25),
    date(2027, 1, 1), date(2027, 1, 18), date(2027, 2, 15), date(2027, 5, 31), date(2027, 6, 18), date(2027, 7, 5),
    date(2027, 9, 6), date(2027, 10, 11), date(2027, 11, 11), date(2027, 11, 25), date(2027, 12, 24),
}


def is_workday(d: date) -> bool:
    return d.weekday() < 5 and d not in FEDERAL_HOLIDAYS


def calendar_end(start: date, n: int, start_counts: bool) -> date:
    return start + timedelta(days=n - 1 if start_counts else n)


def business_end(start: date, n: int, start_counts: bool) -> date:
    count = 0
    d = start if start_counts else start + timedelta(days=1)
    while True:
        if is_workday(d):
            count += 1
            if count == n:
                return d
        d += timedelta(days=1)


def window_end(start: date, n: int, day_type: str, start_counts: bool) -> date:
    return business_end(start, n, start_counts) if day_type == "business" else calendar_end(start, n, start_counts)


def _d(s: str | None) -> date | None:
    return date.fromisoformat(s) if s else None


def version_key(rules: dict, base: str, order_date: date | None, delivered: date | None) -> str | None:
    """The RULES key in force for merchant `base` on the purchase date."""
    on = order_date or delivered
    cands = [k for k, r in rules.items() if r.get("id", k) == base]
    if len(cands) == 1 and "effective" not in rules[cands[0]]:
        return cands[0]
    for k in cands:
        frm, to = rules[k]["effective"]
        if on is not None and _d(frm) <= on and (to is None or on <= _d(to)):
            return k
    return None


def _holiday_deadline(h: dict, purchased: date) -> date | None:
    for y in (purchased.year, purchased.year - 1):
        start = date(y, *h["from"])
        end = date(y if h["to"] >= h["from"] else y + 1, *h["to"])
        if start <= purchased <= end:
            return date(end.year + (1 if h["until"] < h["to"] else 0), *h["until"])
    return None


def to_confirm(why: str) -> dict:
    return {"status": "to_confirm", "final_action": None, "last_date": None, "certainty": "to_confirm", "why": why}


ORDER_DATE_LOOKBACK_DAYS = 60


def candidate_keys(rules: dict, base: str, order: dict) -> list:
    """RULES keys that may have been in force at purchase. One key when the purchase date is known."""
    od = _d(order.get("order_date"))
    dels = sorted(_d(i.get("delivered_on")) for i in order.get("items", []) if i.get("delivered_on"))
    cands = [k for k, r in rules.items() if r.get("id", k) == base]
    if od is not None or not dels or not any("effective" in rules[k] for k in cands):
        k = version_key(rules, base, od, dels[0] if dels else None)
        return [k] if k else []
    lo, hi = dels[0] - timedelta(days=ORDER_DATE_LOOKBACK_DAYS), dels[0]
    out = []
    for k in cands:
        frm, to = rules[k]["effective"]
        if _d(frm) <= hi and (to is None or _d(to) >= lo):
            out.append(k)
    return out


def label_item(rules: dict, order: dict, item: dict, asked_on: date) -> dict:
    """order: {merchant (base id or None), order_date, membership (tier or None), seller_terms (params or None), items}
    item: {rule_category, final_sale, custom, opened, seller, delivered_on, delivered_on_candidates, expected_on}."""
    base = order.get("merchant")
    if base is None:
        return to_confirm("no policy record for this merchant")
    keys = candidate_keys(rules, base, order)
    if not keys:
        return to_confirm("no policy version in force on the purchase date")
    labels = [_label_under(rules, k, order, item, asked_on) for k in keys]
    if len(labels) == 1:
        return labels[0]
    sig = {(x["status"], x["final_action"], x["last_date"], x["certainty"], x.get("latest")) for x in labels}
    if len(sig) == 1:
        return labels[0]
    dated = [x for x in labels if x.get("last_date")]
    if len(dated) != len(labels):
        return to_confirm("order date missing; candidate versions disagree on the kind of answer")
    earliest = min(date.fromisoformat(x["last_date"]) for x in labels)
    latest = max(date.fromisoformat(x["latest"]) for x in labels)
    strict = {"deliver": 0, "ship": 1, "request": 2}
    first = min(labels, key=lambda x: (x["last_date"], strict[x["final_action"]]))
    status = "closed" if latest < asked_on else ("maybe_closed" if earliest < asked_on else "open")
    return {"status": status, "final_action": first["final_action"], "last_date": earliest.isoformat(), "certainty": "conservative",
            "latest": latest.isoformat(), "why": f"order date missing: {len(keys)} candidate versions ({', '.join(keys)})"}


def _label_under(rules: dict, key: str, order: dict, item: dict, asked_on: date) -> dict:
    od = _d(order.get("order_date"))
    dl = _d(item.get("delivered_on"))
    dls = [_d(x) for x in (item.get("delivered_on_candidates") or [])] or [dl]
    r = rules[key]
    if r.get("inaccessible"):
        return to_confirm("the policy page could not be read")
    third = r.get("marketplace") and item.get("seller") == "third_party"
    window, done = _seller_window(order) if third else _store_window(r, item)
    if done is not None:
        return done
    start_kind = window.get("start")
    if start_kind is None:      # start event not stated: from delivery or from purchase
        starts = [s for s in dls + [od] if s is not None]
    elif start_kind == "delivery":
        starts = [s for s in dls if s is not None]
    else:
        starts = [od] if od is not None else []
    if not starts:
        return to_confirm("start date missing (not delivered yet or no order date)")
    fdcs = [False, True] if window.get("fdc") is None else [window["fdc"]]
    dtypes = ["calendar", "business"] if window.get("dtype") is None else [window["dtype"]]
    action = window.get("action")
    dates_ = {window_end(st, window["days"], t, f) for st in starts for f in fdcs for t in dtypes}
    member = r.get("member") if not third else None
    extra = member["extra"] if member and order.get("membership") and order["membership"] == member["tier"] else 0
    dates_ = {d + timedelta(days=extra) for d in dates_}
    hol = r.get("holiday") if not third else None
    holiday_unknown = bool(hol) and od is None
    if hol and od is not None:
        dates_ = _with_holiday(dates_, hol, od, member, extra)
    earliest, latest = min(dates_), max(dates_)
    confirmed = len(dates_) == 1 and action is not None and not holiday_unknown
    status = "closed" if latest < asked_on else ("maybe_closed" if earliest < asked_on else "open")
    return {"status": status, "final_action": action or "deliver", "last_date": earliest.isoformat(),
            "certainty": "confirmed" if confirmed else "conservative", "latest": latest.isoformat(),
            "why": f"{key}: {len(dates_)} interpretation(s)"}


def _seller_window(order: dict) -> tuple[dict | None, dict | None]:
    """A third-party item: (the seller's own window, None), or (None, the label) when the terms give no window."""
    terms = order.get("seller_terms")
    if not terms:
        return None, to_confirm("third-party item without the seller's terms")
    if terms.get("no_returns"):
        return None, {"status": "non_returnable", "final_action": None, "last_date": None, "certainty": "confirmed",
                      "why": "seller terms: no returns"}
    return dict(terms), None


def _store_window(r: dict, item: dict) -> tuple[dict | None, dict | None]:
    """The store's own item: (its window with any category exception, None), or (None, the label) when it has no window."""
    for label, kind in r["nonret"].items():
        hit = (kind == "final_sale" and item.get("final_sale")) or \
              (kind == "opened" and item.get("opened") and item.get("rule_category") == label) or \
              (kind == "category" and item.get("rule_category") == label)
        if hit:
            return None, {"status": "non_returnable", "final_action": None, "last_date": None, "certainty": "confirmed",
                          "why": f"non-returnable: {label}"}
    if item.get("final_sale") or item.get("custom"):
        return None, to_confirm("marked final sale or custom, policy silent")
    window = dict(r["window"])
    exc = r["categories"].get(item.get("rule_category"))
    if exc:
        window.update(days=exc["days"], action=exc["action"])
    return window, None


def _with_holiday(dates_: set, hol: dict, od: date, member: dict | None, extra: int) -> set:
    """The possible last dates once the holiday rule is applied to an order placed on `od`."""
    H = _holiday_deadline(hol, od)
    if H is None:
        return dates_
    hs = {H}
    if extra:
        if member["stacks"] is True:
            hs = {H + timedelta(days=extra)}
        elif member["stacks"] is None:
            hs = {H, H + timedelta(days=extra)}
    if hol["combine"] == "later_of":
        return {max(d, h) for d in dates_ for h in hs}
    # not stated: holiday date only, or later of the two
    return set(hs) | {max(d, h) for d in dates_ for h in hs}
