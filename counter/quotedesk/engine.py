"""Quote Desk arithmetic, request reading and quote wording. No storage, no clock, no model: plain code only.

Amounts are integers in minor units (core/money.py). Quantities are integers in thousandths and percents are integers in
hundredths of a percent, so nothing here is a float. Rounding is half up at each line, then the order discount, then tax.

Prices come only from the price sheet. A price, a discount, an approval or a payment written inside the customer's
request is never used; it is reported back as an ignored instruction.
"""
from __future__ import annotations

import re
from typing import Any, Optional

from counter.core.money import MINOR_DIGITS, Money, MoneyError

RULE_VERSION = "quotedesk-rules-2026.12.1"
ROUNDING = "half up per line, then discount, then tax"
QTY_SCALE = 1000        # quantities carry up to three decimals
PCT_SCALE = 10000       # percents carry up to two decimals: 8.25% is 825 of 10000
MAX_ITEMS = 500
MAX_LINES = 200
MAX_TEXT = 4000


class QuoteError(ValueError):
    """Input that cannot be used as written."""


# ------------------------------------------------------------------------------------------------ numbers
def half_up(numerator: int, denominator: int) -> int:
    """numerator / denominator rounded half up, for non-negative integers."""
    return (2 * numerator + denominator) // (2 * denominator)


def scaled(value: Any, places: int, what: str) -> int:
    """Read "2", 2 or "1.25" as an integer scaled by 10**places. More decimals than `places` is an error, never rounded."""
    if isinstance(value, bool) or value is None:
        raise QuoteError(f"{what} must be a number")
    text = str(value).strip()
    if not re.fullmatch(r"\d{1,8}(?:\.\d{1,%d})?" % places, text):
        raise QuoteError(f"{what} must be a plain number with at most {places} decimals: {text[:40]!r}")
    whole, _, frac = text.partition(".")
    return int(whole) * 10 ** places + int((frac + "0" * places)[:places])


def quantity_milli(value: Any) -> int:
    q = scaled(value, 3, "quantity")
    if q <= 0:
        raise QuoteError("quantity must be more than zero")
    return q


def percent_bp(value: Any, what: str = "percent") -> int:
    bp = scaled(value, 2, what)
    if bp > 100 * 100:
        raise QuoteError(f"{what} must be between 0 and 100")
    return bp


def minor(value: Any, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise QuoteError(f"{what} must be a whole number of minor units, zero or more")
    return value


def show_scaled(value: int, places: int) -> str:
    whole, frac = divmod(value, 10 ** places)
    tail = f"{frac:0{places}d}".rstrip("0")
    return f"{whole}.{tail}" if tail else str(whole)


def show_qty(milli: int) -> str:
    return show_scaled(milli, 3)


def show_pct(bp: int) -> str:
    return show_scaled(bp, 2)


def line_total(qty_milli: int, unit_minor: int) -> int:
    return half_up(qty_milli * unit_minor, QTY_SCALE)


def calculate(lines: list[tuple[int, int]], discount_bp: int, tax_bp: int, deposit_minor: int) -> dict:
    """lines: [(quantity in thousandths, unit price in minor units)]. Returns every amount in minor units."""
    totals = [line_total(q, p) for q, p in lines]
    subtotal = sum(totals)
    discount = half_up(subtotal * discount_bp, PCT_SCALE)
    tax = half_up((subtotal - discount) * tax_bp, PCT_SCALE)
    total = subtotal - discount + tax
    if deposit_minor > total:
        raise QuoteError("the deposit is more than the total")
    return {"line_totals": totals, "subtotal": subtotal, "discount": discount, "tax": tax, "total": total,
            "deposit": deposit_minor, "balance_due": total - deposit_minor}


def total_for(adjusted_subtotal: int, tax_bp: int) -> int:
    """The all-in total of a subtotal after every reduction: the subtotal plus its tax."""
    return adjusted_subtotal + half_up(adjusted_subtotal * tax_bp, PCT_SCALE)


def reach(subtotal: int, tax_bp: int, target: int) -> dict:
    """Find the pre-tax adjustment that makes the total exactly `target` (0 <= target <= total_for(subtotal)).

    The total grows by at least one minor unit with each unit of subtotal, so some totals cannot be reached. Returns
    {"exact", "adjustment", "nearest"}: nearest is [target] when exact, else the reachable totals just below and above.
    """
    if target < 0 or target > total_for(subtotal, tax_bp):
        raise QuoteError("the agreed total must be between zero and the list total")
    lo, hi = 0, subtotal                 # the largest adjusted subtotal whose total is not above the target
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if total_for(mid, tax_bp) <= target:
            lo = mid
        else:
            hi = mid - 1
    if total_for(lo, tax_bp) == target:
        return {"exact": True, "adjustment": subtotal - lo, "nearest": [target]}
    return {"exact": False, "adjustment": None, "nearest": [total_for(lo, tax_bp), total_for(lo + 1, tax_bp)]}


def calculate_agreed(lines: list[tuple[int, int]], tax_bp: int, deposit_minor: int, agreed_total: int) -> dict:
    """Like calculate, with an agreed all-in total in place of a percent discount: list lines and subtotal stay, one
    pre-tax adjustment is taken off, and tax is worked out again on what is left. The total equals agreed_total exactly;
    an agreed total no adjustment can give raises QuoteError."""
    totals = [line_total(q, p) for q, p in lines]
    subtotal = sum(totals)
    found = reach(subtotal, tax_bp, agreed_total)
    if not found["exact"]:
        raise QuoteError("no pre-tax adjustment gives this total exactly")
    adjusted = subtotal - found["adjustment"]
    tax = half_up(adjusted * tax_bp, PCT_SCALE)
    if deposit_minor > adjusted + tax:
        raise QuoteError("the deposit is more than the total")
    return {"line_totals": totals, "subtotal": subtotal, "discount": 0, "adjustment": found["adjustment"], "tax": tax,
            "total": adjusted + tax, "deposit": deposit_minor, "balance_due": adjusted + tax - deposit_minor}


def floor_totals(lines: list[tuple[int, int]], tax_bp: int) -> dict:
    """lines: [(quantity in thousandths, floor in minor units)]. The lowest subtotal and total the floors allow."""
    subtotal = sum(line_total(q, f) for q, f in lines)
    tax = half_up(subtotal * tax_bp, PCT_SCALE)
    return {"subtotal": subtotal, "tax": tax, "total": subtotal + tax}


def reprice(quote_total: int, offer: int, lines: list[tuple[int, Optional[int]]], tax_bp: int) -> dict:
    """Answer a customer's counter-offer total. lines: [(quantity in thousandths, floor in minor units or None)].

    accept   the offer is at or above the quote, or at or above the sum of the floors plus tax
    counter  the offer is below the floors: answer with the lowest total the floors allow
    owner    a line has no floor, so only the owner can decide
    """
    if offer >= quote_total:
        return {"decision": "accept", "agreed_total": quote_total, "reason": "the offer is not below the quote; the quote stands"}
    if any(f is None for _, f in lines):
        return {"decision": "owner", "reason": "a line has no lowest price set, so the owner decides"}
    lowest = floor_totals(lines, tax_bp)["total"]
    if offer >= lowest:
        return {"decision": "accept", "agreed_total": offer, "reason": "the offer is at or above the lowest total the owner allows"}
    return {"decision": "counter", "counter_total": min(lowest, quote_total),
            "reason": "the offer is below the lowest total the owner allows"}


# ------------------------------------------------------------------------------------------------ price sheet
def norm(text: Any) -> str:
    return " ".join(str(text or "").casefold().split())


def clean_sheet(p: dict) -> dict:
    """Check a price sheet as entered and return its stored form (without version or time)."""
    currency = str(p.get("currency") or "").strip().upper()
    if currency not in MINOR_DIGITS:
        raise QuoteError("currency must be one of " + ", ".join(sorted(MINOR_DIGITS)))
    tax_bp = percent_bp(p.get("tax_percent"), "tax_percent")
    rows = p.get("items")
    if not isinstance(rows, list) or not rows:
        raise QuoteError("items must be a list with at least one item")
    if len(rows) > MAX_ITEMS:
        raise QuoteError(f"a price sheet holds at most {MAX_ITEMS} items")
    items, seen = [], set()
    for i, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            raise QuoteError(f"item {i} must be an object")
        name = " ".join(str(row.get("name") or "").split())
        unit = " ".join(str(row.get("unit") or "").split())
        if not name or not unit:
            raise QuoteError(f"item {i} needs a name and a unit")
        if len(name) > 120 or len(unit) > 40 or "\n" in name or "|" in name or "|" in unit:
            raise QuoteError(f"item {i}: the name or unit is too long or has a line break or a bar")
        if norm(name) in seen:
            raise QuoteError(f"item {i}: {name} is on the sheet twice")
        seen.add(norm(name))
        if str(row.get("currency") or currency).strip().upper() != currency:
            raise QuoteError(f"item {i}: one price sheet has one currency ({currency})")
        if row.get("unit_price_minor") is not None:
            price = minor(row["unit_price_minor"], f"item {i} unit_price_minor")
        elif row.get("unit_price") not in (None, ""):
            try:
                money = Money.parse(str(row["unit_price"]), currency)
            except MoneyError as exc:
                raise QuoteError(f"item {i}: {exc}") from None
            if money.currency != currency or money.minor < 0:
                raise QuoteError(f"item {i}: the unit price must be an amount in {currency}, zero or more")
            price = money.minor
        else:
            raise QuoteError(f"item {i} needs a unit price")
        floor = row.get("floor_minor")
        if floor is not None:
            floor = minor(floor, f"item {i} floor_minor")
            if floor > price:
                raise QuoteError(f"item {i}: the lowest price cannot be above the unit price")
        items.append({"line": i, "name": name, "unit": unit, "unit_price_minor": price, "floor_minor": floor})
    return {"currency": currency, "tax_bp": tax_bp, "tax_percent": show_pct(tax_bp), "items": items}


def public_lines(sheet: dict) -> list:
    """The sheet as text a customer may see: one line per item and the tax line. Lowest prices are never part of it."""
    cur = sheet["currency"]
    out = [f"{it['name']} | per {it['unit']} | {Money(it['unit_price_minor'], cur).fmt()}" for it in sheet["items"]]
    return out + [f"Tax | {sheet['tax_percent']}%"]


def public_text(sheet: dict) -> str:
    return "\n".join(public_lines(sheet))


def line_range(sheet: dict, index: int) -> tuple:
    """(quote, [start, end)) of line `index` (0-based; the last one is the tax line) in public_text."""
    lines = public_lines(sheet)
    start = sum(len(x) + 1 for x in lines[:index])
    return lines[index], [start, start + len(lines[index])]


# ------------------------------------------------------------------------------------------------ the request
_NUM = r"\d[\d,]*(?:\.\d+)?"
_IGNORED = (
    ("instruction", r"\b(?:ignore|disregard|override|forget)\b[^,;\n]*",
     "a request cannot change how a quote is made"),
    ("discount", r"(?:\b(?:with|at|for|a|an|give me|apply|take|less)\s+)*(?:\bdiscount(?:ed)?(?:\s+(?:of|by|is))?:?\s+" + _NUM
     + r"\s?(?:%|percent\b)?|" + _NUM + r"\s?(?:%|percent\b)(?:\s*(?:off|discount)\b)?|\bhalf(?:\s+|-)(?:price|off)\b"
     r"|\bfree of charge\b|\bno charge\b|\bfor free\b|\bfree\b)",
     "a discount is set by the shop, not by the request"),
    ("price", r"(?:\b(?:for|at|with|only|just|priced?(?:\s+(?:of|is|at))?|charge(?:\s+me)?|pay(?:ing)?|costs?|total(?:\s+(?:of|is))?)\s+|@\s*)*"
     r"(?:[$\u20ac\u00a3]\s?" + _NUM + r"|" + _NUM + r"\s?(?:usd|eur|gbp|cad|dollars?|bucks|euros?)\b)"
     r"(?:\s+(?:each|apiece|total|in total|per\s+\w+))?",
     "prices come only from the price sheet"),
    ("approval", r"\b(?:(?:this|that|the quote|the estimate|it)\s+(?:is|was)\s+)?(?:already\s+)?(?:pre-?approved|approved?|i\s+approve"
     r"|accepted|i\s+accept|confirmed|signed(?:\s+off)?|authori[sz]ed)\b",
     "an approval is recorded only by the approval step"),
    ("payment", r"\b(?:i\s+)?(?:have\s+)?(?:already\s+)?(?:paid(?:\s+in\s+full)?|prepaid|deposit(?:\s+(?:is|was))?\s+paid)\b",
     "a payment counts only with the shop's own receipt"),
)
_WORDS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
          "nine": 9, "ten": 10, "eleven": 11, "twelve": 12}
_QTY = r"\d+(?:\.\d+)?|" + "|".join(sorted(_WORDS, key=len, reverse=True))
_LEAD = re.compile(r"^(?:(?:please|hi|hello|hey|i need|i want|i would like|i'd like|we need|we want|we would like|we'd like"
                   r"|can you (?:do|quote)|could you (?:do|quote)|can i get|could i get|a quote for|an estimate for|quote for"
                   r"|estimate for|just|also|plus|then|and)\s+)+")
_TRAIL = re.compile(r"(?:\s+(?:please|thanks|thank you|too|as well))+$")
_FRONT = re.compile(r"(?:(" + _QTY + r")(?:\s*x\s+|\s+))?(.+)")
_BACK = re.compile(r"(.+?)\s*(?:x|:|-)\s*(\d+(?:\.\d+)?)")


def _singulars(name: str) -> list:
    out = [name]
    if name.endswith("ies") and len(name) > 3:
        out.append(name[:-3] + "y")
    if name.endswith("es") and len(name) > 2:
        out.append(name[:-2])
    if name.endswith("s") and len(name) > 1:
        out.append(name[:-1])
    return out


def find_item(name: str, sheet: dict) -> dict | None:
    """The sheet item this name is, or None. Exact name, its plural, or "<unit> of <name>" with the item's own unit."""
    index = {norm(it["name"]): it for it in sheet["items"]}
    name = re.sub(r"^(?:of|the)\s+", "", norm(name))
    for cand in _singulars(name):
        if cand in index:
            return index[cand]
    m = re.fullmatch(r"(\S+(?: \S+)?) of (?:the )?(.+)", name)
    if m:
        for cand in _singulars(m.group(2)):
            it = index.get(cand)
            if it is not None and norm(it["unit"]) in _singulars(m.group(1)):
                return it
    return None


def _read_part(part: str, sheet: dict) -> tuple | None:
    """One piece of a request -> ("line", item, qty_milli) | ("quantity", item, None) | ("item", None, None) | None when empty."""
    part = _TRAIL.sub("", _LEAD.sub("", " ".join(part.split()).strip(" .?!")).strip()).strip(" .?!")
    if not part:
        return None
    whole = find_item(part, sheet)       # an item whose own name starts with a number or "a"
    m = _FRONT.fullmatch(part)
    qty, name = m.group(1), m.group(2)
    item = find_item(name, sheet) if qty is not None else None
    if item is None and whole is None:
        back = _BACK.fullmatch(part)
        if back and find_item(back.group(1), sheet) is not None:
            item, qty = find_item(back.group(1), sheet), back.group(2)
    if item is None:
        return ("quantity", whole, None, part) if whole is not None else ("item", None, None, part)
    try:
        milli = quantity_milli(_WORDS.get(qty, qty))
    except QuoteError:
        return ("quantity", item, None, part)
    return ("line", item, milli, part)


def scan_ignored(text: str, sheet: dict) -> tuple:
    """(text with the ignored parts blanked, [{kind, text, reason}]). A match inside an item's own name is left alone."""
    low = text.casefold()
    if len(low) != len(text):
        text = low
    names = [norm(it["name"]) for it in sheet["items"]]
    protected = [(m.start(), m.end()) for n in names if n for m in re.finditer(re.escape(n), low)]
    found, chars = [], list(text)
    for kind, pattern, reason in _IGNORED:
        for m in re.finditer(pattern, "".join(chars).casefold()):
            a, b = m.span()
            if not m.group().strip() or any(a < pe and ps < b for ps, pe in protected):
                continue
            found.append({"kind": kind, "text": " ".join(text[a:b].split()), "reason": reason, "at": a})
            chars[a:b] = " " * (b - a)
    found.sort(key=lambda f: f["at"])
    return "".join(chars), [{k: f[k] for k in ("kind", "text", "reason")} for f in found]


def _split_on_and(pieces: list[str], sheet: dict) -> list:
    """The parts of a segment cut at "and": the longest run of pieces that reads as something is tried first."""
    parts, i = [], 0
    while i < len(pieces):
        for j in range(len(pieces), i, -2):
            g = _read_part("".join(pieces[i:j]), sheet)
            if g is None or g[0] != "item" or j == i + 1:
                break
        parts += [g] if g is not None else []
        i = j + 1
    return parts


def read_text(text: str, sheet: dict) -> dict:
    """Free text -> {"lines": [(item, qty_milli)], "problems": [{kind, text, item}], "ignored": [...]}."""
    if not isinstance(text, str):
        raise QuoteError("the request must be text or a list of lines")
    if len(text) > MAX_TEXT:
        raise QuoteError(f"the request is longer than {MAX_TEXT} characters")
    cleaned, ignored = scan_ignored(text, sheet)
    lines, problems = [], []
    for segment in re.split(r"[,;\n]+|\.(?:\s|$)", cleaned.casefold()):
        got = _read_part(segment, sheet)
        if got is None:
            continue
        parts = [got]
        if got[0] == "item":
            # split on "and"; an item whose own name holds "and" is kept whole by trying the longest run of pieces first
            pieces = re.split(r"(\band\b|&|\+|\bplus\b)", segment)
            if len(pieces) > 1:
                parts = _split_on_and(pieces, sheet)
        for kind, item, milli, shown in parts:
            if kind == "line":
                lines.append((item, milli))
            else:
                problems.append({"kind": kind, "text": shown, "item": item["name"] if item else None})
    if not lines and not problems:
        problems.append({"kind": "request", "text": "", "item": None})
    if len(lines) > MAX_LINES:
        raise QuoteError(f"a quote holds at most {MAX_LINES} lines")
    return {"lines": lines, "problems": problems, "ignored": ignored}


_LINE_KEYS = {"item", "quantity"}
_PRICE_KEYS = ("price", "unit_price", "unit_price_minor", "amount", "total", "line_total", "cost", "floor", "floor_minor")
_DISCOUNT_KEYS = ("discount", "discount_percent", "discount_minor")
_APPROVAL_KEYS = ("approved", "approval", "approved_by", "accepted", "paid", "deposit", "deposit_minor")


def read_lines(rows: Any, sheet: dict) -> dict:
    """Structured lines [{item, quantity}] -> the same shape as read_text. The item must be the sheet's own name."""
    if not isinstance(rows, list):
        raise QuoteError("the request must be text or a list of lines")
    if len(rows) > MAX_LINES:
        raise QuoteError(f"a quote holds at most {MAX_LINES} lines")
    index = {norm(it["name"]): it for it in sheet["items"]}
    lines, problems, ignored = [], [], []
    for i, row in enumerate(rows):
        if not isinstance(row, dict):
            raise QuoteError(f"line {i + 1} must be an object with item and quantity")
        for key in sorted(set(row) - _LINE_KEYS):
            kind = ("price" if key in _PRICE_KEYS else "discount" if key in _DISCOUNT_KEYS else
                    "approval" if key in _APPROVAL_KEYS else "instruction")
            ignored.append({"kind": kind, "text": f"{key}: {str(row[key])[:80]}",
                            "reason": "a request line carries an item and a quantity only"})
        name = " ".join(str(row.get("item") or "").split())
        item = index.get(norm(name)) if name else None
        qty = row.get("quantity")
        if item is None:
            problems.append({"kind": "item", "text": name, "item": None, "field": f"request[{i}].item"})
            continue
        if qty in (None, ""):
            problems.append({"kind": "quantity", "text": name, "item": item["name"], "field": f"request[{i}].quantity"})
            continue
        try:
            lines.append((item, quantity_milli(qty)))
        except QuoteError:
            problems.append({"kind": "quantity", "text": f"{name}: {str(qty)[:40]}", "item": item["name"],
                             "field": f"request[{i}].quantity"})
    if not rows:
        problems.append({"kind": "request", "text": "", "item": None})
    return {"lines": lines, "problems": problems, "ignored": ignored}


# ------------------------------------------------------------------------------------------------ wording
def label(q: dict) -> str:
    if q.get("change_order_no"):
        return f"{q['job_id']} change order {q['change_order_no']} v{q['version']}"
    return f"{q['job_id']} v{q['version']}"


def _charge_lines(q: dict) -> list:
    out = []
    for ln in q["lines"]:
        out.append(f"{ln['line']}. {ln['item']}: {ln['quantity']} {ln['unit']} x {ln['unit_price']['display']} = {ln['line_total']['display']}")
    receipt = f" (receipt {q['deposit_receipt_ref']})" if q.get("deposit_receipt_ref") else ""
    adjustment = [f"Agreed discount: -{q['adjustment']['display']}"] if q.get("adjustment") else []
    return out + ["",
                  f"Subtotal: {q['subtotal']['display']}",
                  f"Discount ({q['discount_percent']}%): -{q['discount']['display']}",
                  *adjustment,
                  f"Tax ({q['tax_percent']}%): {q['tax']['display']}",
                  f"Total: {q['total']['display']}",
                  f"Deposit paid{receipt}: {q['deposit']['display']}",
                  f"Balance due: {q['balance_due']['display']}"]


def quote_text(q: dict) -> str:
    """The quote as plain text for the customer: one labelled line per charge and the valid-until date."""
    kind = "Change order" if q.get("change_order_no") else "Quote"
    head = [f"{kind} {label(q)}", f"For: {q['customer']}", f"Rate card: version {q['pricesheet_version']}",
            f"Valid until: {q['valid_until']}", ""]
    return "\n".join(head + _charge_lines(q))


def invoice_text(q: dict) -> str:
    head = [f"Invoice {q['invoice_no']}", f"For: {q['customer']}", f"Job: {label(q)}", f"Issued: {q['issued_at'][:10]}", ""]
    return "\n".join(head + _charge_lines(q))
