"""Haggle amounts: reading money written in a quote, and writing it back.

Pure functions, no I/O. Every amount is an integer in minor currency units; floats never touch money. An amount
that cannot be read with certainty is never guessed: the caller pauses instead.
"""
from __future__ import annotations

import re
from typing import Any

# Amounts: a number with a currency marker before or after it ("$24.00", "USD 5.00", "45,00 EUR", "3.00 dollars",
# "5 bucks"), or a spelled number with a currency word ("five dollars"). Separators are read both ways
# ("1,234.50" and "1.234,50"); a grouping with no single clear reading is never guessed: the line pauses.
_DOLLAR_CURS = ("USD", "CAD", "AUD", "NZD")
_CODES = ("USD", "CAD", "EUR", "GBP", "AUD", "NZD", "JPY", "CHF", "MXN", "CNY", "INR", "SEK", "NOK", "DKK", "HKD", "SGD")
_CODE_ALT = "|".join(_CODES)
_WORD_CUR = r"dollars?|bucks?|euros?"
_NOT_LETTER_BEFORE, _NOT_LETTER_AFTER = r"(?<![A-Za-z])", r"(?![A-Za-z])"
_SYMBOLS = "US\\$|CA\\$|C\\$|A\\$|NZ\\$|\\$|€|£|¥"
_NUM_WORDS = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve",
              "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen", "twenty", "thirty", "forty",
              "fifty", "sixty", "seventy", "eighty", "ninety", "hundred", "thousand")
_NW = "(?:a|an|" + "|".join(_NUM_WORDS) + ")"
_AMOUNT = re.compile(
    r"(?P<pre>" + _SYMBOLS + "|" + _NOT_LETTER_BEFORE + "(?i:" + _CODE_ALT + ")" + _NOT_LETTER_AFTER + r")\s?(?P<num>\d[\d.,]*\d|\d)"
    r"(?:\s?(?P<suf1>" + _NOT_LETTER_BEFORE + "(?i:" + _CODE_ALT + "|" + _WORD_CUR + ")" + _NOT_LETTER_AFTER + "|€|£))?"
    r"|(?<![\d.,])(?P<num2>\d[\d.,]*\d|\d)\s?(?P<suf2>" + _NOT_LETTER_BEFORE + "(?i:" + _CODE_ALT + "|" + _WORD_CUR + ")"
    + _NOT_LETTER_AFTER + r"|€|\$|£)"
    r"|\b(?P<words>(?i:" + _NW + r"(?:(?:\s+|-)(?:and\s+)?" + _NW + r")*))\s+(?P<wsuf>(?i:" + _WORD_CUR + "|" + _CODE_ALT + "))"
    + _NOT_LETTER_AFTER)
_LOOSE_MARKER = re.compile(_SYMBOLS + "|¢|" + _NOT_LETTER_BEFORE + "(?i:" + _CODE_ALT + "|" + _WORD_CUR + "|cents?)" + _NOT_LETTER_AFTER)
_HAS_NUMBER = re.compile(r"\d|\b(?i:" + "|".join(_NUM_WORDS) + r")\b")
# cents written apart from the amount ("five dollars and fifty cents", "3 dollars 50"): the amount is not read as the
# whole-unit part alone, which would under-count; the line pauses instead
_CENTS_AFTER = re.compile(r"\A\s*(?:,\s*|and\s+|&\s*|plus\s+)?(?:\d{1,2}|" + _NW + r"(?:[\s-]+" + _NW + r")*)\s*(?:cents?\b|¢)", re.I)
_BARE_AFTER = re.compile(r"\A\s+\d{1,2}(?![\d.,%])(?!\s*(?:x\b|items?\b|units?\b|pcs\b|pieces?\b|each\b|per\b))")
_SYM = {"US$": "USD", "CA$": "CAD", "C$": "CAD", "A$": "AUD", "NZ$": "NZD", "€": "EUR", "£": "GBP", "¥": "JPY"}
_UNITS = {w: i for i, w in enumerate(_NUM_WORDS[:20])}
_TENS = {w: 20 + 10 * i for i, w in enumerate(_NUM_WORDS[20:28])}
# words that make a number after an amount a time, not cents
_TIME_ONLY = re.compile(r"\b(days?|weeks?|hours?|business|working|months?|years?|arrives?|arrival|eta|estimated|tomorrow|today|"
                        r"monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b", re.I)


class RuleError(ValueError):
    """Input that the rules cannot accept (contradiction or impossible value)."""


def to_minor(value: Any, currency: str) -> int:
    """Read an amount given as int minor units, a dict {"minor": n} or a string like "$24.00" or "24.00"."""
    if isinstance(value, bool):
        raise RuleError("an amount cannot be true or false")
    if isinstance(value, int):
        return value
    if isinstance(value, dict) and type(value.get("minor")) is int:
        if value.get("currency", currency) != currency:
            raise RuleError(f"amount in {value.get('currency')} where {currency} is expected")
        return value["minor"]
    if isinstance(value, float):
        raise RuleError("amounts must be text or integer minor units, never floating point")
    text = str(value).strip()
    m = _AMOUNT.fullmatch(text)
    if m:
        minor, cur, why = resolve_amount(m, currency)
        if minor is None:
            raise RuleError(f"amount {text!r} cannot be read with certainty ({why})")
        if cur != currency:
            raise RuleError(f"amount {text!r} is in {cur}, expected {currency}")
        return minor
    if re.fullmatch(r"\d[\d.,]*\d|\d", text):
        minor = parse_number(text)
        if minor is None:
            raise RuleError(f"amount {text!r} cannot be read with certainty (unclear separators)")
        return minor
    raise RuleError(f"not an amount: {value!r}")


def parse_number(tok: str) -> int | None:
    """Digits with optional thousands and decimal separators, read both ways: "1,234.50", "1.234,50", "45,00", "1234.5".
    Returns minor units, or None when the grouping has no single clear reading (it is never guessed low)."""
    if tok.isdigit():
        return int(tok) * 100
    if "." in tok and "," in tok:
        dec = "." if tok.rfind(".") > tok.rfind(",") else ","
        th = "," if dec == "." else "."
        whole, frac = tok.rsplit(dec, 1)
        if dec in whole:
            return None
        groups = whole.split(th)
    else:
        sep = "." if "." in tok else ","
        parts = tok.split(sep)
        if len(parts) == 2 and 1 <= len(parts[1]) <= 2:
            frac, groups = parts[1], [parts[0]]
        else:
            frac, groups = "", parts
    if not frac.isdigit() and frac != "":
        return None
    if not (1 <= len(frac) <= 2 or frac == "") or not all(g.isdigit() for g in groups):
        return None
    if len(groups) > 1 and (not 1 <= len(groups[0]) <= 3 or any(len(g) != 3 for g in groups[1:])):
        return None
    return int("".join(groups)) * 100 + int((frac + "00")[:2])


def _add_number_word(w: str, total: int, cur: int, last: str | None) -> tuple[int, int, str] | None:
    """One more word of a spelled number: the new (total, cur, last), or None when the word cannot follow."""
    if w in ("a", "an"):
        return None if last is not None else (total, 1, "unit")
    if w in _UNITS:
        if last == "unit" or (last == "tens" and _UNITS[w] >= 10):
            return None
        return total, cur + _UNITS[w], "unit"
    if w in _TENS:
        if last in ("unit", "tens"):
            return None
        return total, cur + _TENS[w], "tens"
    if w == "hundred":
        if last in ("hundred", "thousand"):
            return None
        return total, max(cur, 1) * 100, "hundred"
    if w == "thousand":
        return total + max(cur, 1) * 1000, 0, "thousand"
    return None


def parse_number_words(text: str) -> int | None:
    """'five', 'twenty-five', 'one hundred and twenty', 'a' -> minor units; None if the words are not one clear number."""
    words = [w for w in re.split(r"[\s-]+", text.lower()) if w and w != "and"]
    total = cur = 0
    last = None
    for w in words:
        step = _add_number_word(w, total, cur, last)
        if step is None:
            return None
        total, cur, last = step
    if last is None:
        return None
    return (total + cur) * 100


def _marker_currency(marker: str, declared: str) -> tuple[str, bool]:
    """(currency, generic) for a currency marker. '$', 'dollars' and 'bucks' are generic dollars: the declared
    currency when that is a dollar currency, otherwise USD (which then shows as a currency mismatch)."""
    up = marker.strip().upper()
    if up == "$" or up.startswith("DOLLAR") or up.startswith("BUCK"):
        return (declared if declared in _DOLLAR_CURS else "USD"), True
    if up.startswith("EURO"):
        return "EUR", False
    if marker in _SYM or up in _SYM:
        return _SYM.get(marker, _SYM.get(up)), False
    return up, False


def resolve_amount(m: re.Match[str], declared: str) -> tuple[int | None, str | None, str]:
    """(minor or None, currency or None, why) for one amount match. None means the amount cannot be read with
    certainty: the caller pauses instead of guessing."""
    if m.group("words"):
        minor = parse_number_words(m.group("words"))
        cur, _ = _marker_currency(m.group("wsuf"), declared)
        return (minor, cur, "" if minor is not None else "spelled-out number that is not one clear amount")
    num = m.group("num") or m.group("num2")
    markers = [x for x in (m.group("pre"), m.group("suf1"), m.group("suf2")) if x]
    curs = [_marker_currency(x, declared) for x in markers]
    cur = curs[0][0]
    if len(curs) == 2 and curs[0][0] != curs[1][0]:
        if curs[0][1] and curs[1][0] in _DOLLAR_CURS:
            cur = curs[1][0]
        elif not (curs[1][1] and curs[0][0] in _DOLLAR_CURS):
            return None, None, f"two different currencies around one number ({markers[0]} and {markers[1]})"
    minor = parse_number(num)
    if minor is None:
        return None, cur, f"the separators in {num!r} have no single clear reading"
    return minor, cur, ""


def find_amounts(raw: str, declared: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Every amount on one line. Returns (readable, unreadable); each item is {start, end, minor, currency, quote, why}.
    A currency marker next to a number that is not part of a readable amount is unreadable (for example "$.99",
    "50 cents", "$ five")."""
    readable, unreadable, spans = [], [], []
    for m in _AMOUNT.finditer(raw):
        minor, cur, why = resolve_amount(m, declared)
        end = m.end()
        tail = raw[end:]
        cents = _CENTS_AFTER.match(tail)
        bare = None if cents or not m.group(0)[-1:].isalpha() else _BARE_AFTER.match(tail)
        if bare and _TIME_ONLY.match(tail[bare.end():].strip() or "-"):
            bare = None
        if minor is not None and (cents or bare):
            end += (cents or bare).end()
            minor, why = None, "cents written apart from the amount"
        item = {"start": m.start(), "end": end, "minor": minor, "currency": cur, "quote": raw[m.start():end], "why": why}
        (readable if minor is not None else unreadable).append(item)
        spans.append((m.start(), end))
    for m in _LOOSE_MARKER.finditer(raw):
        if any(a <= m.start() < b for a, b in spans):
            continue
        before = 20 if m.group(0).lower().startswith(("cent", "\u00a2")) else 4
        near = raw[max(0, m.start() - before):m.end() + 6]
        if _HAS_NUMBER.search(near):
            unreadable.append({"start": m.start(), "end": m.end(), "minor": None, "currency": None, "quote": m.group(0),
                               "why": f"'{m.group(0)}' next to a number that is not a readable amount"})
    return readable, unreadable


def fmt(minor: int, currency: str = "USD") -> str:
    sign = "-" if minor < 0 else ""
    v = abs(int(minor))
    body = f"{v // 100:,}.{v % 100:02d}"
    if currency == "USD":
        return f"{sign}${body}"
    return f"{sign}{body} {currency}"


def money(minor: int, currency: str) -> dict:
    return {"minor": int(minor), "currency": currency, "display": fmt(minor, currency)}
