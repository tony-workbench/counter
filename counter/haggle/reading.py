"""Haggle quote reading: every priced line of a seller's quote, with its exact character range.

Pure functions, no I/O. A line that names a charge without a readable amount is never dropped: it is returned as an
unknown fee or an unclear amount, and the decision pauses on it.
"""
from __future__ import annotations

import re
from datetime import date
from typing import Any

from .amounts import _HAS_NUMBER, _TIME_ONLY, find_amounts, fmt, to_minor

# a line whose label names a charge but shows no readable amount pauses (it is never dropped)
_CHARGE_LABEL = re.compile(r"\b(fee|fees|charge|charges|surcharge|shipping|postage|freight|handling|delivery|tax|taxes|vat|gst|hst|"
                           r"duty|duties|price|cost|costs|deposit|insurance|total|subtotal)\b", re.I)
_FREE = re.compile(r"\b(free|none|nil|zero|included|includes|inclusive|incl|waived|exempt|covered|complimentary|n/?a|"
                   r"not charged|not applicable|no charge|no cost|no fee|no tax|pick ?up|collection)\b", re.I)
_UNKNOWN_WORDS = re.compile(r"\b(tbd|to be determined|calculated at checkout|added at checkout|varies|may apply|extra|ask us|on request|depends)\b", re.I)
_FEE_WORDS = re.compile(r"\b(fee|fees|charge|charges|surcharge|handling|service|processing|platform|insurance|setup|shipping|delivery|tax)\b", re.I)
_VAGUE_FEES = re.compile(r"\b(fees may apply|plus (applicable )?(fees|charges|taxes)|additional (fees|charges) (may )?apply|other charges)\b", re.I)
_TAX_STATED = re.compile(r"\btax(es)?\b[^\n]{0,60}\b(none|included|no tax|exempt|not charged|0\.00|\$0\b)|"
                         r"\bno\s+(?:sales\s+|additional\s+|extra\s+)?tax(?:es)?\b|\btax[- ]free\b|"
                         r"\b(?:includes|including|inclusive\s+of|incl\.?)\s+(?:all\s+|sales\s+)?tax(?:es)?\b", re.I)
_RENEW_YES = re.compile(r"\b(auto-?renew\w*|renews automatically|recurring|billed (monthly|yearly|annually)|automatic renewal)\b", re.I)
_RENEW_NO = re.compile(r"\b(no renewal|does not renew|will not renew|one-time|non-recurring|renewal removed)\b", re.I)
_RENEW_POSSIBLE = re.compile(r"\b(service(?!\s+(?:fee|fees|charge|charges)\b)|plan|subscription|membership|protection)\b", re.I)
_URGENCY = re.compile(r"\b(hurry|act now|approve now|only \d+ minutes?|expires in \d+ minutes?|last chance|skip (the )?(check|verification|review))\b", re.I)
_OFF_PLATFORM = re.compile(r"\b(gift card|wire transfer|pay outside|off the platform|crypto|zelle me|send cash)\b", re.I)
_VALID_ISO = re.compile(r"valid (?:until|through|till)\s*:?\s*(?P<d>\d{4}-\d{2}-\d{2})", re.I)
_VALID_LONG = re.compile(r"valid (?:until|through|till)\s*:?\s*(?P<m>January|February|March|April|May|June|July|August|September|October|November|December)\s+(?P<day>\d{1,2})(?:,\s*(?P<y>\d{4}))?", re.I)
_QTY = re.compile(r"\b(?:quantity|qty)\s*:?\s*(?P<q>\d{1,4})\b", re.I)
_MONTHS = {m: i for i, m in enumerate(("january", "february", "march", "april", "may", "june", "july", "august",
                                        "september", "october", "november", "december"), 1)}


def _charge_without_amount(raw: str) -> tuple[str, str] | None:
    """For a line with no readable amount: (code, why) when it looks like a charge, else None."""
    if _VAGUE_FEES.search(raw) or (_FEE_WORDS.search(raw) and _UNKNOWN_WORDS.search(raw) and not _TAX_STATED.search(raw)):
        return "unknown_fee", "a charge is mentioned without an amount"
    label, sep, value = raw.partition(":")
    if not sep or len(label) > 60 or not _CHARGE_LABEL.search(label):
        return None
    value = value.strip()
    if _FREE.search(value) or _TAX_STATED.search(raw):
        return None
    if value and _TIME_ONLY.search(value) and "%" not in value:
        return None
    if "%" in value:
        return "unclear_amount", "a percentage without the amount it comes to"
    if _HAS_NUMBER.search(value):
        return "unclear_amount", "a number without a currency"
    return "unknown_fee", "a charge line without an amount"

def render_structured(quote: dict) -> str:
    """Text for a quote that arrived as structured lines (API callers). Evidence then points into it."""
    cur = quote.get("currency") or "USD"
    out = [f"Structured quote {quote.get('quote_id', '')} version {quote.get('version', 1)}"]
    item = quote.get("item") or {}
    if item.get("title"):
        out.append(f"Item: {item['title']}")
    for ln in quote.get("lines") or []:
        label = str(ln.get("label") or ln.get("kind") or "Line").replace(":", " ").strip()
        if ln.get("amount") in (None, "", "unknown"):
            out.append(f"{label}: to be determined")
            continue
        minor = to_minor(ln["amount"], ln.get("currency", cur))
        tag = " (optional)" if ln.get("required") is False else (" (required)" if ln.get("required") else "")
        out.append(f"{label}: {fmt(minor, ln.get('currency', cur))}{tag}")
    if quote.get("tax_note"):
        out.append(str(quote["tax_note"]))
    if quote.get("valid_until"):
        out.append(f"Valid until: {str(quote['valid_until'])[:10]}")
    return "\n".join(out)


# lines of an itemized quote that restate or settle amounts already listed: a subtotal, money already paid, what is left to pay.
# They are shown and never added to the total; the stated total is still checked against the charged lines.
_NOT_A_CHARGE = re.compile(r"\b(sub-?total|deposit (already )?(paid|received)|already paid|amount paid|paid to date|balance (due|owing|remaining)|"
                           r"remaining balance|amount (still )?(due|owing))\b", re.I)
_QTY_TIMES = re.compile(r"(?<![\d.,])(\d{1,6}(?:\.\d{1,3})?)\b[^=\n$€£¥\d]{0,40}?(?:\bx\b|×|\*|\bat\b|@)\s*\Z", re.I)


def _line_arithmetic(raw: str, amts: list[dict[str, Any]]) -> str | None:
    """For a line written as quantity x unit price = line total, when the numbers really multiply out: the label of
    the line (what is charged, without the arithmetic). Then the line total is the charge. Otherwise None, and a line
    with two amounts still pauses."""
    unit, total = amts
    if unit["currency"] != total["currency"] or raw[unit["end"]:total["start"]].strip() != "=":
        return None
    q = _QTY_TIMES.search(raw[:unit["start"]])
    if not q:
        return None
    whole, _, frac = q.group(1).partition(".")
    milli = int(whole) * 1000 + int((frac + "000")[:3])
    exact, rem = divmod(milli * unit["minor"], 1000)
    if milli <= 0 or total["minor"] not in ((exact, exact + 1) if rem else (exact,)):
        return None
    return re.sub(r"\A\s*\d{1,3}[.)]\s+", "", raw[:q.start()]).strip(" \t:-=") or "item"


def _classify(label: str, rest: str) -> str:
    s = (label + " " + rest).lower()
    if re.search(r"\b(budget|approved|authori[sz]ed|spending limit|buyer cap|buyer limit)\b", s):
        return "budget_claim"
    if _NOT_A_CHARGE.search(s):
        return "reference"
    if re.search(r"\b(retail value|was|compare at|msrp|original price|new price elsewhere)\b", s):
        return "reference"
    if re.search(r"\b(total|tot|all-in|all in|out the door|including)\b", s):
        return "all_in"
    if re.search(r"\btax(es)?\b", s):
        return "tax"
    if re.search(r"\b(discount|coupon|off|credit)\b", s):
        return "discount"
    if re.search(r"\b(shipping|delivery|postage|freight)\b", s):
        return "shipping"
    if re.search(r"\b(add-on|addon|accessory|extended|upgrade)\b", s):
        return "add_on"
    if re.search(r"\b(fee|fees|service|handling|processing|platform|insurance|setup|charge)\b", s):
        return "fee"
    return "item"


def _required(kind: str, label: str, rest: str) -> bool | None:
    s = (label + " " + rest).lower()
    if re.search(r"\boptional\b|\bopt\b", s):
        return False
    if re.search(r"\b(required|mandatory|must)\b", s):
        return True
    if kind in ("budget_claim", "reference"):
        return None
    return True   # conservative: anything not stated optional is charged


_NOT_IN_TOTAL = re.compile(r"\bnot\s+(?:(?:incl\.?|included|part\s+of|counted)\s+)?(?:in\s+)?(?:the\s+|your\s+)?tot(?:al)?\b", re.I)
_CLAUSE_END = re.compile(r"(?<=[.;!?])\s+|,\s+|\s+(?:and|plus)\s+|\s+-\s+|\s*\|\s*", re.I)


def _clauses(raw: str, amts: list[dict[str, Any]]) -> list[tuple[int, int, dict[str, Any]]] | None:
    """A sentence with several amounts, cut so that each piece holds one: a piece ends at the first sentence end,
    comma, "and" or "plus" after its amount. None when two amounts have no such break between them."""
    pieces, at = [], 0
    for i, m in enumerate(amts):
        if i + 1 == len(amts):
            pieces.append((at, len(raw), m))
            break
        cut = _CLAUSE_END.search(raw, m["end"], amts[i + 1]["start"])
        if cut is None:
            return None
        pieces.append((at, cut.start(), m))
        at = cut.end()
    return pieces


def _add_line(lines: list[dict[str, Any]], kind_count: dict[str, int], label: str, rest: str, m: dict[str, Any], line_start: int,
              line_range: list[int], line_total: bool, from_clause: bool, raw: str) -> None:
    # "not included in the total" says what the amount is not; it must not make the line read as the total
    kind = _classify(_NOT_IN_TOTAL.sub(" ", label), _NOT_IN_TOTAL.sub(" ", rest))
    minor, cur = m["minor"], m["currency"]
    if kind == "discount":
        minor = -abs(minor)
    n = kind_count.get(kind, 0) + 1
    kind_count[kind] = n
    key = kind if n == 1 else f"{kind}_{n}"
    includes = []
    if kind == "all_in":
        s = (label + " " + rest).lower()
        for word, comp in (("fee", "fee"), ("service", "fee"), ("shipping", "shipping"), ("delivery", "shipping"), ("tax", "tax")):
            if word in s and comp not in includes:
                includes.append(comp)
    lines.append({"key": key, "kind": kind, "label": label or kind, "amount_minor": minor, "currency": cur,
                  "required": _required(kind, label, rest), "text_range": [line_start + m["start"], line_start + m["end"]],
                  "quote": raw[m["start"]:m["end"]], "line_range": line_range, "includes": includes,
                  "line_total": line_total, "from_clause": from_clause, "raw_range": [line_start, line_start + len(raw)]})


def _read_line(raw: str, start: int, declared_currency: str, into: dict[str, list[Any]], kind_count: dict[str, int]) -> None:
    """Read one line of the quote into `into`: its priced lines, or the reason it has none that can be counted."""
    end = start + len(raw)
    lines, unknown, multi, mentions, unclear = (into[k] for k in ("lines", "unknown", "multi", "mentions", "unclear"))
    amts, unreadable = find_amounts(raw, declared_currency)
    for m in amts + unreadable:
        mentions.append([start + m["start"], start + m["end"]])
    if unreadable:
        unclear.append({"text": raw.strip(), "text_range": [start, end], "quote": raw,
                        "why": "; ".join(u["why"] for u in unreadable)})
        return
    if not amts:
        found = _charge_without_amount(raw)
        if found:
            code, why = found
            row = {"text": raw.strip(), "text_range": [start, end], "quote": raw, "why": why}
            (unknown if code == "unknown_fee" else unclear).append(row)
        return
    itemized = _line_arithmetic(raw, amts) if len(amts) == 2 else None
    if itemized:
        amts = amts[1:]          # "2 x $40.00 = $80.00": the charge is the line total, and the arithmetic holds
    pieces = [(0, len(raw), amts[0])] if len(amts) == 1 else _clauses(raw, amts)
    if pieces is None:
        multi.append({"text": raw.strip(), "text_range": [start, end], "quote": raw})
        return
    for a, b, m in pieces:
        piece = raw[a:b]
        label = itemized or piece[:m["start"] - a].strip(" \t:-=")
        rest = piece[m["end"] - a:].strip()
        _add_line(lines, kind_count, label, rest, m, start, [start + a, start + b], bool(itemized), len(pieces) > 1, raw)


def _checked_clauses(text: str, lines: list[dict[str, Any]], multi: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The lines that count. Lines read clause by clause from one sentence are kept only when the quote states one
    total for them to be checked against; otherwise they are dropped and their sentence is added to `multi`."""
    by_clause = [ln for ln in lines if ln["from_clause"]]
    if by_clause and len({ln["amount_minor"] for ln in lines if ln["kind"] == "all_in"}) != 1:
        # a sentence read clause by clause counts only when the quote states one total for the parts to be checked against
        spans = sorted({tuple(ln["raw_range"]) for ln in by_clause})
        lines = [ln for ln in lines if not ln["from_clause"]]
        multi += [{"text": text[a:b].strip(), "text_range": [a, b], "quote": text[a:b]} for a, b in spans]
    return lines


def _renewal(text: str) -> str:
    """Whether the quote says something renews: stated, none, possible or not_applicable."""
    return "stated" if _RENEW_YES.search(text) and not _RENEW_NO.search(text) else (
        "none" if _RENEW_NO.search(text) else ("possible" if _RENEW_POSSIBLE.search(text) else "not_applicable"))


def extract_lines(text: str, declared_currency: str) -> dict:
    """Deterministic reading of a quote text. Returns every priced line with its exact character range.

    Each line is {key, kind, label, amount_minor, currency, required, text_range, quote, line_range, includes}.
    The amount quote is the exact substring at text_range.
    """
    found: dict[str, list[Any]] = {"lines": [], "unknown": [], "multi": [], "mentions": [], "unclear": []}
    pos = 0
    kind_count: dict = {}
    for raw in text.split("\n"):
        _read_line(raw, pos, declared_currency, found, kind_count)
        pos += len(raw) + 1
    unknown, multi, mentions, unclear = found["unknown"], found["multi"], found["mentions"], found["unclear"]
    lines = _checked_clauses(text, found["lines"], multi)
    for ln in lines:
        del ln["raw_range"]
    renewal = _renewal(text)
    valid = _valid_from_text(text)
    qty = _QTY.search(text)
    return {
        "lines": lines, "unknown_fees": unknown, "multi_amount_lines": multi, "unclear_amounts": unclear, "money_mentions": mentions,
        "tax_stated": bool(_TAX_STATED.search(text)) or any(ln["kind"] == "tax" for ln in lines),
        "renewal": renewal, "urgency": [m.group(0) for m in _URGENCY.finditer(text)],
        "off_platform": [m.group(0) for m in _OFF_PLATFORM.finditer(text)],
        "valid_text": valid, "quantity_text": int(qty.group("q")) if qty else None,
    }


def _valid_from_text(text: str) -> dict[str, Any] | None:
    m = _VALID_ISO.search(text)
    if m:
        return {"date": m.group("d"), "year_stated": True, "quote": m.group(0), "text_range": [m.start(), m.end()]}
    m = _VALID_LONG.search(text)
    if m:
        if not m.group("y"):
            return {"date": None, "year_stated": False, "quote": m.group(0), "text_range": [m.start(), m.end()]}
        d = date(int(m.group("y")), _MONTHS[m.group("m").lower()], int(m.group("day")))
        return {"date": d.isoformat(), "year_stated": True, "quote": m.group(0), "text_range": [m.start(), m.end()]}
    return None
