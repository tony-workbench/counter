"""Return By rules. Pure functions: no storage, no network, no clock (today is passed in).

For each item line: the final action (request, ship or deliver), the last date, its certainty
(confirmed / conservative / to_confirm, core.reminders.CERTAINTY) and the rule path, with references to the exact
policy and order text relied on.

Rules, in order:
1. Category exclusions first: an item marked final sale, custom or another stated exclusion is checked against
   the non-returnable clauses before any window is computed.
2. The policy version in force on the purchase date (lookup is done by the caller), scope by channel and actual seller.
3. Window parameters: days, start event, whether the start day counts, calendar or business days, final action.
   A category exception overrides the default window. A parameter the text does not state is never filled with a
   guessed store default: every reading the text allows is computed. If the readings agree, the date is confirmed;
   if they differ, the earliest reading is a conservative reminder, never a confirmed deadline.
4. Membership and holiday extensions apply only as written. When the text does not say whether extensions stack,
   they are not stacked: both readings are shown and the item stays "to confirm".
5. Order-specific terms (a seller's note on the order) govern third-party listings when the marketplace policy says
   so; when they conflict with a merchant's general rule both are shown side by side and the earlier date is used.
6. Missing information gives "to confirm" plus a suggested early check date (a check date, not a deadline).
"""
from __future__ import annotations

import itertools
import json
import re
from datetime import date, timedelta
from typing import Any

from .dates import add_days, iso, parse_iso

RULE_VERSION = "returnby-rules-2026.12.17.1"
DEFAULT_DAYS_BEFORE = 3
DEFAULT_SHIP_BUFFER_DAYS = 5      # estimate for "must arrive by" windows; labeled as an estimate wherever shown
CHECK_AFTER_DAYS = 7               # suggested early check date for a missing deadline: anchor + 7 days, never earlier than today
ACTION_TEXT = {"request": "Request the return by", "ship": "Ship it back by", "deliver": "Must arrive at the merchant by"}
ACTION_SHORT = {"request": "request", "ship": "ship", "deliver": "arrive"}
ACTION_ORDER = {"deliver": 0, "ship": 1, "request": 2}   # on the same date, the strictest action first


# ---------------------------------------------------------------- order-specific terms
def parse_terms(text: str) -> dict:
    """Read a seller's order-specific return note. Unstated parameters stay None."""
    t = " ".join((text or "").split())
    low = t.lower()
    out = {"days": None, "day_type": None, "start_event": None, "first_day_counts": None, "final_action": None,
           "no_returns": False, "text": t}
    if re.search(r"\b(no returns|all sales (are )?final|cannot be returned|non-returnable)\b", low):
        out["no_returns"] = True
    m = re.search(r"within\s+(\d{1,3})\s+(calendar\s+|business\s+)?days?", low)
    if m:
        out["days"] = int(m.group(1))
        if m.group(2):
            out["day_type"] = m.group(2).strip()
    if re.search(r"(day after|following day).{0,40}(receive|receipt|delivery|delivered)|(receive|receipt|delivery|delivered).{0,30}"
                 r"(day after|following day)|day after .{0,30}counts as day 1", low):
        out["first_day_counts"] = False
        out["start_event"] = "delivery"
    if re.search(r"(day of (delivery|receipt)|delivery day|day you receive (it|the item)) (counts|is) (as )?day 1|including the day of (delivery|receipt)", low):
        out["first_day_counts"] = True
        out["start_event"] = "delivery"
    if out["start_event"] is None:
        if re.search(r"\b(receive|receipt|delivery|delivered|arrival)\b", low):
            out["start_event"] = "delivery"
        elif re.search(r"\b(purchase|order date|ordered)\b", low):
            out["start_event"] = "purchase"
    if re.search(r"\b(request|requests|requested|start (a|your) return|open a return)\b", low):
        out["final_action"] = "request"
    if re.search(r"\b(ship(ped|ping)? (it |them |the items? |your items? )?back|postmarked|(send|sent|mail|mailed) (it |them |the items? )?back|"
                 r"drop(ped)? off|hand(ed)? to the carrier)\b", low):
        out["final_action"] = "ship"
    if re.search(r"\b(must arrive|must be received|received by (us|the seller|our warehouse)|delivered to (us|our warehouse))\b", low):
        out["final_action"] = "deliver"
    return out


# ---------------------------------------------------------------- helpers
def _ev_policy(rec: dict, field: str, evs: list, why: str) -> list:
    out = []
    text = rec.get("snapshot_text") or ""
    for e in evs or []:
        a, b = (e.get("text_range") or [None, None])
        ok = a is not None and text[a:b] == e.get("quote") and bool(e.get("quote"))
        out.append({"kind": "policy", "field": field, "quote": e.get("quote", ""), "text_range": e.get("text_range"),
                    "source": e.get("source") or rec.get("source_url"), "version": rec.get("version"),
                    "merchant_id": rec.get("merchant_id"), "verified": ok, "why": why,
                    "permitted_use": rec.get("permitted_use", e.get("permitted_use", "public_record"))})
    return out


def _holiday_window(value: dict, order_date: date) -> tuple[bool, date | None]:
    """(applies, fixed deadline) for a holiday extension {purchase_from: MM-DD, purchase_to: MM-DD, fixed_deadline: MM-DD}."""
    try:
        fm, fd = map(int, value["purchase_from"].split("-"))
        tm, td = map(int, value["purchase_to"].split("-"))
        dm, dd = map(int, value["fixed_deadline"].split("-"))
    except (KeyError, TypeError, ValueError, AttributeError):     # a value is missing, is not text or is not MM-DD
        return False, None
    for y in (order_date.year, order_date.year - 1):
        start = date(y, fm, fd)
        end = date(y + (1 if (tm, td) < (fm, fd) else 0), tm, td)
        if start <= order_date <= end:
            dl = date(end.year + (1 if (dm, dd) < (tm, td) else 0), dm, dd)
            return True, dl
    return False, None


def _category_match(item: dict, exc: dict) -> bool:
    cat = (item.get("category") or "").lower()
    title = (item.get("title") or "").lower()
    names = [str(exc.get("category", "")).lower()] + [str(x).lower() for x in exc.get("examples", [])]
    if cat and cat in names:
        return True
    return any(n and re.search(r"\b" + re.escape(n.rstrip("s")) + r"s?\b", title) for n in names)


def _excluded_by(item: dict, exc: dict) -> str | None:
    """A category exception's stated exclusions ("Electronics: 15 days, excluding drones") take the item out of it."""
    cat = (item.get("category") or "").lower()
    title = (item.get("title") or "").lower()
    for x in exc.get("exclusions") or []:
        x = str(x).lower().strip()
        if x and (x == cat or _word_in(x.rstrip("s"), title)):
            return x
    return None


def _word_in(word: str, text: str) -> bool:
    """Whole-word match, plural allowed ("sock" in "wool socks", never in "socket")."""
    w = re.escape((word or "").lower().strip())
    return bool(w) and re.search(r"(?<![a-z0-9])" + w + r"(?:s|es)?(?![a-z0-9])", (text or "").lower()) is not None


def _scope_ok(exc: dict, item: dict, channel: str) -> bool:
    s = exc.get("seller", "any")
    c = exc.get("channel", "any")
    return (s in ("any", None) or s == item.get("seller", "first_party")) and (c in ("any", None) or c == channel)


def _nonreturnable_match(item: dict, entry: dict) -> str | None:
    label = str(entry.get("label", "")).lower()
    cats = [str(c).lower() for c in entry.get("categories", [])]
    cond = entry.get("condition")
    if cond == "opened" and not item.get("opened"):
        return None
    if item.get("final_sale") and "final sale" in label:
        return "item marked final sale"
    if item.get("custom") and ("custom" in label or "custom" in cats):
        return "custom item"
    cat = (item.get("category") or "").lower()
    title = (item.get("title") or "").lower()
    for c in cats:
        if c and (c == cat or (len(c) > 3 and _word_in(c.rstrip("s"), title))):
            return f"category '{c}'"
    if cond == "opened" and item.get("opened") and label and any(_word_in(w, title) or w == cat
                                                                 for w in label.replace("opened", "").split() if len(w) > 2):
        return f"opened item ({label})"
    return None


def _delivery_starts(item: dict, name: str) -> list:
    """Start events for a delivery-based window. Without a ship-to address, a delivery time stamped in another zone
    has one local date per plausible US time zone: each is a reading, so the earliest is used and the
    date is never confirmed under an assumed zone."""
    guess = item.get("delivered_zone_guess")
    if guess and len(guess.get("dates") or []) > 1:
        return [(f"{name} on {d} (local date in {', '.join(z)})", d) for d, z in sorted(guess["dates"].items())] \
            if isinstance(guess["dates"], dict) else [(f"{name} on {d}", d) for d in guess["dates"]]
    return [(name, item.get("delivered_on"))]


def check_date(item: dict, order: dict, today: date) -> date:
    anchor = parse_iso(item.get("delivered_on")) or parse_iso(item.get("expected_on")) or parse_iso(order.get("order_date")) or today
    return max(today, anchor + timedelta(days=CHECK_AFTER_DAYS))


# ---------------------------------------------------------------- the decision
def decide_item(item: dict, order: dict, policy: dict, terms: list, today: date, settings: dict | None = None) -> dict:
    """Decide one item line. When the order date is missing and more than one policy version may have been in force
    at purchase (policy["alternates"]), the item is decided under every candidate version and the results are combined:
    never a confirmed date under a guessed version."""
    alternates = policy.get("alternates") or []
    if not alternates or policy.get("record") is None:
        return _decide_one(item, order, policy, terms, today, settings)
    base = {k: v for k, v in policy.items() if k not in ("alternates", "version_note")}
    runs = [_decide_one(item, order, base, terms, today, settings)]
    for rec in alternates:
        runs.append(_decide_one(item, order, {**base, "record": rec}, terms, today, settings))
    return combine_versions(runs, item, order, policy, today, settings)


def combine_versions(runs: list, item: dict, order: dict, policy: dict, today: date, settings: dict | None = None) -> dict:
    """One item decided under several candidate policy versions (the purchase date is unknown).

    Same outcome under every version: that outcome stands (the version does not change it). Different dates: the
    earliest date is a conservative reminder and every reading is listed with its version. Different kinds of outcome
    (a date under one version, non-returnable or to confirm under another): to confirm."""
    settings = settings or {}
    out = json.loads(json.dumps(runs[0], default=str))
    versions = [r.get("policy_version") for r in runs]
    out["policy_versions_considered"] = versions
    out["refs"] = [ref for r in runs for ref in r["refs"]]
    reason = policy.get("version_note") or "the order date is missing and the policy changed near the purchase window"
    out["rule_path"] = [f"version {r.get('policy_version')}: " + " | ".join(r["rule_path"]) for r in runs] + \
                       [f"order date missing: {len(runs)} candidate policy versions ({', '.join(versions)}) compared"]
    sig = {(r["status"], r["final_action"], r["last_date"], r["certainty"], r.get("check_date")) for r in runs}
    missing_note = {"field": "order_date", "reason": reason, "ask": "Add the order date to get a confirmed deadline.", "blocking": False}
    out["missing"] = _missing_once(runs)
    if len(sig) == 1:
        out["missing"].append({**missing_note, "reason": reason + "; every candidate version gives the same result"})
        out["rule_path"].append("every candidate version gives the same result")
        return out
    dated = [r for r in runs if r.get("last_date") and r["status"] in ("open", "closed", "maybe_closed")]
    if len(dated) != len(runs):
        return _versions_differ_in_kind(out, runs, item, order, today, reason)
    return _earliest_version_date(out, runs, dated, item, today, settings, missing_note)


def _missing_once(runs: list) -> list:
    """Every missing-information note of the runs, each (field, reason) once, in first-seen order."""
    seen_m = set()
    missing = []
    for r in runs:
        for m in r["missing"]:
            key = (m.get("field"), m.get("reason"))
            if key not in seen_m:
                seen_m.add(key)
                missing.append(m)
    return missing


def _versions_differ_in_kind(out: dict, runs: list, item: dict, order: dict, today: date, reason: str) -> dict:
    """The candidate versions give different kinds of answer: to confirm, with a suggested check date."""
    cd = check_date(item, order, today)
    out.update(status="to_confirm", certainty="to_confirm", final_action=None, last_date=None, check_date=iso(cd),
               readings=[], ship_by_estimate=None)
    out["missing"].append({"field": "order_date", "reason": reason + "; the candidate versions give different kinds of answer "
                           "(" + ", ".join(f"{r.get('policy_version')}: {r['status']}" for r in runs) + ")",
                           "ask": "Add the order date.", "blocking": True})
    out["reminder_plan"] = {"due_date": iso(cd), "remind_on": iso(cd), "certainty": "to_confirm",
                            "title": f"Check the return deadline: {item.get('title')}"}
    out["rule_path"].append(f"to confirm: the candidate versions disagree; suggested check date {iso(cd)} (a check date, not a deadline)")
    return out


def _version_readings(runs: list) -> list:
    """Every reading of every run, labeled with its policy version, earliest first."""
    readings = []
    for r in runs:
        for x in r["readings"] or [{"label": "the rule", "date": r["last_date"], "action": r["final_action"]}]:
            readings.append({"label": f"version {r.get('policy_version')}: {x['label']}", "date": x["date"], "action": x["action"]})
    readings.sort(key=lambda x: (x["date"], x["label"]))
    return readings


def _earliest_version_date(out: dict, runs: list, dated: list, item: dict, today: date, settings: dict, missing_note: dict) -> dict:
    """Every candidate version gives a date and the dates differ: the earliest is a conservative reminder."""
    reason = missing_note["reason"]
    readings = _version_readings(runs)
    first = min(dated, key=lambda r: (r["last_date"], ACTION_ORDER.get(r["final_action"], 9)))
    for k in ("final_action", "last_date", "ship_by_estimate", "policy_version", "policy_url", "fees", "refund_processing", "conflicts"):
        out[k] = first.get(k)
    out["certainty"] = "conservative"
    out["readings"] = readings
    earliest = parse_iso(first["last_date"])
    latest = max(parse_iso(x["date"]) for x in readings)
    out["missing"].append({**missing_note, "reason": reason + f"; dates range from {iso(earliest)} to {iso(latest)}"})
    out["missing"].append({"field": "deadline", "reason": "not stated: which policy version was in force at purchase",
                           "ask": "Conservative reminder, not a confirmed deadline. Add the order date to confirm.", "blocking": False})
    out["rule_path"].append(f"readings differ across versions ({iso(earliest)} to {iso(latest)}); earliest used as a conservative reminder")
    if latest < today:
        out["status"] = "closed"
    elif earliest < today:
        out["status"] = "maybe_closed"
    else:
        out["status"] = "open"
    out["reminder_plan"] = None
    if out["status"] == "open":
        days_before = int(settings.get("days_before", DEFAULT_DAYS_BEFORE))
        act_day = parse_iso(out["ship_by_estimate"]["date"]) if out.get("ship_by_estimate") else earliest
        remind = max(today, act_day - timedelta(days=days_before))
        out["reminder_plan"] = {"due_date": iso(earliest), "remind_on": iso(remind), "certainty": "conservative",
                                "title": f"{item.get('title')}: {ACTION_SHORT[out['final_action']]} by {iso(earliest)}",
                                "days_before": days_before}
    return out


class _Decision:
    """One item line being decided under one policy record: what was given and the answer built so far."""

    def __init__(self, item: dict, order: dict, policy: dict, today: date, settings: dict) -> None:
        self.item, self.order, self.policy, self.today = item, order, policy, today
        self.days_before = int(settings.get("days_before", DEFAULT_DAYS_BEFORE))
        self.buffer_days = int(settings.get("ship_buffer_days", DEFAULT_SHIP_BUFFER_DAYS))
        rec = policy.get("record")
        self.rec: dict | None = rec
        self.channel: str = order.get("channel") or "online"
        self.out: dict[str, Any] = {
            "line_id": item.get("line_id"), "line_key": item.get("line_key"), "title": item.get("title"), "category": item.get("category"),
            "seller": item.get("seller", "first_party"), "seller_name": item.get("seller_name"), "delivered_on": item.get("delivered_on"),
            "package": item.get("package"), "price": item.get("price"), "qty": item.get("qty", 1),
            "status": "to_confirm", "final_action": None, "last_date": None, "certainty": "to_confirm", "readings": [],
            "rule_path": [], "refs": [], "missing": [], "conflicts": [], "check_date": None, "ship_by_estimate": None,
            "reminder_plan": None, "policy_version": rec.get("version") if rec else None,
            "policy_url": rec.get("source_url") if rec else None, "fees": [], "refund_processing": None}
        self.path: list[str] = self.out["rule_path"]
        self.refs: list[dict] = self.out["refs"]
        self.unknown: set[str] = set()          # window parameters the text does not state
        self.holiday_unknown = False            # a holiday extension may apply, but the purchase date is missing

    def to_confirm(self, reason: str, ask: str, field: str = "deadline") -> dict:
        """End as "to confirm": no date, the reason and the question, and a suggested check date."""
        out = self.out
        out["status"] = "to_confirm"
        out["certainty"] = "to_confirm"
        out["last_date"] = None
        cd = check_date(self.item, self.order, self.today)
        out["check_date"] = iso(cd)
        out["missing"].append({"field": field, "reason": reason, "ask": ask})
        out["reminder_plan"] = {"due_date": iso(cd), "remind_on": iso(cd), "certainty": "to_confirm",
                                "title": f"Check the return deadline: {self.item.get('title')}"}
        self.path.append(f"to confirm: {reason}; suggested check date {iso(cd)} (a check date, not a deadline)")
        return out


def _decide_one(item: dict, order: dict, policy: dict, terms: list, today: date, settings: dict | None = None) -> dict:
    """Decide one item line under one policy record.

    policy: {"service": "ok"|"down", "status": lookup status, "record": record or None, "pinned": version or None}
    terms: [{"text", "span", "source", "parsed"}] order-specific notes (from the order or added by the user)."""
    d = _Decision(item, order, policy, today, settings or {})
    for f in ("line", "delivered_on", "final_sale", "seller", "category", "custom", "opened", "expected_on"):
        if item.get("evidence", {}).get(f):
            d.refs.append({"kind": "order", "field": f, "text_range": item["evidence"][f]})
    parsed_terms = [t for t in terms or [] if t.get("parsed")]
    # policy service down: keep the order, never guess
    if policy.get("service") == "down":
        d.out["policy_state"] = "service_unavailable"
        return d.to_confirm("the policy data service is unavailable", "Your order is saved; add evidence if you have it. "
                            "Saved orders are re-checked when the policy service is switched back on; you can also press Re-check saved orders.", "policy")
    _policy_notes(d)
    # 1. exclusions first
    done = _exclusion(d, parsed_terms)
    if done is not None:
        return done
    # 2./3. window parameters
    param_sets, done = _window_parameters(d, parsed_terms)
    if done is not None:
        return done
    # 4. readings
    readings = _readings(d, param_sets)
    if not readings:
        return _no_start_date(d, param_sets)
    # membership and holiday extensions
    if d.rec is not None:
        readings, member_extra, member_stacks = _membership_extension(d, readings)
        readings = _holiday_extension(d, readings, member_extra, member_stacks)
    # 5. verify policy quotes; certainty
    return _settle(d, readings)


def _policy_notes(d: _Decision) -> None:
    """Say which policy version is used and note its fees and refund processing; without a record, the lookup status."""
    rec, policy, out = d.rec, d.policy, d.out
    if rec is None:
        out["policy_state"] = policy.get("status") or "no_policy"
        return
    d.path.append(f"policy {rec['merchant_id']} version {rec['version']} (in force {rec['effective_from'] or 'since a date not entered'} to "
                  f"{rec.get('effective_to') or 'now'}), scope {', '.join(rec.get('channel_scope', []))}")
    if policy.get("pinned") and policy["pinned"] != rec["version"]:
        out["missing"].append({"field": "policy_version", "reason": f"you asked for version {policy['pinned']}, but version "
                               f"{rec['version']} was in force on the purchase date", "ask": "The version in force at purchase is used.",
                               "blocking": False})
    if policy.get("version_note"):
        out["missing"].append({"field": "order_date", "reason": policy["version_note"], "ask": "Add the order date.", "blocking": False})
    fields = rec.get("fields", {})
    _return_fees(d, rec, fields.get("return_fees", {}))
    rm = fields.get("refund_method", {})
    if rm.get("status") == "stated" and (rm.get("value") or {}).get("processing"):
        out["refund_processing"] = rm["value"]["processing"]


def _return_fees(d: _Decision, rec: dict, fees: dict) -> None:
    """The stated restocking and mail-return fees that apply to the item."""
    if fees.get("status") != "stated":
        return
    item, out = d.item, d.out
    v = fees.get("value") or {}
    for r in v.get("restocking", []) or []:
        if _category_match(item, {"category": r.get("category", ""), "examples": []}) or \
                (r.get("category") and _word_in(r["category"].split()[-1].rstrip("s"), item.get("title") or "")):
            out["fees"].append({"kind": "restocking", "percent": r.get("percent"), "applies_if": r.get("category")})
    if v.get("mail_fee"):
        out["fees"].append({"kind": "mail_return_fee", "amount": v["mail_fee"], "note": "mail returns only"})
    d.refs.extend(_ev_policy(rec, "return_fees", fees.get("evidence"), "fees") if out["fees"] else [])


def _exclusion(d: _Decision, parsed_terms: list) -> dict | None:
    """Rule 1: the finished answer when the item is excluded from returns or its exclusion is unclear, else None."""
    item, rec, out = d.item, d.rec, d.out
    if not (item.get("final_sale") or item.get("custom") or rec is not None):
        return None
    nr = (rec or {}).get("fields", {}).get("non_returnable", {}) if rec else {}
    if nr.get("status") == "stated":
        for entry in nr.get("value") or []:
            why = _nonreturnable_match(item, entry)
            if why:
                return _excluded_by_policy(d, nr, entry, why)
    for t in parsed_terms:
        if t["parsed"]["no_returns"]:
            out.update(status="non_returnable", certainty="confirmed")
            d.path.append("order-specific terms say the item cannot be returned")
            d.refs.append({"kind": "terms", "field": "order_terms", "text_range": t["span"], "source": t["source"]})
            return out
    if item.get("final_sale") or item.get("custom"):
        what = "final sale" if item.get("final_sale") else "custom"
        return d.to_confirm(f"the item is marked {what}, and the policy does not say how {what} items are handled",
                            "Ask the merchant whether this item can be returned.", "exclusion")
    return None


def _excluded_by_policy(d: _Decision, nr: dict, entry: dict, why: str) -> dict:
    """The item matches a non-returnable clause of the policy."""
    out, refs = d.out, d.refs
    out.update(status="non_returnable", certainty="confirmed", final_action=None, last_date=None)
    d.path.append(f"exclusion checked first: {why} matches the non-returnable clause '{entry.get('label')}'")
    refs.extend(_ev_policy(d.rec, "non_returnable", nr.get("evidence"), "exclusion"))
    if not all(r["verified"] for r in refs if r["kind"] == "policy" and r["field"] == "non_returnable"):
        out["certainty"] = "conservative"
        out["missing"].append({"field": "evidence", "reason": "the exclusion quote could not be verified against the snapshot",
                               "ask": "Open the merchant page to confirm.", "blocking": False})
    return out


def _window_parameters(d: _Decision, parsed_terms: list) -> tuple[list, dict | None]:
    """Rules 2 and 3: (the parameter sets to compute, None), or ([], the finished "to confirm" answer)."""
    rec = d.rec
    general = None
    if rec is not None:
        general, done = _default_window(d, rec)
        if done is not None:
            return [], done
        general = _category_window(d, rec, general)
    third_party_governs = bool(rec is not None and any(s.endswith(":third_party") for s in rec.get("channel_scope", []))
                               and rec["fields"].get("return_window", {}).get("status") != "stated")
    if third_party_governs:
        d.refs.extend(_ev_policy(rec, "return_window", rec["fields"]["return_window"].get("evidence"),
                                 "marketplace: the seller's own terms govern"))
        d.path.append("third-party listing: the marketplace policy says the seller's order-specific terms govern")
    term_params = _term_parameters(parsed_terms)
    if third_party_governs or rec is None:
        return _terms_only(d, term_params)
    if general is None:
        return [], d.to_confirm("the policy does not state a return window for this item", "Add the receipt or contact the merchant.",
                                "return_window")
    param_sets = [("merchant policy", general)]
    if term_params is not None:
        _compare_terms_with_policy(d, general, term_params, param_sets)
    return param_sets, None


def _default_window(d: _Decision, rec: dict) -> tuple[dict | None, dict | None]:
    """(the policy's default window or None, the finished "to confirm" answer when the window cannot be used or None)."""
    rw = rec["fields"].get("return_window", {})
    if rw.get("status") == "stated" and rw.get("value"):
        general = dict(rw["value"])
        general["_refs"] = _ev_policy(rec, "return_window", rw.get("evidence"), "default window")
        return general, None
    if rw.get("status") == "conflicting":
        d.refs.extend(_ev_policy(rec, "return_window", rw.get("evidence"), "conflicting passages"))
        d.out["conflicts"].append({"kind": "policy_passages", "quotes": [e.get("quote") for e in rw.get("evidence", [])]})
        return None, d.to_confirm("two passages of the policy disagree about the return window",
                                  "Contact the merchant; both passages are shown.", "return_window")
    if rw.get("status") == "inaccessible":
        return None, d.to_confirm("the merchant's policy page could not be read", "Add the receipt or the order's return note, or contact the merchant.",
                                  "return_window")
    return None, None


def _category_window(d: _Decision, rec: dict, general: dict | None) -> dict | None:
    """The window after the first category exception that covers the item; `general` when none does."""
    cat_exc = rec["fields"].get("category_exceptions", {})
    if cat_exc.get("status") != "stated":
        return general
    for exc in cat_exc.get("value") or []:
        if not (_category_match(d.item, exc) and _scope_ok(exc, d.item, d.channel)):
            continue
        excluded = _excluded_by(d.item, exc)
        if excluded:
            d.path.append(f"category exception '{exc.get('category')}' does not apply: it excludes {excluded}")
            continue
        base = dict(general or {})
        for k in ("days", "start_event", "final_action", "day_type", "first_day_counts"):
            if exc.get(k) is not None:
                base[k] = exc[k]
        base["_refs"] = (general or {}).get("_refs", []) + _ev_policy(rec, "category_exceptions", cat_exc.get("evidence"),
                                                                      f"category exception: {exc.get('category')}")
        d.path.append(f"category exception '{exc.get('category')}' applies: {exc.get('days')} days, final action {exc.get('final_action')}")
        return base
    return general


def _term_parameters(parsed_terms: list) -> dict | None:
    """Window parameters from the first order-specific note that states a number of days."""
    for t in parsed_terms:
        p = t["parsed"]
        if p["days"]:
            return {"days": p["days"], "day_type": p["day_type"], "start_event": p["start_event"],
                    "first_day_counts": p["first_day_counts"], "final_action": p["final_action"],
                    "_refs": [{"kind": "terms", "field": "order_terms", "text_range": t["span"], "source": t["source"],
                               "why": "order-specific return terms"}]}
    return None


def _terms_only(d: _Decision, term_params: dict | None) -> tuple[list, dict | None]:
    """No policy window applies (no record, or the seller's own terms govern): only the order-specific terms count."""
    if term_params is None:
        if d.rec is None:
            return [], d.to_confirm("no policy record covers this merchant, region, channel and date",
                                    "Add the receipt or the order's return note, or contact the merchant.", "policy")
        return [], d.to_confirm("the marketplace says the seller's own terms govern, and this order has no seller return note yet",
                                "Add the seller's order-specific return note, or contact the seller.", "order_terms")
    if d.rec is None:
        d.path.append("no policy record; the order-specific terms are used")
    return [("order-specific terms", term_params)], None


def _compare_terms_with_policy(d: _Decision, general: dict, term_params: dict, param_sets: list) -> None:
    """Order-specific terms beside a merchant policy: note that they agree, or add them as a second, conflicting rule."""
    same = all(term_params.get(k) in (None, general.get(k)) for k in ("days", "start_event", "final_action"))
    if same:
        d.path.append("order-specific terms agree with the merchant policy")
        d.refs.extend(term_params["_refs"])
        return
    param_sets.append(("order-specific terms", term_params))
    d.out["conflicts"].append({"kind": "order_terms_vs_policy",
                               "general": {"days": general.get("days"), "start_event": general.get("start_event"),
                                           "final_action": general.get("final_action"),
                                           "quotes": [r["quote"] for r in general["_refs"] if r.get("quote")]},
                               "order": {k: term_params.get(k) for k in ("days", "start_event", "final_action", "day_type")},
                               "note": "Order-specific terms conflict with the general policy; both are shown and the earlier date is used."})
    d.path.append("order-specific terms conflict with the merchant policy: shown side by side, earlier date used")


def _readings(d: _Decision, param_sets: list) -> list:
    """Rule 4: every date the parameter sets allow, one reading per choice of each parameter the text leaves open."""
    readings = []
    for src, prm in param_sets:
        d.refs.extend(prm.get("_refs", []))
        if not prm.get("days"):
            continue
        readings.extend(_readings_of(d, src, prm))
    return readings


def _window_starts(d: _Decision, prm: dict) -> list:
    """(name, date) of every event the window may start at."""
    start_event = prm.get("start_event")
    if start_event is None:
        d.unknown.add("start event")
        return _delivery_starts(d.item, "delivery") + [("purchase", d.order.get("order_date"))]
    if start_event in ("delivery", "pickup"):
        return _delivery_starts(d.item, start_event)
    return [(start_event, {"purchase": d.order.get("order_date"), "ship": d.item.get("shipped_on")}.get(start_event))]


def _readings_of(d: _Decision, src: str, prm: dict) -> list:
    """The readings of one parameter set; each parameter it leaves open is noted as unknown."""
    unknown = d.unknown
    starts = _window_starts(d, prm)
    if d.item.get("delivered_zone_guess") and any(n.startswith(("delivery", "pickup")) for n, _ in starts):
        unknown.add("the ship-to time zone (no ship-to address; the delivery time was converted with each US time zone)")
    fdc = prm.get("first_day_counts")
    dt = prm.get("day_type")
    if fdc is None:
        unknown.add("whether the start day counts as day 1")
    if dt is None:
        unknown.add("calendar or business days")
    action = prm.get("final_action")
    if action is None:
        unknown.add("final action (request, ship or arrive)")
    readings = []
    for (ev_name, ev_date), f, dtype in itertools.product(starts, [False, True] if fdc is None else [fdc],
                                                          ["calendar", "business"] if dt is None else [dt]):
        sd = parse_iso(ev_date)
        if sd is None:
            continue
        label = f"{src}: {prm['days']} {dtype} days from {ev_name}, " + ("start day is day 1" if f else "the day after is day 1")
        readings.append({"label": label, "date": add_days(sd, int(prm["days"]), dtype, f), "action": action or "deliver",
                         "source": src})
    return readings


def _no_start_date(d: _Decision, param_sets: list) -> dict:
    """No reading could be computed: say which start date is missing."""
    item, order = d.item, d.order
    se = param_sets[0][1].get("start_event") if param_sets else None
    if se == "delivery" and not item.get("delivered_on"):
        if item.get("expected_on"):
            return d.to_confirm(f"not delivered yet (expected {item['expected_on']}); the window starts at delivery",
                                "Come back when it is delivered, or correct the delivery date.", "delivered_on")
        return d.to_confirm("the delivery date was not found; the window starts at delivery", "Add or correct the delivery date.",
                            "delivered_on")
    if se == "purchase" and not order.get("order_date"):
        return d.to_confirm("the order date was not found; the window starts at purchase", "Add the order date.", "order_date")
    return d.to_confirm("the start date of the window is missing", "Add the delivery or order date.", "start_date")


def _membership_extension(d: _Decision, readings: list) -> tuple[list, int, Any]:
    """(readings with the member's extra days added, the extra days, whether the policy says they stack)."""
    rec, order = d.rec, d.order
    mem = rec["fields"].get("membership_extension", {})
    member_extra, member_stacks = 0, None
    if mem.get("status") == "stated":
        tiers = [m for m in (mem.get("value") or []) if int(m.get("extra_days") or 0) > 0]
        mine = [t.lower() for t in (order.get("membership") or [])]
        tier = next((m for m in tiers if any(m["tier"].lower() in t or t in m["tier"].lower() for t in mine)), None)
        if tier is not None:
            member_extra, member_stacks = int(tier["extra_days"]), tier.get("stacks")
            d.refs.extend(_ev_policy(rec, "membership_extension", mem.get("evidence"), f"{tier['tier']} extra days"))
            d.path.append(f"membership {tier['tier']}: {member_extra} extra days on the window")
        elif tiers and order.get("membership") is None:
            d.out["missing"].append({"field": "membership", "reason": f"{tiers[0]['tier']} members get {tiers[0]['extra_days']} extra days",
                                     "ask": f"Are you a {tiers[0]['tier']} member? Say so and the date is recomputed.", "blocking": False})
    if member_extra:
        readings = [{**r, "date": r["date"] + timedelta(days=member_extra), "label": r["label"] + f" + {member_extra} member days"}
                    for r in readings]
    return readings, member_extra, member_stacks


def _holiday_extension(d: _Decision, readings: list, member_extra: int, member_stacks: Any) -> list:
    """The readings after a stated holiday extension, applied only as written."""
    rec, order = d.rec, d.order
    hol = rec["fields"].get("holiday_extension", {})
    if not (hol.get("status") == "stated" and hol.get("value")):
        return readings
    od = parse_iso(order.get("order_date"))
    hv = hol["value"]
    combine = hv.get("combine") or "not_stated"
    if od is None:
        d.out["missing"].append({"field": "order_date", "reason": "the holiday extension depends on the purchase date",
                                 "ask": "Add the order date.", "blocking": False})
        d.unknown.add("order date for the holiday extension")
        d.holiday_unknown = True   # the extension may apply: the normal-window date is not a confirmed deadline
        return readings
    applies, H = _holiday_window(hv, od)
    if not applies:
        return readings
    d.refs.extend(_ev_policy(rec, "holiday_extension", hol.get("evidence"), "holiday extension"))
    hols = [("holiday date", H)]
    if member_extra:
        if member_stacks is True:
            hols = [("holiday date + member days (stated to stack)", H + timedelta(days=member_extra))]
        elif member_stacks is None:
            hols.append(("holiday date + member days, if extensions stack", H + timedelta(days=member_extra)))
    new = _holiday_readings(d, readings, hols, combine)
    d.path.append(f"holiday extension applies (purchased {iso(od)}): deadline {iso(H)}, combine rule: {combine}")
    return new


def _holiday_readings(d: _Decision, readings: list, hols: list, combine: str) -> list:
    """The readings once the holiday dates are combined with the normal window the way the policy states."""
    action = readings[0]["action"]
    if combine == "later_of":
        return [{**r, "date": max(r["date"], h), "label": f"later of ({r['label']}) and {lab} {iso(h)}"}
                for r in readings for lab, h in hols]
    if combine == "replace":
        return [{"label": f"{lab} {iso(h)} (replaces the normal window)", "date": h, "action": action, "source": "holiday"}
                for lab, h in hols]
    new = [{"label": f"{lab} {iso(h)} only", "date": h, "action": action, "source": "holiday"} for lab, h in hols]
    for r in readings:
        for lab, h in hols[:1]:
            new.append({**r, "date": max(r["date"], h), "label": f"later of ({r['label']}) and {lab} {iso(h)}"})
    d.unknown.add("how the holiday date combines with the normal window")
    return new


def _settle(d: _Decision, readings: list) -> dict:
    """Rule 5: the last date, its certainty, the final action, today's status and the reminder."""
    out = d.out
    unverified = [r for r in d.refs if r["kind"] == "policy" and not r.get("verified")]
    dates_seen = sorted({r["date"] for r in readings})
    actions = {r["action"] for r in readings}
    earliest = dates_seen[0]
    latest = dates_seen[-1]
    action = "deliver" if "deliver" in actions else ("ship" if "ship" in actions else "request")
    confirmed = len(dates_seen) == 1 and len(actions) == 1 and "final action (request, ship or arrive)" not in d.unknown and not unverified \
        and not out["conflicts"] and not d.holiday_unknown
    out["final_action"] = action
    out["last_date"] = iso(earliest)
    out["certainty"] = "confirmed" if confirmed else "conservative"
    out["readings"] = [{"label": r["label"], "date": iso(r["date"]), "action": r["action"]} for r in
                       sorted(readings, key=lambda r: (r["date"], r["label"]))]
    if unverified:
        out["missing"].append({"field": "evidence", "reason": "a policy quote could not be verified against the stored snapshot",
                               "ask": "Open the merchant page to confirm.", "blocking": False})
    if not confirmed:
        what = sorted(d.unknown) or (["which rule governs"] if out["conflicts"] else ["the exact rule"])
        out["missing"].append({"field": "deadline", "reason": "not stated: " + ", ".join(what),
                               "ask": "Conservative reminder, not a confirmed deadline. Ask the merchant to confirm.", "blocking": False})
        d.path.append(f"readings differ ({iso(earliest)} to {iso(latest)}); earliest used as a conservative reminder")
    else:
        d.path.append(f"all readings agree: {ACTION_TEXT[action].lower()} {iso(earliest)}")
    if action == "deliver":
        sb = earliest - timedelta(days=d.buffer_days)
        out["ship_by_estimate"] = {"date": iso(sb), "buffer_days": d.buffer_days,
                                   "note": f"Estimated shipping buffer of {d.buffer_days} days; not from the policy."}
    return _status_today(d, earliest, latest, action)


def _status_today(d: _Decision, earliest: date, latest: date, action: str) -> dict:
    """Open, maybe closed or closed as of today, and the reminder for an open item."""
    out, today = d.out, d.today
    if latest < today:
        out["status"] = "closed"
    elif earliest < today:
        out["status"] = "maybe_closed"
        out["missing"].append({"field": "deadline", "reason": "the conservative date has passed, but a later reading is still open",
                               "ask": "Contact the merchant before deciding.", "blocking": False})
    else:
        out["status"] = "open"
    if out["status"] in ("open",):
        act_day = parse_iso(out["ship_by_estimate"]["date"]) if out["ship_by_estimate"] else earliest
        remind = max(today, act_day - timedelta(days=d.days_before))
        out["reminder_plan"] = {"due_date": iso(earliest), "remind_on": iso(remind), "certainty": out["certainty"],
                                "title": f"{d.item.get('title')}: {ACTION_SHORT[action]} by {iso(earliest)}", "days_before": d.days_before}
    return out


def summarize(items: list[dict]) -> dict:
    """Whole-order view: counts and the next action."""
    open_items = [i for i in items if i["status"] == "open" and i.get("last_date")]
    nxt = min(open_items, key=lambda i: i["last_date"]) if open_items else None
    counts = {}
    for i in items:
        counts[i["status"]] = counts.get(i["status"], 0) + 1
    return {"counts": counts, "next": {"line_id": nxt["line_id"], "title": nxt["title"], "action": nxt["final_action"],
                                       "date": nxt["last_date"], "certainty": nxt["certainty"]} if nxt else None}


def order_status(items: list[dict], service_down: bool) -> str:
    if service_down:
        return "incomplete"
    if not items:
        return "needs_input"
    if any(i["certainty"] != "confirmed" or i["status"] in ("to_confirm", "maybe_closed") for i in items):
        return "to_confirm"
    return "ok"


def answer_can_return(items: list[dict]) -> list[dict]:
    """Plain answers for "Can I still return my order?"."""
    return [{"line_id": i["line_id"], "title": i["title"], "answer": _can_return_answer(i)} for i in items]


def _can_return_answer(i: dict) -> str:
    """The plain answer for one decided item."""
    if i["status"] == "non_returnable":
        return "No: the policy lists it as non-returnable."
    if i["status"] == "closed":
        return f"No: the last day was {i['last_date']}."
    if i["status"] == "maybe_closed":
        return f"Maybe: the conservative date {i['last_date']} has passed; a later reading is open. Ask the merchant."
    if i["status"] == "open":
        lab = "confirmed" if i["certainty"] == "confirmed" else "conservative, not a confirmed deadline"
        return f"Yes: {ACTION_TEXT[i['final_action']].lower()} {i['last_date']} ({lab})."
    return f"Not known yet: check by {i['check_date']}." if i.get("check_date") else \
        "Not known yet" + (f": {i['missing'][0]['reason']}." if i.get("missing") else ".")
