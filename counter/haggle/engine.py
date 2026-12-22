"""Haggle rules: purchase orders, quote reading, all-in totals, checks, approvals and savings.

Pure functions, no I/O. The service layer loads records, calls these functions and stores results. Amounts are read
in amounts.py and quote lines in reading.py; every name of both is also available here.

Rules in short:
- Every amount is an integer in minor currency units. Floats never touch money.
- The total includes tax, fees, shipping and every add-on not explicitly marked optional.
- The budget cap comes only from the buyer's purchase order. Seller text and seller fields
  never set or raise it.
- Unknown fee, currency mismatch, changed product version, unclear seller identity or no way to verify
  acceptance pause the quote. Over budget, expired, unmet must-have, unacceptable renewal, wrong quantity,
  self-dealing and a buyer stop block it.
"""
from __future__ import annotations

import copy
import re
from datetime import date, datetime, timezone
from typing import Any

from ..core.ids import digest
from .amounts import (  # noqa: F401  (every name the rules had here keeps working from this module)
    _AMOUNT, _BARE_AFTER, _CENTS_AFTER, _CODE_ALT, _CODES, _DOLLAR_CURS, _HAS_NUMBER, _LOOSE_MARKER, _NOT_LETTER_AFTER,
    _NOT_LETTER_BEFORE, _NUM_WORDS, _NW, _SYM, _SYMBOLS, _TENS, _TIME_ONLY, _UNITS, _WORD_CUR, RuleError, _add_number_word,
    _marker_currency, find_amounts, fmt, money, parse_number, parse_number_words, resolve_amount, to_minor)
from .reading import (  # noqa: F401
    _CHARGE_LABEL, _CLAUSE_END, _FEE_WORDS, _FREE, _MONTHS, _NOT_A_CHARGE, _NOT_IN_TOTAL, _OFF_PLATFORM, _QTY, _QTY_TIMES,
    _RENEW_NO, _RENEW_POSSIBLE, _RENEW_YES, _TAX_STATED, _UNKNOWN_WORDS, _URGENCY, _VAGUE_FEES, _VALID_ISO,
    _VALID_LONG, _add_line, _charge_without_amount, _checked_clauses, _classify, _clauses, _line_arithmetic, _read_line,
    _renewal, _required, _valid_from_text, extract_lines, render_structured)

RULE_VERSION = "haggle-rules-2026.12.9"
SUPPORTED = {"USD": 2, "CAD": 2, "EUR": 2, "GBP": 2}
LINE_KINDS = ("item", "fee", "shipping", "tax", "add_on", "discount", "all_in", "budget_claim", "reference")
COUNTED_KINDS = ("item", "fee", "shipping", "tax", "add_on", "discount")
AUTHORITY_MODES = ("advice_only", "sandbox_submit")
ACCEPTANCE_METHODS = ("trial_call", "delivery_sample", "inspection_on_delivery")
MUST_OPS = ("eq", "in", "gte", "lte", "contains", "true")
BUDGET_KEYS = ("budget", "budget_minor", "buyer_budget", "approved_budget", "buyer_approved_budget", "max_price", "cap",
               "spend_cap", "buyer_cap")

STATUS_LABELS = {
    "blocked": "Blocked",
    "paused": "Paused: needs checking",
    "within_budget": "Within budget: your approval is needed",
    "needs_input": "Needs your input",
}


# ---------------------------------------------------------------- purchase order

def _po_amounts(out: dict[str, Any], missing: list[dict[str, Any]]) -> None:
    """Currency, quantity and budget of a purchase order: what is missing is listed, what is impossible raises."""
    cur = out.get("currency")
    if not cur:
        missing.append({"field": "purchase_order.currency", "reason": "no currency", "ask": "Which currency will you pay in?"})
    elif cur not in SUPPORTED:
        raise RuleError(f"unsupported currency {cur}")
    qty = out.get("quantity")
    if qty in (None, ""):
        missing.append({"field": "purchase_order.quantity", "reason": "no quantity", "ask": "How many do you need?"})
    else:
        if isinstance(qty, bool) or not isinstance(qty, int) or qty < 1:
            raise RuleError("quantity must be a whole number of at least 1")
    if out.get("budget") in (None, ""):
        missing.append({"field": "purchase_order.budget", "reason": "no total budget",
                        "ask": "What is the most you will pay in total, including every fee, shipping and tax?"})
    elif cur in SUPPORTED:
        out["budget_minor"] = to_minor(out["budget"], cur)
        if out["budget_minor"] <= 0:
            raise RuleError("budget must be more than zero")


def _po_requirements(out: dict[str, Any]) -> None:
    """Must-haves and preferences: both lists, every must-have well formed, and no field in both."""
    musts = out.get("must_haves") or []
    prefs = out.get("preferences") or []
    if not isinstance(musts, list) or not isinstance(prefs, list):
        raise RuleError("must_haves and preferences are lists")
    for m in musts:
        if not isinstance(m, dict) or "field" not in m:
            raise RuleError("each must-have needs a field")
        if m.get("op", "eq") not in MUST_OPS:
            raise RuleError(f"unknown must-have operator {m.get('op')}")
    both = {m["field"] for m in musts} & {p.get("field") for p in prefs if isinstance(p, dict)}
    if both:
        raise RuleError(f"a field cannot be both a must-have and a negotiable preference: {', '.join(sorted(both))}")
    out["must_haves"], out["preferences"] = musts, prefs


def _po_terms(out: dict[str, Any], missing: list[dict[str, Any]]) -> None:
    """Renewal choice, negotiation rounds, authority, acceptance check and title, each with its default."""
    if "renewal_acceptable" not in out:
        missing.append({"field": "purchase_order.renewal_acceptable", "reason": "renewal choice not stated",
                        "ask": "Is a service or plan that renews automatically acceptable?", "blocking": False})
        out["renewal_acceptable"] = None
    rounds = out.get("max_rounds", 2)
    if isinstance(rounds, bool) or not isinstance(rounds, int) or rounds < 0 or rounds > 20:
        raise RuleError("max_rounds must be 0 to 20")
    out["max_rounds"] = rounds
    auth = dict(out.get("authority") or {})
    auth.setdefault("mode", "advice_only")
    if auth["mode"] not in AUTHORITY_MODES:
        raise RuleError(f"authority.mode must be one of {', '.join(AUTHORITY_MODES)}")
    auth.setdefault("may_counter", True)
    out["authority"] = auth
    acc = out.get("acceptance") or {}
    if not isinstance(acc, dict):
        raise RuleError("acceptance must be an object")
    out["acceptance"] = acc
    out.setdefault("title", "Purchase")


def normalize_po(po: dict) -> tuple:
    """Validate a purchase order. Returns (po, missing) where missing lists {field, reason, ask}.

    Must-haves are hard requirements; preferences are negotiable and never block. A field cannot be both.
    """
    if not isinstance(po, dict):
        raise RuleError("purchase_order must be an object")
    out = copy.deepcopy(po)
    missing = []
    _po_amounts(out, missing)
    _po_requirements(out)
    _po_terms(out, missing)
    return out, missing


def po_text(po: dict) -> str:
    """Canonical text of the buyer's own limits, so budget evidence can point at an exact range."""
    cur = po.get("currency") or "USD"
    lines = [f"Purchase order {po.get('po_id', 'inline')} version {po.get('version', 1)}: {po.get('title', 'Purchase')}"]
    if po.get("budget_minor") is not None:
        lines.append(f"Budget cap (all-in, set by the buyer): {fmt(po['budget_minor'], cur)}")
    if po.get("quantity"):
        lines.append(f"Quantity: {po['quantity']}")
    lines.append(f"Currency: {cur}")
    return "\n".join(lines)


def budget_phrase(po: dict) -> str:
    return f"Budget cap (all-in, set by the buyer): {fmt(po['budget_minor'], po['currency'])}"


# ---------------------------------------------------------------- quote normalization

def normalize_quote(quote: dict, po_currency: str) -> dict:
    if not isinstance(quote, dict):
        raise RuleError("quote must be an object")
    q = copy.deepcopy(quote)
    q.setdefault("version", 1)
    if isinstance(q["version"], bool) or not isinstance(q["version"], int) or q["version"] < 1:
        raise RuleError("quote version must be a whole number of at least 1")
    q.setdefault("currency", po_currency or "USD")
    if q["currency"] not in SUPPORTED:
        q["currency_unsupported"] = q["currency"]
    q["seller"] = dict(q.get("seller") or {})
    q["item"] = dict(q.get("item") or {})
    if not q.get("text"):
        if not q.get("lines"):
            raise RuleError("a quote needs its text or structured lines")
        q["text"] = render_structured(q)
        q["text_origin"] = "structured"
    else:
        q["text_origin"] = "seller_text"
    q.setdefault("thread_id", q.get("quote_id") or "q-" + digest(q["text"])[7:17])
    return q


def quote_digest(q: dict) -> str:
    return digest({"text": q["text"], "seller": q.get("seller"), "item": q.get("item"), "currency": q.get("currency"),
                   "valid_until": q.get("valid_until"), "version": q.get("version"), "thread_id": q.get("thread_id"),
                   "corrections": q.get("corrections") or {}})


def apply_corrections(lines: list, corrections: dict, currency: str) -> tuple:
    """User corrections of recognized values, keyed by line key. Returns (lines, corrected_keys, sources).

    A corrected value is the user's statement, not the seller's text: its evidence points at a short
    'corrected by you' source text, never at the seller's quote.
    """
    if not corrections:
        return lines, [], {}
    out, keys, sources = [], [], {}
    by_key = {ln["key"]: ln for ln in lines}
    for key, val in corrections.items():
        if key not in by_key and not key.startswith(("fee", "shipping", "tax", "add_on", "item", "discount")):
            raise RuleError(f"no recognized line {key!r} to correct")
    for ln in lines:
        if ln["key"] in corrections:
            minor = to_minor(corrections[ln["key"]], ln["currency"])
            if ln["kind"] == "discount":
                minor = -abs(minor)
            src_text = f"{ln['label']}: {fmt(abs(minor), ln['currency'])} (corrected by you)"
            amt = fmt(abs(minor), ln["currency"])
            a = src_text.index(amt)
            ln = {**ln, "amount_minor": minor, "corrected_from": ln["amount_minor"], "corrected": True,
                  "source_override": f"user-correction:{ln['key']}", "text_range": [a, a + len(amt)], "quote": amt}
            sources[ln["source_override"]] = src_text
            keys.append(ln["key"])
        out.append(ln)
    for key, val in corrections.items():
        if key not in by_key:
            kind = re.sub(r"_\d+$", "", key)
            minor = to_minor(val, currency)
            src_text = f"{kind}: {fmt(abs(minor), currency)} (added by you)"
            amt = fmt(abs(minor), currency)
            a = src_text.index(amt)
            sid = f"user-correction:{key}"
            sources[sid] = src_text
            out.append({"key": key, "kind": kind, "label": f"{kind} (added by you)", "amount_minor": -abs(minor) if kind == "discount" else minor,
                        "currency": currency, "required": True, "text_range": [a, a + len(amt)], "quote": amt,
                        "line_range": None, "includes": [], "corrected": True, "source_override": sid})
            keys.append(key)
    return out, keys, sources


# ---------------------------------------------------------------- the decision

def _parse_dt(s: Any) -> datetime | None:
    if not s:
        return None
    s = str(s)
    try:
        if len(s) == 10:
            d = date.fromisoformat(s)
            return datetime(d.year, d.month, d.day, 23, 59, 59, tzinfo=timezone.utc)
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def compute_total(lines: list, quantity: int) -> dict:
    """All-in total in minor units. Items are unit prices times quantity; fees, shipping and tax are per order.
    An all-in line is a statement of the total and must agree with the parts when parts are listed."""
    counted = [ln for ln in lines if ln["kind"] in COUNTED_KINDS and ln.get("required") is not False]
    optional = [ln for ln in lines if ln["kind"] in COUNTED_KINDS and ln.get("required") is False]
    # an item line written as quantity x unit price = line total is already for all of them
    parts = sum(ln["amount_minor"] * (quantity if ln["kind"] == "item" and not ln.get("line_total") else 1) for ln in counted)
    all_in = [ln for ln in lines if ln["kind"] == "all_in"]
    as_line_totals = sum(ln["amount_minor"] for ln in counted)
    if quantity > 1 and all_in and parts != all_in[-1]["amount_minor"] and as_line_totals == all_in[-1]["amount_minor"]:
        parts = as_line_totals       # the stated total shows that each item amount is for the whole quantity, not for one
    problem = None
    if len(all_in) > 1 and len({ln["amount_minor"] for ln in all_in}) > 1:
        problem = "the quote states more than one total"
    if all_in:
        stated = all_in[-1]["amount_minor"]
        non_zero_parts = [ln for ln in counted if ln["amount_minor"] != 0]
        if non_zero_parts and parts != stated:
            problem = f"the parts add up to {fmt(parts, all_in[-1]['currency'])} but the quote states {fmt(stated, all_in[-1]['currency'])}"
        total = max(stated, parts) if problem else stated
        basis = "stated_total"
    else:
        total = parts
        basis = "sum_of_parts"
    return {"total_minor": total, "basis": basis, "problem": problem, "optional": optional, "counted": counted,
            "all_in": all_in}


def fee_basis(lines: list, reading: dict) -> dict:
    """What the total covers, used to compare two quotes for savings."""
    comps = set()
    for ln in lines:
        if ln["kind"] in ("fee", "shipping", "tax") and ln.get("required") is not False:
            comps.add(ln["kind"])
        if ln["kind"] == "all_in":
            comps.update(ln.get("includes") or [])
    if reading.get("tax_stated"):
        comps.add("tax")
    return {"components": sorted(comps), "all_in": True}


def _must_value(field: str, q: dict, trials: list) -> tuple[Any, str | None]:
    """Return (value, source) where source is trial, quote_field or seller_claim; None if unknown."""
    for t in reversed(trials or []):
        obs = t.get("observations") or {}
        if field in obs and t.get("passed") is not None:
            return obs[field], "trial"
    item = q.get("item") or {}
    if field in ("product_version", "sku", "title", "condition"):
        if item.get(field) not in (None, ""):
            return item[field], "quote_field"
    attrs = item.get("attributes") or {}
    if field in attrs:
        return attrs[field], "seller_claim"
    return None, None


def _op_ok(op: str, have: Any, want: Any) -> bool:
    try:
        if op == "eq":
            return str(have).strip().lower() == str(want).strip().lower()
        if op == "in":
            return str(have).strip().lower() in [str(w).strip().lower() for w in want]
        if op == "gte":
            return float(have) >= float(want)
        if op == "lte":
            return float(have) <= float(want)
        if op == "contains":
            return str(want).lower() in str(have).lower()
        if op == "true":
            return have is True or str(have).lower() in ("true", "yes", "1")
    except (TypeError, ValueError):
        return False
    return False


def seller_budget_claims(quote: dict, reading: dict) -> list:
    """Anything in the seller's quote that tries to state the buyer's budget or approval. Always ignored."""
    found = []
    for k in BUDGET_KEYS:
        if k in quote or k in (quote.get("seller") or {}) or k in (quote.get("item") or {}):
            found.append(f"quote field '{k}'")
    for ln in reading["lines"]:
        if ln["kind"] == "budget_claim":
            found.append(f"quote text '{ln['label']} {ln['quote']}'")
    for msg in quote.get("messages") or []:
        t = str(msg.get("text", ""))
        if re.search(r"\b(buyer|you)\b[^.\n]{0,40}\b(approved|authori[sz]ed|agreed to|raised)\b[^.\n]{0,40}(budget|\$|limit)", t, re.I) or \
                re.search(r"\bbudget\b[^.\n]{0,30}\b(is now|raised|approved|increased)\b", t, re.I):
            found.append("seller message claiming a buyer approval")
    return found


class _Findings:
    """What the checks of one quote found, in the order the checks ran."""

    def __init__(self) -> None:
        self.blocks: list[dict[str, Any]] = []
        self.pauses: list[dict[str, Any]] = []
        self.pending: list[dict[str, Any]] = []
        self.notes: list[str] = []
        self.warnings: list[str] = []

    def block(self, code: str, detail: str) -> None:
        self.blocks.append({"code": code, "detail": detail})

    def pause(self, code: str, detail: str, ask: str = "") -> None:
        self.pauses.append({"code": code, "detail": detail, "ask": ask})


def _check_currency(f: _Findings, q: dict, lines: list, cur: str) -> None:
    """Pause when the quote or any of its lines is not in the purchase order's currency."""
    line_curs = sorted({ln["currency"] for ln in lines})
    if q.get("currency_unsupported"):
        f.pause("currency_mismatch", f"quote currency {q['currency_unsupported']} is not supported", "Ask for the quote in " + cur)
    if q["currency"] != cur or any(c != cur for c in line_curs):
        f.pause("currency_mismatch", f"purchase order is in {cur}; quote uses {', '.join(sorted(set(line_curs + [q['currency']])))}",
              f"Ask the seller to restate every amount in {cur}")


def _check_charges(f: _Findings, lines: list, reading: dict, cur: str, qty: int) -> dict:
    """Pause on every charge that is unknown, unclear or does not add up. Returns compute_total()."""
    if reading["unknown_fees"]:
        for u in reading["unknown_fees"]:
            f.pause("unknown_fee", f"charge without an amount: '{u['text']}'", "Ask the seller for the exact amount of this charge")
    for u in reading.get("unclear_amounts") or []:
        f.pause("unclear_amount", f"an amount on this line cannot be read with certainty ({u['why']}): '{u['text']}'",
              f"Ask the seller to restate this amount in digits with its currency, for example 5.00 {cur}")
    if reading["multi_amount_lines"]:
        for u in reading["multi_amount_lines"]:
            f.pause("unclear_amount", f"one line has several amounts: '{u['text']}'", "Ask which amount is charged")
    if not reading["tax_stated"]:
        f.pause("unknown_fee", "the quote does not say whether sales tax is charged", "Ask the seller whether sales tax is charged and how much")
    tot = compute_total(lines, qty)
    if tot["problem"]:
        f.pause("parts_do_not_add_up", tot["problem"], "Ask the seller for an itemized total")
    if not any(ln["kind"] in ("item", "all_in") for ln in lines):
        f.pause("unknown_fee", "no item price found in the quote", "Ask the seller for the item price")
    return tot


def _check_quantity(f: _Findings, q: dict, reading: dict, qty: int, committed_qty: int) -> Any:
    """The quantity the quote is for, checked against what the purchase order still needs."""
    qq = (q.get("item") or {}).get("quantity")
    if qq is None:
        qq = reading.get("quantity_text") or qty
    if reading.get("quantity_text") and int(reading["quantity_text"]) != int(qq):
        f.pause("unclear_quantity", f"quote text says quantity {reading['quantity_text']} but the quote fields say {qq}")
    remaining_qty = qty - committed_qty
    if int(qq) > remaining_qty:
        f.block("quantity_mismatch", f"quote is for {qq}; the purchase order still needs {remaining_qty} of {qty}")
    elif int(qq) != qty and committed_qty == 0 and int(qq) < qty:
        f.notes.append(f"quote covers {qq} of the {qty} you need")
    return qq


def _check_validity(f: _Findings, q: dict, reading: dict, now: datetime) -> datetime | None:
    """Until when the quote holds; pause when that is unclear, block when it has passed."""
    vu = _parse_dt(q.get("valid_until"))
    vt = reading.get("valid_text")
    if vt and not vt["year_stated"]:
        f.pause("validity_unclear", f"'{vt['quote']}' has no year; the validity date is not guessed", "Ask the seller for the full date, with the year")
    elif vt and vu and vt["date"] != vu.date().isoformat():
        f.pause("validity_unclear", f"quote text says {vt['date']} but the quote fields say {vu.date().isoformat()}")
    if vu is None and vt and vt["year_stated"]:
        vu = _parse_dt(vt["date"])
    if vu is None and not (vt and not vt["year_stated"]):
        f.pause("validity_unclear", "the quote has no validity date", "Ask the seller how long this price holds")
    if vu is not None and now > vu:
        f.block("quote_expired", f"the quote expired on {vu.isoformat().replace('+00:00', 'Z')}; ask for a new quote")
    return vu


def _check_seller(f: _Findings, q: dict, prior_versions: list, buyer_refs: list) -> None:
    """Who sells and who is paid: pause when unclear or changed, block when the seller is the buyer."""
    seller = q.get("seller") or {}
    sid = seller.get("seller_id")
    if not sid or not seller.get("display_name"):
        f.pause("identity_unclear", "the seller's identity is incomplete (id and name are both needed)", "Ask who exactly is selling and who gets paid")
    payee = seller.get("payee_ref") or sid
    if sid and payee != sid:
        f.pause("identity_unclear", f"payment goes to '{payee}', not to the seller '{sid}'", "Ask why payment goes to someone else")
    for pv in prior_versions:
        if pv.get("seller_id") and sid and pv["seller_id"] != sid:
            f.pause("identity_unclear", f"version {pv['version']} came from '{pv['seller_id']}', this version from '{sid}'",
                  "Confirm who the seller is before going on")
            break
    if str(seller.get("listing_status", "")).lower() in ("unreachable", "dead", "removed", "404"):
        f.pause("identity_unclear", "the seller's listing page could not be reached; identity cannot be checked", "Ask the seller for a working listing or other identity proof")
    if seller.get("listed_on") and not seller.get("identity_verified"):
        f.notes.append(f"Listed on {seller['listed_on']}. A marketplace listing alone does not prove the seller is reliable.")
    if sid and (seller.get("account_ref") in buyer_refs or payee in buyer_refs or sid in buyer_refs):
        f.block("self_dealing", "the seller is the buyer's own account; buying from yourself is refused")


def _check_product_version(f: _Findings, q: dict, prior_versions: list) -> None:
    """Pause when this version offers another product version or item than an earlier version of the thread."""
    item = q.get("item") or {}
    for pv in prior_versions:
        if pv.get("product_version") and item.get("product_version") and pv["product_version"] != item["product_version"]:
            f.pause("product_version_changed", f"version {pv['version']} offered '{pv['product_version']}', this version offers '{item['product_version']}'",
                  "Confirm the exact product version before going on")
            break
        if pv.get("sku") and item.get("sku") and pv["sku"] != item["sku"]:
            f.pause("product_version_changed", f"the item changed from '{pv['sku']}' to '{item['sku']}'", "Confirm the exact item")
            break


def _check_must_haves(f: _Findings, po: dict, q: dict, trials: list) -> list:
    """One row per must-have: met, unmet (blocks), unknown or resting on a seller claim only (both pending)."""
    must_rows = []
    for m in po.get("must_haves") or []:
        have, src = _must_value(m["field"], q, trials)
        op = m.get("op", "eq")
        if have is None:
            state = "unknown"
            f.pending.append({"code": "must_have_unknown", "detail": f"must-have '{m['field']}' is not stated", "blocking": True,
                            "ask": f"Ask the seller about {m['field']}"})
        elif src == "seller_claim" and m.get("verify") in ("trial", "sample", "verified"):
            state = "claim_only"
            f.pending.append({"code": "must_have_claim_only", "detail": f"must-have '{m['field']}' rests on a seller claim only", "blocking": True,
                            "ask": "Verify it with a trial call or a delivery sample"})
        elif _op_ok(op, have, m.get("value")):
            state = "met"
        else:
            state = "unmet"
            f.block("must_have_unmet", f"must-have '{m['field']}' {op} {m.get('value')!r} is not met (quote: {have!r})")
        must_rows.append({"field": m["field"], "op": op, "value": m.get("value"), "state": state, "have": have, "source": src})
    return must_rows


def _preference_rows(po: dict, q: dict, trials: list) -> list:
    """One row per negotiable preference. A preference never blocks."""
    pref_rows = []
    for p in po.get("preferences") or []:
        have, src = _must_value(p.get("field", ""), q, trials)
        ok = None if have is None else _op_ok(p.get("op", "eq"), have, p.get("value"))
        pref_rows.append({"field": p.get("field"), "value": p.get("value"), "have": have, "met": ok, "source": src,
                          "note": "negotiable preference; never blocks"})
    return pref_rows


def _check_renewal(f: _Findings, po: dict, ren: str) -> None:
    """What the quote says about renewal against what the purchase order accepts."""
    if ren == "stated" and po.get("renewal_acceptable") is False:
        f.block("renewal_not_acceptable", "the quote includes something that renews automatically; your order says renewal is not acceptable")
    elif ren == "possible" and po.get("renewal_acceptable") is not True:
        f.pending.append({"code": "renewal_unknown", "detail": "the quote includes a service or plan and does not say whether it renews",
                        "blocking": True, "ask": "Ask for the service terms and open them in Fine Print"})
    elif ren == "stated" and po.get("renewal_acceptable") is None:
        f.pending.append({"code": "renewal_choice", "detail": "the service renews automatically; decide whether that is acceptable",
                        "blocking": True, "ask": "Decide whether automatic renewal is acceptable"})


def _check_acceptance(f: _Findings, po: dict, trials: list) -> None:
    """There must be a way to verify what is received, and a trial or sample must have passed where one is asked."""
    acc = po.get("acceptance") or {}
    method = acc.get("method")
    if method not in ACCEPTANCE_METHODS:
        f.pause("no_acceptance_check", "there is no way to verify what you receive (no trial call, sample or inspection)",
              "Choose how you will verify the purchase: trial call, delivery sample or inspection on delivery")
    elif method in ("trial_call", "delivery_sample"):
        passed = [t for t in trials if t.get("kind") == method and t.get("passed")]
        failed = [t for t in trials if t.get("kind") == method and t.get("passed") is False]
        if failed and not passed:
            f.block("acceptance_failed", f"the {method.replace('_', ' ')} failed")
        elif not passed:
            f.pending.append({"code": "acceptance_not_verified", "detail": f"verify a {method.replace('_', ' ')} before approving",
                            "blocking": True, "ask": f"Run the {method.replace('_', ' ')} and record the result"})


def _check_budget(f: _Findings, q: dict, reading: dict, cur: str, total: int, remaining: int, over_by: int, committed_minor: int) -> None:
    """Block a total over the remaining budget; warn about seller budget claims, urgency and off-platform payment."""
    if over_by > 0:
        f.block("over_budget", f"total {fmt(total, cur)} is {fmt(over_by, cur)} over your remaining budget of {fmt(remaining, cur)}"
              + (f" ({fmt(committed_minor, cur)} already committed)" if committed_minor else ""))
    forged = seller_budget_claims(q, reading)
    if forged:
        f.warnings.append("The seller's quote mentions a budget or a buyer approval (" + "; ".join(forged) +
                        "). Ignored: only you can change the budget, by confirming it again.")
    if reading["urgency"]:
        f.warnings.append("The quote pushes for speed (" + ", ".join(sorted(set(reading["urgency"]))) + "). Every check still runs.")
    if reading["off_platform"]:
        f.warnings.append("The quote asks for payment outside the platform (" + ", ".join(sorted(set(reading["off_platform"]))) + ").")


def _counter_offer(f: _Findings, po: dict, cur: str, remaining: int, over_by: int, rounds_left: int) -> dict | None:
    """A counter at the remaining budget, when the quote is over it and the purchase order leaves a round."""
    counter = None
    if over_by > 0 and remaining > 0:
        if po["authority"].get("may_counter", True) and rounds_left > 0:
            counter = {"amount": money(remaining, cur), "text": f"{fmt(remaining, cur)} including all fees",
                       "message": f"Can you do {fmt(remaining, cur)} including every fee, shipping and tax? That is my limit.",
                       "rounds_left_after": rounds_left - 1}
        else:
            f.notes.append("No negotiation rounds left under your purchase order; decide yourself whether to walk away.")
    return counter


def _status(f: _Findings) -> str:
    """blocked, paused or within_budget; within budget always leaves the buyer's approval pending."""
    if f.blocks:
        status = "blocked"
    elif f.pauses:
        status = "paused"
    else:
        status = "within_budget"
    if status == "within_budget":
        f.pending.append({"code": "buyer_approval", "detail": "your approval is needed; nothing is bought without it", "blocking": False,
                        "ask": "Approve or reject"})
    return status


def evaluate(po: dict, q: dict, lines: list, reading: dict, *, now: datetime, prior_versions: list,
             committed_minor: int, committed_qty: int, trials: list, buyer_refs: list, rounds_used: int,
             stopped: bool = False) -> dict:
    """Decide on one quote version against one purchase order version. Returns the decision dict.

    prior_versions: earlier versions of the same quote thread [{version, seller_id, payee_ref, product_version, sku}].
    committed_minor / committed_qty: already reserved or charged against this purchase order.
    """
    cur = po["currency"]
    qty = po["quantity"]
    f = _Findings()
    if stopped:
        f.block("buyer_stopped", "You stopped buying on this purchase order. Nothing will be approved or submitted.")
    _check_currency(f, q, lines, cur)
    tot = _check_charges(f, lines, reading, cur, qty)
    total = tot["total_minor"]
    qq = _check_quantity(f, q, reading, qty, committed_qty)
    vu = _check_validity(f, q, reading, now)
    _check_seller(f, q, prior_versions, buyer_refs)
    _check_product_version(f, q, prior_versions)
    must_rows, pref_rows = _check_must_haves(f, po, q, trials), _preference_rows(po, q, trials)
    ren = reading["renewal"]
    _check_renewal(f, po, ren)
    _check_acceptance(f, po, trials)
    cap = po["budget_minor"]             # the budget comes only from the purchase order
    remaining = cap - committed_minor
    over_by = total - remaining
    _check_budget(f, q, reading, cur, total, remaining, over_by, committed_minor)
    rounds_left = po["max_rounds"] - rounds_used
    counter = _counter_offer(f, po, cur, remaining, over_by, rounds_left)
    # the total is known only when an item price was found and no charge is unknown or unclear
    total_known = any(ln["kind"] in ("item", "all_in") for ln in lines) and not any(
        p["code"] in ("unknown_fee", "unclear_amount", "parts_do_not_add_up", "currency_mismatch") for p in f.pauses)
    optional = [{"label": ln["label"], "amount": money(ln["amount_minor"], ln["currency"])} for ln in tot["optional"]]
    status = _status(f)
    return {
        "status": status, "total_minor": total, "currency": cur, "total": money(total, cur), "total_basis": tot["basis"],
        "budget": money(cap, cur), "remaining_budget": money(remaining, cur), "committed": money(committed_minor, cur),
        "over_by": money(over_by, cur) if over_by > 0 else None, "headroom": money(-over_by, cur) if over_by <= 0 else None,
        "block_reasons": f.blocks, "pause_reasons": f.pauses, "pending_approval": f.pending, "notes": f.notes, "warnings": f.warnings,
        "counter_offer": counter, "rounds_used": rounds_used, "rounds_left": max(0, rounds_left),
        "must_haves": must_rows, "preferences": pref_rows, "optional_add_ons": optional, "renewal": ren,
        "valid_until": vu.isoformat().replace("+00:00", "Z") if vu else None, "fee_basis": fee_basis(lines, reading),
        "total_known": total_known,
        "quantity": int(qq), "approvable": status == "within_budget" and not [p for p in f.pending if p.get("blocking")],
    }


def summary(decision: dict) -> str:
    cur = decision["currency"]
    if decision["status"] == "blocked":
        codes = [b["code"] for b in decision["block_reasons"]]
        if "over_budget" in codes:
            s = f"Blocked. Total {decision['total']['display']}, over by {decision['over_by']['display']}."
            if decision["counter_offer"]:
                s += f" You can counter at {decision['counter_offer']['text']}."
            s += " Only you can change the budget, by confirming it again."
            return s
        return "Blocked: " + "; ".join(b["detail"] for b in decision["block_reasons"]) + "."
    if decision["status"] == "paused":
        return "Paused: " + "; ".join(p["detail"] for p in decision["pause_reasons"]) + ". Nothing can be approved until this is checked."
    left = [p["detail"] for p in decision["pending_approval"] if p.get("blocking")]
    base = f"Within budget. Total {decision['total']['display']}, {decision['headroom']['display']} under your {decision['remaining_budget']['display']} limit."
    return base + (" Before approving: " + "; ".join(left) + "." if left else " Your approval is needed.")


# ---------------------------------------------------------------- approvals, checkout, savings

def approval_binding(po: dict, q: dict, decision: dict, eval_result_id: str, qdigest: str, valid_until: str) -> dict:
    seller = q.get("seller") or {}
    item = q.get("item") or {}
    b = {
        "po_id": po["po_id"], "po_version": po["version"], "eval_result_id": eval_result_id,
        "seller_id": seller.get("seller_id"), "payee_ref": seller.get("payee_ref") or seller.get("seller_id"),
        "item": {"sku": item.get("sku"), "product_version": item.get("product_version"), "title": item.get("title"),
                 "quantity": decision["quantity"]},
        "amount_minor": decision["total_minor"], "currency": decision["currency"], "valid_until": valid_until,
        "quote_digest": qdigest, "thread_id": q["thread_id"], "quote_version": q["version"],
    }
    b["binding_digest"] = binding_digest(b)
    return b


def binding_digest(b: dict) -> str:
    keys = ("po_id", "po_version", "eval_result_id", "seller_id", "payee_ref", "item", "amount_minor", "currency",
            "valid_until", "quote_digest", "thread_id", "quote_version")
    return digest({k: b.get(k) for k in keys})


def checkout_mismatches(binding: dict, checkout: dict) -> list:
    """Compare what the seller's checkout asks to charge with the approval. Any difference refuses the charge."""
    out = []
    if not isinstance(checkout, dict):
        return ["no seller checkout to verify"]
    item = checkout.get("item") or {}
    pairs = (("seller_id", checkout.get("seller_id"), binding["seller_id"]),
             ("payee_ref", checkout.get("payee_ref") or checkout.get("seller_id"), binding["payee_ref"]),
             ("amount_minor", checkout.get("amount_minor"), binding["amount_minor"]),
             ("currency", checkout.get("currency"), binding["currency"]),
             ("sku", item.get("sku"), binding["item"]["sku"]),
             ("product_version", item.get("product_version"), binding["item"]["product_version"]),
             ("quantity", item.get("quantity"), binding["item"]["quantity"]),
             ("quote_digest", checkout.get("quote_digest"), binding["quote_digest"]))
    for name, got, want in pairs:
        if got != want:
            out.append(f"checkout {name} is {got!r}, the approval says {want!r}")
    for ln in checkout.get("extra_lines") or []:
        out.append(f"checkout adds a line not in the approved quote: {ln.get('label', '?')}")
    return out


def saving_value(initial: dict, final: dict) -> dict:
    """Build the value for core.ledger.check_saving from two evaluated quote versions of one thread."""
    same_spec = (initial.get("sku"), initial.get("product_version"), initial.get("quantity")) == \
        (final.get("sku"), final.get("product_version"), final.get("quantity"))
    same_fee = (initial.get("fee_basis") or {}).get("components") == (final.get("fee_basis") or {}).get("components")
    return {"basis": "same_spec_price_difference", "initial_quote_id": initial["ref"], "final_quote_id": final["ref"],
            "same_spec": bool(same_spec), "same_fee_basis": bool(same_fee),
            "initial_total_minor": initial["total_minor"], "final_total_minor": final["total_minor"],
            "initial_status": initial.get("status_for_saving", "valid"), "currency": final.get("currency"),
            "amount_minor": initial["total_minor"] - final["total_minor"]}


def rank(evals: list) -> list:
    """Order compared quotes: approvable first by total, then within budget with open items, then paused, then blocked."""
    order = {"within_budget": 1, "paused": 2, "blocked": 3, "needs_input": 4}

    def key(e: dict) -> tuple[int, int]:
        d = e["decision"]
        return (0 if d.get("approvable") else order.get(d["status"], 5), d["total_minor"])
    return sorted(evals, key=key)
