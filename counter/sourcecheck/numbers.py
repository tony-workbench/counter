"""Every number, date, price and percentage in a kept claim must appear in its quote. Pure code.

Numbers are read as values, so "1,000", "1000" and "1 thousand" are the same, and "five" equals "5". A claim may
round a quoted value to its own precision ("2.7 million" for "2,737,000", within 5%); it may not change it.
A percentage must match a percentage and a price a price: "15%" is not backed by "15 days". A date is compared as a
date, however it is written ("2026-12-31", "December 31, 2026", "31 Dec 2026").
"""
from __future__ import annotations

import re
from datetime import date
from decimal import Decimal, InvalidOperation

WORDS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
    "sixteen seventeen eighteen nineteen twenty".split())}
WORDS.update({"thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90, "hundred": 100, "dozen": 12})
SCALE = {"thousand": 10**3, "million": 10**6, "billion": 10**9, "trillion": 10**12}
MONTHS = {m: i // 2 + 1 for i, m in enumerate(
    "january jan february feb march mar april apr may may june jun july jul august aug september sep october oct "
    "november nov december dec".split())}
MONTHS["sept"] = 9
_MONTH = "|".join(sorted(MONTHS, key=len, reverse=True))
_CURRENCY = r"[$\u00a3\u20ac\u00a5]|\b(?:usd|eur|gbp|cad|aud|jpy|chf|us\$)"
_NUM = re.compile(
    r"(?P<cur>(?:" + _CURRENCY + r")\s?)?(?<![\w.])(?<![A-Za-z]-)(?P<n>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?|\.\d+)"
    r"(?:\s*(?P<scale>thousand|million|billion|trillion)\b)?"
    r"(?P<after>\s?%|\s?percent\b|\s?(?:usd|eur|gbp|cad|aud|jpy|chf|dollars?|euros?|pounds?|cents?)\b)?"
    r"(?:\s?(?P<unit>[a-z]+))?", re.I)
_WORD = re.compile(r"\b(" + "|".join(sorted(WORDS, key=len, reverse=True)) + r")\b(?:\s+(thousand|million|billion|trillion)\b)?"
                   r"(?P<after>\s?percent\b)?(?:\s(?P<unit>[a-z]+))?", re.I)
_DATES = [
    (re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b"), lambda m: (m.group(1), m.group(2), m.group(3))),
    (re.compile(r"\b(" + _MONTH + r")\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})\b", re.I),
     lambda m: (m.group(3), MONTHS[m.group(1).lower()], m.group(2))),
    (re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?(" + _MONTH + r")\.?,?\s+(\d{4})\b", re.I),
     lambda m: (m.group(3), MONTHS[m.group(2).lower()], m.group(1))),
]


def dates(text: str) -> tuple[list, str]:
    """([(as written, ISO date)], the text with those dates blanked so their digits are not read as numbers)."""
    found, rest = [], text
    for rx, parts in _DATES:
        for m in rx.finditer(rest):
            try:
                y, mo, d = (int(x) for x in parts(m))
                found.append((m.group(0), date(y, mo, d).isoformat()))
            except ValueError:
                continue
        rest = rx.sub(lambda m: " " * len(m.group(0)), rest)
    return found, rest


def found(text: str) -> list[dict]:
    """Every number in the text: as written, its value, the decimals shown, its kind (percent, money, plain) and the
    word after it. A bare "one" is not counted: it is usually a pronoun."""
    _, t = dates(text or "")
    out = []
    for m in _NUM.finditer(t):
        raw = m.group("n").replace(",", "")
        try:
            v = Decimal(raw)
        except InvalidOperation:
            continue
        places = len(raw.split(".")[1]) if "." in raw else 0
        if m.group("scale"):
            scale = SCALE[m.group("scale").lower()]
            v *= scale
            places -= len(str(scale)) - 1
        after = (m.group("after") or "").strip().lower()
        kind = "percent" if after in ("%", "percent") else "money" if (m.group("cur") or after) else "plain"
        shown = (m.group("cur") or "") + m.group("n") + (" " + m.group("scale") if m.group("scale") else "") + (m.group("after") or "")
        out.append({"written": shown.strip(), "value": v, "places": places, "kind": kind,
                    "unit": (m.group("unit") or "").lower() if kind == "plain" else ""})
    for m in _WORD.finditer(t):
        if m.group(1).lower() == "one" and not m.group(2):
            continue
        v, places = Decimal(WORDS[m.group(1).lower()]), 0
        if m.group(2):
            scale = SCALE[m.group(2).lower()]
            v *= scale
            places = -(len(str(scale)) - 1)
        shown = m.group(1) + (" " + m.group(2) if m.group(2) else "") + (" percent" if m.group("after") else "")
        out.append({"written": shown, "value": v, "places": places, "kind": "percent" if m.group("after") else "plain",
                    "unit": (m.group("unit") or "").lower() if not m.group("after") else ""})
    return out


def _same(claim: dict, quoted: dict) -> bool:
    """Equal, or the claim is the quoted value rounded to the claim's own precision and within 5% of it."""
    if claim["kind"] != "plain" and quoted["kind"] != claim["kind"]:
        return False
    cv, qv = claim["value"], quoted["value"]
    step = Decimal(10) ** (-claim["places"])
    return qv == cv or (abs(qv - cv) * 2 < step and abs(qv - cv) <= abs(qv) * Decimal("0.05"))


def _unit(u: str) -> str:
    return u[:-1] if len(u) > 3 and u.endswith("s") else u


def compare(claim: str, quote: str) -> dict:
    """{"missing": what the claim states that the quote does not hold, "instead": what the quote says in its place}.
    Empty lists mean every number and date of the claim is in the quote."""
    claim_dates, _ = dates(claim or "")
    quote_dates, _ = dates(quote or "")
    quoted = found(quote)
    missing, instead = [], []
    have = {iso for _, iso in quote_dates}
    for written, iso in claim_dates:
        if iso not in have:
            missing.append(written)
            instead += [w for w, _ in quote_dates[:1]]
    for n in found(claim):
        if any(_same(n, q) for q in quoted):
            continue
        missing.append(n["written"] + (" " + n["unit"] if n["unit"] and _unit(n["unit"]) in {_unit(q["unit"]) for q in quoted} else ""))
        # the number the quote gives for the same thing: same kind, and the same word after it when there is one
        alike = [q for q in quoted if q["kind"] == n["kind"] and (not n["unit"] or _unit(q["unit"]) == _unit(n["unit"]))]
        if alike:
            q = alike[0]
            instead.append(q["written"] + (" " + q["unit"] if q["unit"] and _unit(q["unit"]) == _unit(n["unit"]) else ""))
    return {"missing": missing, "instead": list(dict.fromkeys(instead))}


_RANGE = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(?:to|or|-|\u2013|\u2014)\s*(\d[\d,]*(?:\.\d+)?)", re.I)
_QUALIFIER = re.compile(r"\b(up to|at least|at most|no more than|no less than|not more than|not less than|approximately|about|"
                        r"around|as low as|from|starting at|starting from|maximum of|minimum of|under|over|more than|less than)"
                        r"\s+(?:" + _CURRENCY + r")?\s?\d", re.I)


def ranges(text: str) -> list[tuple[str, Decimal, Decimal]]:
    """Ranges of numbers in the text ("3 to 5"): (as written, low, high). Dates are not ranges."""
    _, t = dates(text or "")
    out = []
    for m in _RANGE.finditer(t):
        try:
            out.append((m.group(0), Decimal(m.group(1).replace(",", "")), Decimal(m.group(2).replace(",", ""))))
        except InvalidOperation:
            continue
    return out


def qualifiers(text: str) -> set[str]:
    """Words in front of a number that change what it means ("up to 30", "at least 2", "from $99")."""
    _, t = dates(text or "")
    return {" ".join(m.group(1).lower().split()) for m in _QUALIFIER.finditer(t)}
