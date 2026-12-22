"""Deterministic clause rules for Fine Print: detection, negation, value parsing and cards.

Pure functions. Everything here reads the original sentence: amounts, periods and units are parsed from
the text itself, never from a model proposal, and a sentence that allows more than one reading is routed
to "to verify". The rules only flag clauses to check; they never judge whether a contract is valid.

The patterns live in `patterns.py`, value parsing in `values.py` and the cards in `cards.py`; every name of theirs
is importable from this module as before.
"""
from __future__ import annotations

import re
from typing import Optional

from .cards import _money_words, _period_words, _plural, make_card  # noqa: F401
from .patterns import (CLAUSE_TYPES, TYPE_LABELS, CHECKS, CHECK_LABELS, I, DETECT, _CANCEL_WORD, _CANCEL_HOW, _DEPOSIT, _DEDUCT, NEGATE,
                       _DOES_NOT_APPLY, _EXCEPTION, _NEG_EXCEPTION, _SUBCLAUSE_SPLIT, ABBREV, WORDNUM, _TENS, _UNITS, _WORDNUM_ALT, PERIOD_RE,
                       MONEY_RE, WRITTEN_MONEY_RE, SUFFIX_MONEY_RE, WORDS_MONEY_RE, PERCENT_RE, FORMULA_RE, CAP_RE, WHICHEVER_RE, METHOD_RE,
                       RECIPIENT_RE, DATA_TYPES, RECIPIENTS, REF_DOC_RE, WHO_RE, EXCLUSION_RE, OPT_OUT_RE, CHOICE_RE, EXCEPTION_WINDOW_RE,
                       DEFINITION_RES, DATE_RE, ATTACH_REF_RE, ADDENDUM_OVERRIDE_RE, ANCHOR_RE)  # noqa: F401
from .values import (_find_label, _minor, _terms_found, parse_formulas, parse_money, parse_periods, parse_values,  # noqa: F401
                     word_number)

# ---- sentences -----------------------------------------------------------------------------------

_HEAD_LINE = re.compile(r"^[ \t]*(?:#+[ \t]*)?(?:(?:Section|SECTION|Article)[ \t]+)?\d+(?:\.\d+)*[.)]?[ \t]+[A-Z][^\n]{0,80}$|^[ \t]*(?:Exhibit|Schedule|Appendix|Attachment|Annex|Addendum|Rider|Amendment)\b[^\n]{0,60}$|^[ \t]*[A-Z][A-Z ,&\-]{3,60}$")


def _stop_break(text: str, a: int, b: int, end: int) -> Optional[tuple[int, int]]:
    """(end, start of the next sentence) when the stop mark ending at `end` closes a sentence, else None."""
    nxt = re.match(r"\s+", text[end:b])
    if not nxt:
        return None
    after = end + nxt.end()
    if after >= b:
        return None
    ch = text[after]
    if not (ch.isupper() or ch.isdigit() or ch in "(\"“"):
        return None
    if re.search(r"(?:^|\n)[ \t]*(?:#+[ \t]*)?(?:(?:Section|SECTION|Article)[ \t]+)?\d+(?:\.\d+)*\.$", text[max(a, end - 30):end]):
        return None
    word = re.search(r"([A-Za-z.]+)[.!?;][\"”)\]]?$", text[max(a, end - 12):end])
    if word and text[end - 1] == "." and word.group(1).lower().rstrip(".") in ABBREV:
        return None
    if text[end - 1] == ";" and not ch.isupper():
        return None
    return (end, after)


def _line_break(text: str, a: int, b: int, pos: int) -> Optional[tuple[int, int]]:
    """(pos, start of the next line with text) when the line ending at `pos` is a heading or ends a sentence, else None."""
    line_start = text.rfind("\n", a, pos) + 1
    line_start = max(line_start, a)
    line = text[line_start:pos]
    nxt_start = pos + 1
    while nxt_start < b and text[nxt_start] in " \t\n":
        nxt_start += 1
    if nxt_start >= b:
        return None
    ch = text[nxt_start]
    if _HEAD_LINE.match(line) or (line.rstrip() and line.rstrip()[-1] in ".:!?" and (ch.isupper() or ch.isdigit() or ch in "(\"“#")):
        return (pos, nxt_start)
    return None


def _trimmed(text: str, s: int, e: int) -> Optional[tuple[int, int]]:
    """The span [s, e) without the white space around it, or None when nothing is left."""
    while s < e and text[s] in " \t\n":
        s += 1
    while e > s and text[e - 1] in " \t\n":
        e -= 1
    return (s, e) if e > s else None


def sentences(text: str, a: int, b: int) -> list:
    """Exact sentence spans [(start, end)] inside text[a:b]. Abbreviations and list markers are kept together."""
    out, cur = [], a
    seg = text[a:b]
    cands = [_stop_break(text, a, b, a + m.end()) for m in re.finditer(r"[.!?;](?:[\"”)\]])?(?=\s+)", seg)]
    cands += [_line_break(text, a, b, a + m.start()) for m in re.finditer(r"\n", seg)]
    for end, after in sorted({c for c in cands if c}):
        if end <= cur:
            continue
        span = _trimmed(text, cur, end)
        if span:
            out.append(span)
        cur = after
    span = _trimmed(text, cur, b)
    if span:
        out.append(span)
    return out


# ---- detection -----------------------------------------------------------------------------------

def _positive(ctype: str, s: str) -> bool:
    if ctype == "cancellation":
        return bool(re.search(_CANCEL_WORD, s, I) and re.search(_CANCEL_HOW, s, I))
    if ctype == "deposit_deduction":
        return bool(re.search(_DEPOSIT, s, I) and re.search(_DEDUCT, s, I))
    return any(re.search(p, s, I) for p in DETECT[ctype])


def _negated_sub(ctype: str, s: str) -> bool:
    pat = NEGATE.get(ctype)
    if pat and re.search(pat, s, I):
        return True
    if ctype in ("early_termination_fee", "deposit_deduction", "price_increase", "data_sharing", "auto_renewal"):
        m = re.search(_DOES_NOT_APPLY, s, I)
        if m and not re.search(_EXCEPTION, s[:m.start()], I):
            return True
    return False


def _negation_end(ctype: str, s: str) -> Optional[int]:
    """End offset of the negating words in s, or None."""
    pat = NEGATE.get(ctype)
    m = re.search(pat, s, I) if pat else None
    if m:
        return m.end()
    if ctype in ("early_termination_fee", "deposit_deduction", "price_increase", "data_sharing", "auto_renewal"):
        m = re.search(_DOES_NOT_APPLY, s, I)
        if m and not re.search(_EXCEPTION, s[:m.start()], I):
            return m.end()
    return None


def negation_exception(ctype: str, s: str) -> Optional[str]:
    """For a sentence that negates a clause and then makes an exception ("No fee applies, except that a $200 fee
    applies if ..."), the exception text from its connector to the end of the sentence; otherwise None."""
    s = re.sub(r"\s+", " ", s)
    end = _negation_end(ctype, s)
    if end is None:
        return None
    m = _NEG_EXCEPTION.search(s, end)
    if not m:
        return None
    return s[m.start():].rstrip(" .;")


def classify_sentence(s: str) -> dict:
    """{type: "positive" | "negated"} for every clause type the sentence speaks to."""
    s = re.sub(r"\s+", " ", s)
    out = {}
    subs = [x for x in _SUBCLAUSE_SPLIT.split(s) if x and x.strip()] or [s]
    for ctype in CLAUSE_TYPES:
        if not _positive(ctype, s):
            continue
        verdicts = []
        for sub in subs:
            if _positive(ctype, sub):
                verdicts.append("negated" if _negated_sub(ctype, sub) else "positive")
        if not verdicts:
            if ctype in ("cancellation", "deposit_deduction"):
                continue  # the two halves of the test sit in different parts of the sentence
            verdicts = ["negated" if _negated_sub(ctype, s) else "positive"]
        verdict = "positive" if "positive" in verdicts else "negated"
        if verdict == "negated" and negation_exception(ctype, s):
            verdict = "positive"  # the exception after the negation is the real term; assemble marks it to verify
        out[ctype] = verdict
    return out


# ---- document-wide helpers -----------------------------------------------------------------------

def definitions(text: str) -> dict:
    """Defined terms -> (start, end) of the defining sentence region (first definition wins)."""
    out = {}
    for rx in DEFINITION_RES:
        for m in rx.finditer(text):
            term = m.group("term").strip()
            if term not in out:
                out[term] = (m.start(), m.end())
    return out


def attachment_refs(text: str) -> list:
    return [(m.start(), m.end(), f"{m.group('kind')} {m.group('label')}") for m in ATTACH_REF_RE.finditer(text)]


def overrides(text: str, a: int, b: int) -> list:
    out = []
    for m in ADDENDUM_OVERRIDE_RE.finditer(text, a, b):
        out.append((m.start(), m.end(), m.group("a") or m.group("b") or m.group("c")))
    return out


def find_dates(s: str, base: int) -> list:
    return [{"text": m.group(0), "range": [base + m.start(), base + m.end()]} for m in DATE_RE.finditer(s)]


def is_heading(s: str) -> bool:
    """A section heading line on its own is not a clause sentence."""
    s = s.strip()
    return bool(_HEAD_LINE.match(s)) or (len(s.split()) <= 6 and s[-1:] not in ".;:!?" and "\n" not in s and s[:1].isupper() and s.istitle())
