"""Pure rules for Store Policy Book: field views, status text, change explanations, seller notes, exports,
schema.org mapping and the record validator. No I/O here.
"""
from __future__ import annotations

import csv
import io
import json
import re
from datetime import date, timedelta
from typing import Any, Callable

from counter.core.ids import digest
from counter.core.policy_schema import FIELD_GROUPS, SCHEMA_ORG_MAP, problems

from . import extract
from .pipeline import RULE_VERSION, field_diff, norm_value
from .values import check_value

GROUP_LABELS = {
    "return_window": "01 Return window", "category_exceptions": "02 Category exceptions", "holiday_extension": "03 Holiday extension",
    "membership_extension": "04 Membership extension", "non_returnable": "05 Non-returnable items", "price_adjustment": "06 Price adjustment",
    "refund_method": "07 Refund method", "return_fees": "08 Return fees", "warranty": "Warranty",
}
STATUS_TEXT = {
    "stated": "Stated",
    "not_stated": "Not found in your text",
    "explicitly_not_offered": "Not offered",
    "not_entered": "Not entered yet",
    "conflicting": "Two passages disagree",
    "needs_reading": "In your text, needs your reading",
}
SOURCE_TEXT = {"text": "from your text", "you": "entered by you"}
RESULT_TEXT = {
    "ok": "Rule found for this date",
    "to_confirm": "Found, with parts to confirm",
    "needs_input": "Pick the store",
    "empty_book": "Nothing to compare with yet",
    "not_in_book": "Not in your book yet",
    "no_seller_terms": "Nothing saved for independent sellers",
    "incomplete": "No saved version covers this",
}
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def _md(mmdd: str) -> str:
    m, d = mmdd.split("-")
    return f"{MONTHS[int(m) - 1]} {int(d)}"


BY_LAST_DAY = {"request": "ask by the last day", "ship": "send it back by the last day", "deliver": "it must arrive by the last day"}
COMPARED = {"own_price_same_item": "the store's own lower price", "competitor_same_item": "a competitor's price"}


def _say_return_window(v: dict) -> str:
    s = f"{v['days']} days" + (f" from {v['start_event']}" if v.get("start_event") else ", start not said")
    if v.get("final_action"):
        s += f"; {BY_LAST_DAY.get(v['final_action'], v['final_action'])}"
    if v.get("first_day_counts") is False:
        s += "; the day after is day 1"
    elif v.get("first_day_counts") is True:
        s += "; the event day is day 1"
    if v.get("day_type"):
        s += f"; {v['day_type']} days"
    return s


def _say_category_exceptions(v: list[dict]) -> str:
    parts = []
    for e in v:
        if e.get("rule") == "seller_terms":
            parts.append("third-party sellers: seller's own terms")
        elif e.get("rule") == "return_in_store":
            parts.append(f"{e['category']} bought {'online: return online' if e.get('channel') == 'online' else 'in store: return in store'}")
        else:
            parts.append(f"{'opened ' if e.get('opened') and 'opened' not in e['category'] else ''}{e['category']}: {e['days']} days"
                         + (f" from {e['start_event']}" if e.get("start_event") else "")
                         + (f" if {e['condition']}" if e.get("condition") else "")
                         + (f"; {BY_LAST_DAY.get(e['final_action'], e['final_action'])}" if e.get("final_action") else "")
                         + (f" (not for {', '.join(e['exclusions'])})" if e.get("exclusions") else ""))
    return "; ".join(parts)


def _say_holiday_extension(v: dict) -> str:
    comb = {"later_of": "the later date applies", "replace": "replaces the regular window", "not_stated": "combination not stated"}
    return f"bought {_md(v['purchase_from'])} to {_md(v['purchase_to'])}: return until {_md(v['fixed_deadline'])}; {comb.get(v['combine'], v['combine'])}"


def _say_membership_extension(v: list[dict]) -> str:
    parts = []
    for t in v:
        parts.append(f"{t['tier']}: " + (f"+{t['extra_days']} days" if t.get("extra_days") else
                                           (f"{t['total_days']} days" if t.get("total_days") else t.get("benefit", "benefit"))))
    s = "; ".join(parts)
    if v and v[0].get("eligibility_from"):
        s += "; applies to purchases after joining"
    if v and v[0].get("stacks") is not None:
        s += "; stacks with holiday deadline" if v[0]["stacks"] else "; does not stack with holiday returns"
    return s


def _say_non_returnable(v: list[dict]) -> str:
    labels = ", ".join(e["label"] + (f" ({', '.join(e['categories'])})" if e.get("categories") and e["categories"] != [e["label"]] else "")
                       for e in v)
    exc = sorted({x for e in v for x in e.get("exceptions", [])})
    return labels + (f" (except {', '.join(exc)})" if exc else "")


def _say_price_adjustment(v: dict) -> str:
    s = f"within {v['window_days']} days, against {COMPARED.get(v['compared_against'], v['compared_against'])}"
    if v.get("proof"):
        s += f"; proof: {v['proof'].replace('_', ' ')}"
    if v.get("max_claims"):
        s += f"; up to {v['max_claims']} per item"
    return s


def _say_refund_method(v: dict) -> str:
    s = ", ".join(m.replace("_", " ") for m in v["methods"]) or "method not stated"
    p = v.get("processing")
    if p:
        s += f"; processed within {p['days']} {(p.get('day_type') or '') + ' ' if p.get('day_type') else ''}days"
    return s


def _say_return_fees(v: dict) -> str:
    parts = []
    if v.get("mail_shipping") == "free":
        parts.append("mail returns free")
    elif v.get("mail_fee"):
        parts.append(f"mail returns ${v['mail_fee']['minor'] / 100:.2f}")
    elif v.get("mail_shipping"):
        parts.append(f"mail: {v['mail_shipping']}")
    if v.get("store"):
        parts.append("store returns free" if v["store"] == "free" else "store returns cost a fee")
    for r in v.get("restocking", []):
        parts.append(f"{r['percent']}% restocking on {r['category']}")
    return "; ".join(parts) or "fees stated"


def _say_warranty(v: dict) -> str:
    return {"manufacturer": "claims go to the manufacturer",
            "store_then_manufacturer": "the store helps first" + (f", for {v['store_days']} days" if v.get("store_days") else "") + ", then the manufacturer",
            "manufacturer_only_store_declines": "the store takes no warranty claims; ask the manufacturer"}[v["responsible"]]


_SAY: dict[str, Callable[[Any], str]] = {
    "return_window": _say_return_window, "category_exceptions": _say_category_exceptions, "holiday_extension": _say_holiday_extension,
    "membership_extension": _say_membership_extension, "non_returnable": _say_non_returnable, "price_adjustment": _say_price_adjustment,
    "refund_method": _say_refund_method, "return_fees": _say_return_fees, "warranty": _say_warranty,
}


def summarize(group: str, f: dict) -> str:
    """One plain sentence for a field (the quote stays the authority)."""
    st, v = f.get("status"), f.get("value")
    if st == "not_stated" and f.get("source") == "you":
        return "The store does not say"
    if st != "stated":
        return STATUS_TEXT.get(st, st)
    say = _SAY.get(group)
    if say is None:
        return json.dumps(v, sort_keys=True)
    try:
        return say(v)
    except (KeyError, TypeError):
        return json.dumps(v, sort_keys=True)


def entry(record: dict, group: str) -> dict:
    return record["warranty"] if group == "warranty" else record["fields"][group]


def field_view(record: dict, group: str) -> dict:
    f = entry(record, group)
    return {"group": group, "label": GROUP_LABELS[group], "status": f["status"], "status_text": STATUS_TEXT[f["status"]],
            "value": f.get("value"), "summary": summarize(group, f), "source": f["source"],
            "source_text": SOURCE_TEXT[f["source"]] if f["status"] in ("stated", "explicitly_not_offered") or f["source"] == "you"
            and f["status"] != "not_entered" else "", "evidence": f.get("evidence", []), "passages": f.get("passages", []),
            "reasons": f.get("reasons", []), "note": f.get("note", "")}


def exceptions(record: dict) -> list[dict]:
    """Rules that change the default window for some items or buyers."""
    out = []
    f = record["fields"]
    for e in (f["category_exceptions"].get("value") or []) if f["category_exceptions"]["status"] == "stated" else []:
        out.append({"kind": "category", "detail": e})
    for e in (f["non_returnable"].get("value") or []) if f["non_returnable"]["status"] == "stated" else []:
        out.append({"kind": "non_returnable", "detail": e})
    if f["holiday_extension"]["status"] == "stated":
        out.append({"kind": "holiday", "detail": f["holiday_extension"]["value"]})
    for e in (f["membership_extension"].get("value") or []) if f["membership_extension"]["status"] == "stated" else []:
        out.append({"kind": "membership", "detail": e})
    return out


# ------------------------------------------------------------------------------------------------ dates (simplified)
def _add_days(start: date, n: int, day_type: str | None) -> date:
    if day_type != "business":
        return start + timedelta(days=n)
    d, left = start, n
    while left > 0:
        d += timedelta(days=1)
        if d.weekday() < 5:
            left -= 1
    return d


def _unread_exceptions(f: dict, cat: str, reasons: list[str]) -> dict | None:
    """Exception fields the buyer has not read yet: with a category they stop the calculation, without one they are noted."""
    unread = [g for g in ("non_returnable", "category_exceptions") if f[g]["status"] in ("needs_reading", "conflicting")]
    if unread and cat:
        return {"date": None, "certainty": "to_confirm", "basis": unread,
                "reasons": [f"the policy has exceptions you have not read yet; whether one covers {cat} is not known"]}
    if unread:
        reasons.append("the policy has exceptions you have not read yet")
    return None


def _not_returnable(f: dict, cat: str, order: dict, reasons: list[str]) -> dict | None:
    """The answer when the order's category is on the non-returnable list, else None."""
    if not (cat and f["non_returnable"]["status"] == "stated"):
        return None
    for e in f["non_returnable"]["value"]:
        if not (e["label"] == cat or cat in [c.lower() for c in e.get("categories", [])]):
            continue
        if order.get("defective") and "defective" in e.get("exceptions", []):
            reasons.append(f"{cat} is excluded as {e['label']}, but defective items are an exception")
            continue
        if e.get("condition") == "opened" and order.get("opened") is not True:
            if order.get("opened") is False:
                continue
            return {"date": None, "certainty": "to_confirm", "basis": ["non_returnable"], "returnable": None,
                    "reasons": [f"{cat} cannot be returned once opened ({e['label']}); whether this item is opened is not known"]}
        return {"date": None, "certainty": "confirmed", "basis": ["non_returnable"], "reasons": [f"{cat} is not returnable ({e['label']})"],
                "returnable": False}
    return None


def _category_window(f: dict, cat: str, tags: set[str], window: tuple[int, str | None], basis: list[str],
                     reasons: list[str]) -> tuple[int, str | None]:
    """(days, start event) after the category exceptions that cover the order's category."""
    days, start_event = window
    if not (cat and f["category_exceptions"]["status"] == "stated"):
        return days, start_event
    for e in f["category_exceptions"]["value"]:
        if not (e.get("days") and e["category"] == cat):
            continue
        excl = [x.lower() for x in e.get("exclusions") or []]
        if excl and tags & set(excl):
            reasons.append(f"the {cat} exception excludes {', '.join(sorted(tags & set(excl)))}; the regular window applies")
            continue
        days, start_event = e["days"], e.get("start_event") or start_event
        basis.append("category_exceptions")
        if excl and not tags:
            reasons.append(f"the {cat} exception does not apply to {', '.join(excl)}; the exception's (shorter) window is shown")
    return days, start_event


def _member_end(f: dict, order: dict, start: date, end: date, offset: int, day_type: str | None, basis: list[str]) -> date:
    """The last day after the membership tier's extra or total days."""
    tier = order.get("member_tier")
    if not (tier and f["membership_extension"]["status"] == "stated"):
        return end
    for t in f["membership_extension"]["value"]:
        if t["tier"].lower() == tier.lower():
            if t.get("extra_days"):
                end = _add_days(end, t["extra_days"], day_type)
            if t.get("total_days"):
                end = max(end, _add_days(start, t["total_days"] + offset, day_type))
            basis.append("membership_extension")
    return end


def _holiday_end(f: dict, order: dict, end: date, certainty: str, basis: list[str], reasons: list[str]) -> tuple[date, str]:
    """(last day, certainty) after the holiday deadline, when the purchase falls inside the holiday dates."""
    he = f["holiday_extension"]
    if not (he["status"] == "stated" and order.get("purchase_date")):
        return end, certainty
    p = date.fromisoformat(order["purchase_date"])
    hv = he["value"]
    y = p.year
    frm = date(y if int(hv["purchase_from"][:2]) <= p.month else y - 1, int(hv["purchase_from"][:2]), int(hv["purchase_from"][3:]))
    to_year = frm.year + (1 if hv["purchase_to"] < hv["purchase_from"] else 0)
    to = date(to_year, int(hv["purchase_to"][:2]), int(hv["purchase_to"][3:]))
    if not frm <= p <= to:
        return end, certainty
    dl_year = to.year + (1 if hv["fixed_deadline"] < hv["purchase_to"] else 0)
    dl = date(dl_year, int(hv["fixed_deadline"][:2]), int(hv["fixed_deadline"][3:]))
    basis.append("holiday_extension")
    if hv["combine"] == "later_of":
        return max(end, dl), certainty
    if hv["combine"] == "replace":
        return dl, certainty
    reasons.append("the page does not say how the holiday date combines with the regular window; the earlier date is shown")
    return min(end, dl), "conservative"


def window_end(record: dict, order: dict) -> dict:
    """Simplified last-day calculation used for change explanations and the developer comparison.
    Return By owns the full date rules. Returns {date, certainty, basis, reasons}."""
    f = record["fields"]
    rw = f["return_window"]
    reasons: list[str] = []
    if rw["status"] != "stated":
        return {"date": None, "certainty": "to_confirm", "basis": [], "reasons": ["the return window is not known: " + STATUS_TEXT[rw["status"]].lower()]}
    v = rw["value"]
    days, start_event, day_type = v["days"], v["start_event"], v.get("day_type")
    basis = ["return_window"]
    cat = (order.get("category") or "").lower()
    tags = {str(t).lower() for t in (order.get("tags") or [])}
    stop = _unread_exceptions(f, cat, reasons) or _not_returnable(f, cat, order, reasons)
    if stop:
        return stop
    days, start_event = _category_window(f, cat, tags, (days, start_event), basis, reasons)
    if not start_event:
        return {"date": None, "certainty": "to_confirm", "basis": basis, "reasons": ["the policy does not say what starts the window"]}
    ev = order.get(f"{start_event}_date")
    if not ev:
        return {"date": None, "certainty": "to_confirm", "basis": basis, "reasons": [f"{start_event} date not known"]}
    start = date.fromisoformat(ev)
    # Day one: when the event day counts, N days end on start + N - 1; when the next day is day 1, on start + N. When the
    # page does not say, the earlier deadline (start + N - 1) is the safe reading.
    first = v.get("first_day_counts")
    offset = -1 if first in (True, None) else 0
    if first is None:
        reasons.append("the page does not say whether the event day counts; the earlier deadline is shown")
    end = _member_end(f, order, start, _add_days(start, days + offset, day_type), offset, day_type, basis)
    end, certainty = _holiday_end(f, order, end, "confirmed" if not reasons else "conservative", basis, reasons)
    return {"date": end.isoformat(), "certainty": certainty, "basis": basis, "reasons": reasons,
            "final_action": v.get("final_action") or "not stated"}


# ------------------------------------------------------------------------------------------------ change explanations
def affected(previous: dict, new: dict, orders: list[dict]) -> dict:
    """Explain, per order, whether a change between two versions affects it and why.

    An order is governed by the version in force on its purchase date. Orders bought before the new version took
    effect keep the previous version; orders bought on or after it are re-evaluated under the new one."""
    d = field_diff(previous, new)
    out = []
    for o in orders:
        pdate = o.get("purchase_date")
        row = {"order_id": o.get("order_id"), "merchant_id": new["merchant_id"], "purchase_date": pdate}
        if o.get("merchant_id") and o["merchant_id"] != new["merchant_id"]:
            out.append({**row, "affected": False, "reason": "different merchant"})
            continue
        if not pdate:
            out.append({**row, "affected": None, "reason": "purchase date missing; cannot tell which version applies",
                        "ask": "Add the purchase date"})
            continue
        if pdate < new["effective_from"]:
            out.append({**row, "affected": False, "governing_version": previous["version"],
                        "reason": f"bought on {pdate}, before version {new['version']} took effect on {new['effective_from']}; "
                                  f"version {previous['version']} still applies"})
            continue
        before, after = window_end(previous, o), window_end(new, o)
        relevant = [c for c in d["changes"] if _relevant(c, o)]
        if not relevant and any(w["date"] is None and w.get("returnable") is not False for w in (before, after)):
            unknown = next(w for w in (after, before) if w["date"] is None and w.get("returnable") is not False)
            out.append({**row, "affected": None, "governing_version": new["version"], "before": before, "after": after,
                        "reason": "cannot tell: " + "; ".join(unknown["reasons"]), "ask": "Fill in what is missing in the policy or the order"})
            continue
        changed_date = before.get("date") != after.get("date") or before.get("returnable", True) != after.get("returnable", True)
        out.append({**row, "affected": bool(relevant) or changed_date, "governing_version": new["version"],
                    "changed_fields": [c["field"] for c in relevant],
                    "before": before, "after": after,
                    "reason": (f"bought on {pdate}, on or after {new['effective_from']} when version {new['version']} took effect; "
                               + ("changed: " + ", ".join(f"{GROUP_LABELS[c['field']]} ({c['before_status']} -> {c['after_status']})" for c in relevant)
                                  if relevant else "no changed field applies to this order")
                               + (f"; last day {before.get('date')} -> {after.get('date')}" if changed_date else ""))})
    return {"merchant_id": new["merchant_id"], "previous_version": previous["version"], "new_version": new["version"],
            "changed_fields": d["changed_fields"], "orders": out, "rule_version": RULE_VERSION,
            "note": "Dates use a simplified rule for explanation; Return By recomputes the deadline itself."}


def _relevant(change: dict, order: dict) -> bool:
    g = change["field"]
    cat = (order.get("category") or "").lower()
    if g == "category_exceptions":
        cats = {e.get("category") for e in (change["before_value"] or []) + (change["after_value"] or [])}
        return bool(cat) and cat in cats
    if g == "membership_extension":
        return bool(order.get("member_tier"))
    if g == "price_adjustment":
        return bool(order.get("price_dropped"))
    if g == "warranty":
        return bool(order.get("defective"))
    return True


# ------------------------------------------------------------------------------------------------ seller note
_NOTE_WINDOW = [
    re.compile(r"(?:returns? (?:are )?accepted|you (?:can|may) return(?: items)?|request a return) within (\d+) days (?:of|from|after) (delivery|purchase|receipt)", re.I),
    re.compile(r"within (\d+) days (?:of|from|after) (delivery|purchase|receipt)", re.I),
]
_NOTE_DAY_AFTER = re.compile(r"(?:starting|beginning|from) the day after (delivery|receipt|purchase)", re.I)


def apply_seller_note(record: dict, note_text: str, order_ref: str = "") -> dict:
    """Overlay a seller's order-specific return note on a third-party scope record.

    Only what the note states verbatim is used; each value carries the exact quote and its range in the note.
    The general record is not changed. If the note gives no start event, the start event stays missing."""
    note = note_text or ""
    found = None
    for rx in _NOTE_WINDOW:
        m = rx.search(note)
        if m:
            found = m
            break
    ev, missing, value = [], [], None
    if found:
        start = {"receipt": "delivery"}.get(found.group(2).lower(), found.group(2).lower())
        sent = _sentence_around(note, found.start(), found.end())
        value = {"days": int(found.group(1)), "start_event": start, "first_day_counts": None, "day_type": None, "final_action": None,
                 "source": "seller_order_note"}
        ev.append({"source": f"seller note{' for order ' + order_ref if order_ref else ''} (provided by the user)",
                   "kind": "seller_claim", "quote": sent[0], "version": order_ref or "order-note", "text_range": [sent[1], sent[2]],
                   "permitted_use": "user_private", "locator": {"field": "return_window"}, "fetched_at": "", "note": "seller claim, not checked against the store's policy"})
        m2 = _NOTE_DAY_AFTER.search(note)
        if m2:
            value["first_day_counts"] = False
            s2 = _sentence_around(note, m2.start(), m2.end())
            if s2[0] != sent[0]:
                ev.append({**ev[0], "quote": s2[0], "text_range": [s2[1], s2[2]]})
        if "request" in sent[0].lower():
            value["final_action"] = "request"
        elif "ship" in sent[0].lower():
            value["final_action"] = "ship"
    else:
        missing.append({"field": "return_window", "reason": "the seller note does not state a return window",
                        "ask": "Ask the seller for the return window and its start event"})
    if value and not value.get("start_event"):
        missing.append({"field": "return_window.start_event", "reason": "the note gives no start event", "ask": "Ask the seller when the window starts"})
    rw_general = record["fields"]["return_window"]
    return {"merchant_id": record["merchant_id"], "version": record["version"], "channel_scope": record["channel_scope"],
            "order_ref": order_ref, "general_rule": {"status": rw_general["status"], "evidence": rw_general.get("evidence", []),
                                                    "note": rw_general.get("note", ""), "summary": summarize("return_window", rw_general)},
            "order_specific": {"status": "stated" if value else "not_stated", "value": value, "evidence": ev,
                               "label": "Seller's order-specific note (seller claim)",
                               "summary": summarize("return_window", {"status": "stated", "value": value}) if value else "The note states no return window"},
            "side_by_side": True, "missing": missing,
            "note": "The order-specific note and the general policy are shown side by side; the general record is unchanged."}


def _sentence_around(text: str, a: int, b: int) -> tuple[str, int, int]:
    start = max(text.rfind(".", 0, a), text.rfind("\n", 0, a)) + 1
    while start < len(text) and text[start] == " ":
        start += 1
    end_dot = text.find(".", b)
    end_nl = text.find("\n", b)
    cands = [x for x in (end_dot + 1 if end_dot >= 0 else -1, end_nl if end_nl >= 0 else -1) if x > 0]
    end = min(cands) if cands else len(text)
    return text[start:end].rstrip(), start, start + len(text[start:end].rstrip())


# ------------------------------------------------------------------------------------------------ exports
CSV_COLUMNS = ["store", "region", "channels", "version", "effective_from", "effective_to", "effective_from_basis", "field", "status",
               "value_from", "summary", "value_json", "quotes", "text_ranges", "policy_url", "added_at", "text_digest"]


def _cell(v: Any) -> str:
    """Text a spreadsheet would run as a formula gets a leading apostrophe."""
    v = "" if v is None else str(v)
    return "'" + v if v[:1] in ("=", "+", "-", "@", "\t", "\r") else v


def to_csv(records: list[dict]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(CSV_COLUMNS)
    for r in records:
        for g in FIELD_GROUPS + ("warranty",):
            f = entry(r, g)
            ev = f.get("evidence", [])
            w.writerow([_cell(x) for x in (
                r["merchant_name"], r.get("region", "US"), " ".join(r["channel_scope"]), r["version"], r.get("effective_from"),
                r.get("effective_to"), r.get("effective_from_basis"), g, f["status"],
                SOURCE_TEXT[f["source"]] if f["status"] in ("stated", "explicitly_not_offered") else "", summarize(g, f),
                json.dumps(f.get("value"), sort_keys=True), " | ".join(e["quote"] for e in ev),
                " | ".join(f"{e['text_range'][0]}-{e['text_range'][1]}" for e in ev), r.get("source_url"), r.get("added_at"),
                r.get("snapshot_digest"))])
    return buf.getvalue()


def _seasonal(hv: dict, year: int) -> dict:
    fy = year
    ty = fy + (1 if hv["purchase_to"] < hv["purchase_from"] else 0)
    dy = ty + (1 if hv["fixed_deadline"] < hv["purchase_to"] else 0)
    return {"@type": "MerchantReturnPolicySeasonalOverride", "startDate": f"{fy}-{hv['purchase_from']}", "endDate": f"{ty}-{hv['purchase_to']}",
            "returnPolicyCategory": "https://schema.org/MerchantReturnFiniteReturnWindow", "merchantReturnDays": f"{dy}-{hv['fixed_deadline']}"}


# The mapping this exporter actually emits. It replaces the shorter lines of core SCHEMA_ORG_MAP for the
# two groups schema.org cannot scope by product category on one policy: a policy applies to the offers that link to it
# (Offer.hasMerchantReturnPolicy), so each category gets its own MerchantReturnPolicy node to attach to that category's offers.
SCHEMA_ORG_MAPPING = dict(SCHEMA_ORG_MAP)
SCHEMA_ORG_MAPPING.update({
    "return_window.final_action": "ext:return_window.final_action (schema.org has no term for request / ship / deliver)",
    "category_exceptions": ("one MerchantReturnPolicy per category in x-policybook-category-policies "
                            "(MerchantReturnFiniteReturnWindow + merchantReturnDays), to be linked from that category's offers; "
                            "start event, opened condition, seller, channel, exclusions and final action are ext: fields "
                            "(schema.org has no terms for them)"),
    "non_returnable": ("one MerchantReturnPolicy per category in x-policybook-category-policies with returnPolicyCategory "
                       "MerchantReturnNotPermitted, to be linked from that category's offers; the label, a condition such as "
                       "opened and the stated exceptions are ext: fields"),
    "holiday_extension": "returnPolicySeasonalOverride, one entry per year the dates apply within the version's effective dates",
})


def _season_years(hv: dict, start: str, eff_to: str | None, horizon: int = 2) -> list[int]:
    """Every start year whose holiday season overlaps the version's effective dates. An open-ended version lists the
    effective year and the next `horizon` years; later years repeat the same month-day dates (stated in ext:)."""
    y0 = int(start[:4])
    y1 = int(eff_to[:4]) if eff_to else y0 + horizon
    years = []
    for y in range(y0 - 1, y1 + 1):
        o = _seasonal(hv, y)
        if o["endDate"] < start:
            continue
        if eff_to and o["startDate"] > eff_to:
            continue
        years.append(y)
    return years


def _category_policy(r: dict, name: str, category: str, ext: list, **terms: Any) -> dict:
    node = {"@type": "MerchantReturnPolicy", "name": f"{r['merchant_name']} return policy: {name}",
            "url": r.get("source_url") or None, "applicableCountry": r.get("region", "US")}
    node.update(terms)
    node["additionalProperty"] = [{"@type": "PropertyValue", "name": "ext:applies_to_category", "value": category}] + ext
    return node


def _category_policies(r: dict) -> list[dict]:
    f = r["fields"]
    out = []
    ce = f["category_exceptions"]
    if ce["status"] == "stated":
        for e in ce["value"]:
            cat = e.get("category", "")
            ext = [{"@type": "PropertyValue", "name": f"ext:category_exceptions.{k}",
                    "value": json.dumps(e[k], sort_keys=True) if isinstance(e[k], (list, dict)) else e[k]}
                   for k in sorted(e) if k not in ("category", "days")]
            terms = {"returnPolicyCategory": "https://schema.org/MerchantReturnFiniteReturnWindow"}
            if isinstance(e.get("days"), int):
                terms["merchantReturnDays"] = e["days"]
            else:
                terms = {}
            out.append(_category_policy(r, f"{cat} (category exception)", cat, ext, **terms))
    nr = f["non_returnable"]
    if nr["status"] == "stated":
        for e in nr["value"]:
            cats = e.get("categories") or [e.get("label", "")]
            for cat in cats:
                ext = [{"@type": "PropertyValue", "name": "ext:non_returnable.label", "value": e.get("label")}]
                if e.get("condition"):
                    ext.append({"@type": "PropertyValue", "name": "ext:non_returnable.condition", "value": e["condition"]})
                if e.get("exceptions"):
                    ext.append({"@type": "PropertyValue", "name": "ext:non_returnable.exceptions", "value": json.dumps(e["exceptions"], sort_keys=True)})
                out.append(_category_policy(r, f"{cat} (not returnable)", cat, ext,
                                            returnPolicyCategory="https://schema.org/MerchantReturnNotPermitted"))
    return out


def _prop(name: str, value: Any) -> dict[str, Any]:
    return {"@type": "PropertyValue", "name": name, "value": value}


def _return_methods(r: dict) -> list[str]:
    """schema.org return methods for the channels the record covers, each once, in the record's order."""
    methods = []
    for s in r.get("channel_scope", []):
        ch = s.split(":")[0]
        m = {"online": "https://schema.org/ReturnByMail", "store": "https://schema.org/ReturnInStore"}.get(ch)
        if m and m not in methods:
            methods.append(m)
    return methods


def _map_window(doc: dict, f: dict, ext: list) -> None:
    """The return window, and the non-returnable list as one extension property."""
    rw = f["return_window"]
    if rw["status"] == "stated":
        doc["returnPolicyCategory"] = "https://schema.org/MerchantReturnFiniteReturnWindow"
        doc["merchantReturnDays"] = rw["value"]["days"]
        for k in ("start_event", "first_day_counts", "day_type", "final_action"):
            ext.append(_prop(f"ext:return_window.{k}", rw["value"].get(k)))
    elif rw["status"] == "explicitly_not_offered":
        doc["returnPolicyCategory"] = "https://schema.org/MerchantReturnNotPermitted"
    nr = f["non_returnable"]
    if nr["status"] == "stated":
        ext.append({"@type": "PropertyValue", "name": "ext:non_returnable",
                    "value": json.dumps(nr["value"], sort_keys=True),
                    "description": "Also emitted as one MerchantReturnNotPermitted policy per category in x-policybook-category-policies."})


def _map_holiday(doc: dict, r: dict, ext: list) -> None:
    he = r["fields"]["holiday_extension"]
    if he["status"] != "stated":
        return
    years = _season_years(he["value"], r.get("effective_from") or r["added_at"][:10], r.get("effective_to"))
    overrides = [_seasonal(he["value"], y) for y in years]
    if overrides:
        doc["returnPolicySeasonalOverride"] = overrides   # always a list, one entry per applicable year
    ext.append(_prop("ext:holiday_extension.combine", he["value"]["combine"]))
    ext.append({"@type": "PropertyValue", "name": "ext:holiday_extension.recurs",
                "value": "yearly on the same month-day dates while this version is current"
                         + ("" if r.get("effective_to") else f"; overrides listed for {years[0]}-{years[-1]}" if years else "")})


def _map_refund(doc: dict, f: dict, ext: list) -> None:
    rm = f["refund_method"]
    if rm["status"] != "stated":
        return
    ms = rm["value"]["methods"]
    if ms:
        doc["refundType"] = [{"original_payment": "https://schema.org/FullRefund", "store_credit": "https://schema.org/StoreCreditRefund",
                              "gift_card": "https://schema.org/StoreCreditRefund"}[m] for m in ms]
    if rm["value"].get("processing"):
        ext.append(_prop("ext:refund_method.processing", json.dumps(rm["value"]["processing"], sort_keys=True)))


def _map_fees(doc: dict, f: dict, ext: list) -> None:
    fees = f["return_fees"]
    if fees["status"] != "stated":
        return
    v = fees["value"]
    if v.get("mail_shipping") == "free":
        doc["returnFees"] = "https://schema.org/FreeReturn"
    elif v.get("mail_fee"):
        doc["returnFees"] = "https://schema.org/ReturnShippingFees"
        doc["returnShippingFeesAmount"] = {"@type": "MonetaryAmount", "currency": v["mail_fee"]["currency"],
                                           "value": f"{v['mail_fee']['minor'] // 100}.{v['mail_fee']['minor'] % 100:02d}"}
    if v.get("restocking"):
        doc["restockingFee"] = {"@type": "QuantitativeValue", "value": v["restocking"][0]["percent"], "unitCode": "P1",
                                "description": f"applies to opened {v['restocking'][0]['category']}"}
    if v.get("store"):
        ext.append(_prop("ext:return_fees.store", v["store"]))


def _record_extensions(r: dict) -> list[dict]:
    """The extension properties every record carries: field statuses, version, effective dates, sources and evidence."""
    f = r["fields"]
    ext = []
    for g in ("category_exceptions", "membership_extension", "price_adjustment"):
        if f[g]["status"] == "stated":
            ext.append(_prop(f"ext:{g}", json.dumps(f[g]["value"], sort_keys=True)))
    for g in FIELD_GROUPS:
        ext.append(_prop(f"ext:status.{g}", f[g]["status"]))
    ext += [{"@type": "PropertyValue", "name": "ext:version", "value": r["version"]},
            {"@type": "PropertyValue", "name": "ext:effective_from", "value": r.get("effective_from")},
            {"@type": "PropertyValue", "name": "ext:effective_to", "value": r.get("effective_to")},
            {"@type": "PropertyValue", "name": "ext:effective_from_basis", "value": r.get("effective_from_basis")},
            {"@type": "PropertyValue", "name": "ext:value_sources", "value": json.dumps({g: f[g]["source"] for g in FIELD_GROUPS}, sort_keys=True)},
            {"@type": "PropertyValue", "name": "ext:text_digest", "value": r.get("snapshot_digest")},
            {"@type": "PropertyValue", "name": "ext:added_at", "value": r.get("added_at")},
            {"@type": "PropertyValue", "name": "ext:evidence",
             "value": json.dumps({g: [{"quote": e["quote"], "text_range": e["text_range"]} for e in f[g].get("evidence", [])] for g in FIELD_GROUPS},
                                 sort_keys=True)}]
    return ext


def to_schema_org(r: dict) -> dict:
    """MerchantReturnPolicy JSON-LD for the fields that map; everything else as extension properties
    (additionalProperty with an 'ext:' name). Price protection, evidence, version and review status are
    modeled separately as extensions, not squeezed into schema.org terms."""
    f = r["fields"]
    doc = {"@context": "https://schema.org", "@type": "MerchantReturnPolicy", "name": f"{r['merchant_name']} return policy",
           "url": r.get("source_url") or None, "applicableCountry": r.get("region", "US")}
    methods = _return_methods(r)
    if methods:
        doc["returnMethod"] = methods if len(methods) > 1 else methods[0]
    ext: list[dict] = []
    _map_window(doc, f, ext)
    _map_holiday(doc, r, ext)
    _map_refund(doc, f, ext)
    _map_fees(doc, f, ext)
    cat_policies = _category_policies(r)
    if cat_policies:
        doc["x-policybook-category-policies"] = cat_policies
    ext += _record_extensions(r)
    doc["additionalProperty"] = ext
    doc["x-policybook-mapping"] = {"mapped": SCHEMA_ORG_MAPPING, "extension_names_prefix": "ext:",
                                   "note": ("ext: properties are this project's extension fields, not schema.org vocabulary. "
                                            "x-policybook-category-policies holds complete MerchantReturnPolicy nodes, one per "
                                            "category, meant to be linked from that category's offers.")}
    return doc


# ------------------------------------------------------------------------------------------------ validator
def _check_group(g: str, f: dict, text: str | None, out: list[str]) -> None:
    """One field group: its value has the shape the field allows, each quote is at its range, and the value is what the
    quotes say."""
    if f.get("value") not in (None, {}, []):
        try:
            check_value(g, f["value"])
        except (ValueError, TypeError, AttributeError) as exc:
            out.append(str(exc))
            return
    if f.get("source") != "text" or text is None:
        return
    bad_range = False
    for i, e in enumerate(f.get("evidence") or []):
        a, b = e.get("text_range") or (0, 0)
        if not e.get("quote") or text[a:b] != e["quote"]:
            out.append(f"{g}: evidence {i} quote is not at its text range")
            bad_range = True
    if not bad_range and f.get("status") == "stated" and f.get("evidence"):
        derived = extract._derive_from_quotes(g, [e["quote"] for e in f["evidence"]], text)
        if derived["status"] != "stated" or norm_value(g, derived["value"]) != norm_value(g, f.get("value")):
            out.append(f"{g}: the value does not match what its quotes say")


def _check_effective(r: dict, text: str | None, out: list[str]) -> None:
    """The effective date and its basis agree, and a date taken from the text is the date its quote states."""
    eff, basis = r.get("effective_from"), r.get("effective_from_basis")
    if basis not in ("page_text", "announcement", "entered_by_you", "unknown"):
        out.append("effective_from_basis must be page_text, announcement, entered_by_you or unknown (the day a text was added never counts)")
    if bool(eff) == (basis == "unknown"):
        out.append("effective_from and effective_from_basis disagree")
    if eff and basis in ("page_text", "announcement"):
        q = r.get("effective_quote") or {}
        a, b = q.get("text_range") or (0, 0)
        if not q.get("quote") or (text is not None and text[a:b] != q["quote"]) or extract.read_effective(q["quote"]).get("effective_from") != eff:
            out.append("effective_from is not the date its quote states")


def validate_record(r: Any, text_lookup: Callable[[str], str | None] | None = None) -> list[str]:
    """Shape problems plus the refusals: a value from the text without a quote, a value its quotes do not say, an effective
    date the text does not state, the day the text was added used as the effective date, and a warranty inside the return
    fields. A value the buyer entered needs no quote; it must have the shape its field allows.

    Quotes are checked against the page text: the record's own snapshot_text (which must hash to snapshot_digest) or the
    text saved in this workspace with that digest (text_lookup(digest) -> text or None). Quotes that cannot be checked
    are refused, never waved through."""
    if not isinstance(r, dict):
        return ["record is not an object"]
    out = list(problems(r))
    fields = r.get("fields") if isinstance(r.get("fields"), dict) else {}
    for k in fields:
        if k not in FIELD_GROUPS:
            out.append(f"field group {k!r} is not one of the 8 groups" + (" (warranty has its own entry)" if "warrant" in str(k).lower() else ""))
    text = r.get("snapshot_text") or None
    if text is not None and digest(text) != r.get("snapshot_digest"):
        out.append("snapshot_text does not match snapshot_digest")
    if text is None and text_lookup is not None and r.get("snapshot_digest"):
        text = text_lookup(r["snapshot_digest"])
    groups = {**{g: fields.get(g) for g in FIELD_GROUPS}, "warranty": r.get("warranty")}
    groups = {g: f for g, f in groups.items() if isinstance(f, dict)}
    if text is None and (any(f.get("evidence") for f in groups.values()) or r.get("effective_quote")):
        out.append("quotes cannot be checked: the record has no snapshot_text and no saved text has its snapshot_digest")
    for g, f in groups.items():
        _check_group(g, f, text, out)
    _check_effective(r, text, out)
    return sorted(set(out), key=out.index)


def validate_records(records: Any, text_lookup: Callable[[str], str | None] | None = None) -> dict:
    if isinstance(records, dict):
        records = records.get("records", [records]) if "records" in records else [records]
    res = []
    for i, r in enumerate(records or []):
        res.append({"index": i, "merchant_id": (r or {}).get("merchant_id") if isinstance(r, dict) else None,
                    "version": (r or {}).get("version") if isinstance(r, dict) else None, "problems": validate_record(r, text_lookup)})
    bad = [x for x in res if x["problems"]]
    return {"valid": not bad and bool(res), "checked": len(res), "invalid": len(bad), "results": res,
            "rule_version": RULE_VERSION, "empty": not res}


def verify_record_quotes(r: dict) -> list[str]:
    """Every evidence quote is exactly at its range in the snapshot (used by tests and the eval)."""
    bad = []
    text = r.get("snapshot_text") or ""
    for g in FIELD_GROUPS + ("warranty",):
        for e in entry(r, g).get("evidence", []):
            a, b = e["text_range"]
            if text[a:b] != e["quote"]:
                bad.append(f"{r['merchant_id']}/{g}: {e['quote'][:40]}")
    return bad


__all__ = ["affected", "apply_seller_note", "to_csv", "to_schema_org", "validate_record", "validate_records", "window_end",
           "field_view", "summarize", "exceptions", "norm_value", "extract"]
