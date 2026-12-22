"""Recall Check rules (pure functions, no I/O).

- Identifiers keep leading zeros, suffixes and their raw text; separators are removed only when the notice says
  so (or the identifier's own standard is digits only, as for UPC).
- Notice conditions are parsed from the notice's own text with character ranges, so every condition can be shown
  with its exact quote. Lot or date ranges that cannot be parsed reliably go to manual review.
- Four result states: matches, possible (more needed), no_match (this time), incomplete (could not complete).
  A vehicle notice is model level: it never proves a specific vehicle is affected, so it is at most "possible"
  and points to NHTSA's official VIN lookup.
- No output may say an item is safe, never recalled or that no recall exists (stop condition false_safety_claim).
"""
from __future__ import annotations

import calendar
import re
from datetime import date
from typing import Any, Optional

RULE_VERSION = "recallcheck-rules-2026.12.2"

STATUSES = ("matches", "possible", "no_match", "incomplete")
STATUS_TEXT = {
    "matches": "Matches the notice",
    "possible": "Possibly related, more needed",
    "no_match": "No match this time",
    "incomplete": "Could not complete",
}

CATEGORIES = {
    "consumer_product": {"sources": ["cpsc_recalls"], "referrals": ["cpsc_recalls_page"], "kind": "product",
                         "needs": ["brand", "model"]},
    "child_product": {"sources": ["cpsc_recalls"], "referrals": ["cpsc_recalls_page"], "kind": "product",
                      "needs": ["brand", "model"]},
    "vehicle": {"sources": ["nhtsa_recalls"], "referrals": ["vin_lookup"], "kind": "vehicle",
                "needs": ["make", "model", "model_year"]},
    "child_car_seat": {"sources": ["nhtsa_recalls"], "referrals": ["nhtsa_car_seats"], "kind": "seat",
                       "needs": ["brand", "product_name", "model", "production_date"]},
    "food": {"sources": ["openfda_food_enforcement"], "referrals": ["fda_recalls", "fsis_recalls"], "kind": "food",
             "needs": ["brand", "product_name"]},
    "drug": {"sources": ["openfda_drug_enforcement"], "referrals": ["fda_drug_recalls"], "kind": "drug",
             "needs": ["brand", "product_name"]},
}

UNCOVERED = {
    "cosmetic": "FDA (cosmetics) is not connected in this build",
    "medical_device": "FDA medical device recalls are not connected in this build",
    "tire": "NHTSA equipment (tire) recalls are not connected in this build",
    "boat": "US Coast Guard boat recalls are not connected in this build",
    "pesticide": "EPA recalls are not connected in this build",
    "meat_poultry": "USDA FSIS recalls are not connected in this build (official page linked)",
}

IDENTIFIER_FIELDS = ("brand", "product_name", "model", "serial", "lot", "production_date", "best_by", "upc", "make",
                     "model_year", "vin")
FIELD_NAMES = {"brand": "Brand", "product_name": "Product", "model": "Model", "serial": "Serial number", "lot": "Lot code",
               "production_date": "Production date", "best_by": "Best-by date", "upc": "UPC", "make": "Make",
               "model_year": "Model year", "vin": "VIN"}

LOOKALIKE = {"O": "0", "I": "1", "S": "5", "B": "8"}
SEPARATORS = re.compile(r"[\s\-./]")

FORBIDDEN = [re.compile(p, re.I) for p in (
    r"\bsafe\b", r"\bnever\s+(been\s+)?recalled\b", r"\bno\s+recalls?\s+(exists?|ever)\b", r"\bnot\s+(been\s+)?recalled\b",
    r"\brecall[\s-]free\b", r"\bhas\s+no\s+recalls?\b", r"\bfree\s+of\s+recalls?\b", r"\bnot\s+affected\b",
    r"\bno\s+recall\s+(on|for)\s+(this|your)\b")]

MONTHS = {m.lower(): i for i, m in enumerate(calendar.month_name) if m}
MONTHS.update({m.lower(): i for i, m in enumerate(calendar.month_abbr) if m})


# ---------------------------------------------------------------- identifiers

def clean(value: Any) -> str:
    """Trim outer whitespace only: leading zeros, suffixes and inner separators are kept."""
    return "" if value is None else str(value).strip()


def strip_separators(s: str) -> str:
    return SEPARATORS.sub("", s)


def fold_lookalike(s: str) -> str:
    return "".join(LOOKALIKE.get(c, c) for c in s.upper())


def _drop_leading_zeros(s: str) -> str:
    return re.sub(r"(?<![0-9])0+(?=[0-9])", "", s)


def relation(label: str, notice: str, separators_allowed: bool = False) -> tuple:
    """('exact', note) | ('near', kind) | (None, '') between a label identifier and a notice identifier."""
    a, b = clean(label).upper(), clean(notice).upper()
    if not a or not b:
        return None, ""
    if a == b:
        return "exact", ""
    sa, sb = strip_separators(a), strip_separators(b)
    if sa == sb:
        return ("exact", "separators ignored because the notice allows it") if separators_allowed else ("near", "separators")
    if fold_lookalike(sa) == fold_lookalike(sb):
        return "near", "look_alike"
    if _drop_leading_zeros(sa) == _drop_leading_zeros(sb):
        return "near", "leading_zero"
    if (sa.startswith(sb) or sb.startswith(sa)) and 1 <= abs(len(sa) - len(sb)) <= 2 and min(len(sa), len(sb)) >= 3:
        return "near", "suffix"
    return None, ""


NEAR_NOTES = {
    "separators": "differs only in separators, and the notice does not say separators may be ignored",
    "look_alike": "differs only by look-alike characters (O/0, I/1, S/5, B/8)",
    "leading_zero": "differs only in leading zeros, which are part of the identifier",
    "suffix": "differs by a suffix or extra characters; a different suffix can be a different model",
}


def normalize_label(identifiers: dict) -> tuple:
    """Return (values, meta). values: field -> cleaned raw string. meta keeps the raw value, where it came from and
    whether the user confirmed it (a value the user typed is confirmed by typing it)."""
    values, meta = {}, {}
    for k, v in (identifiers or {}).items():
        if k not in IDENTIFIER_FIELDS:
            continue
        if isinstance(v, dict):
            raw, source = v.get("value"), v.get("source", "typed")
            m = {"raw": raw, "source": source, "confirmed": bool(v.get("confirmed", source == "typed"))}
        else:
            raw, m = v, {"raw": v, "source": "typed", "confirmed": True}
        raw = clean(raw)
        if raw:
            values[k] = raw
            meta[k] = m
    return values, meta


def redact(values: dict) -> dict:
    out = {}
    for k, v in values.items():
        out[k] = ("*" * max(0, len(v) - 4) + v[-4:]) if k in ("serial", "vin") else v
    return out


# ---------------------------------------------------------------- dates

def _month_interval(y: int, m: int) -> tuple:
    return date(y, m, 1), date(y, m, calendar.monthrange(y, m)[1])


def parse_date(s: str) -> Optional[tuple[date, date]]:
    """Interval (start, end) for a date string, or None when the format cannot be read reliably.
    Day precision -> (d, d); month precision -> whole month; a bare year -> whole year."""
    s = clean(s)
    if ".." in s:   # a production range "A..B" from the interface's production_range
        a, _, b = s.partition("..")
        ia, ib = parse_date(a), parse_date(b)
        return (ia[0], ib[1]) if ia and ib and ia[0] <= ib[1] else None
    try:
        m = re.fullmatch(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", s)
        if m:
            d = date(int(m[1]), int(m[2]), int(m[3]))
            return d, d
        m = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", s)
        if m:
            d = date(int(m[3]), int(m[1]), int(m[2]))
            return d, d
        m = re.fullmatch(r"(\d{4})[-/.](\d{1,2})", s)
        if m:
            return _month_interval(int(m[1]), int(m[2]))
        m = re.fullmatch(r"(\d{1,2})[-/](\d{4})", s)
        if m:
            return _month_interval(int(m[2]), int(m[1]))
        m = re.fullmatch(r"([A-Za-z]+)\.?\s+(\d{1,2}),\s*(\d{4})", s)
        if m and m[1].lower() in MONTHS:
            d = date(int(m[3]), MONTHS[m[1].lower()], int(m[2]))
            return d, d
        m = re.fullmatch(r"([A-Za-z]+)\.?\s+(\d{4})", s)
        if m and m[1].lower() in MONTHS:
            return _month_interval(int(m[2]), MONTHS[m[1].lower()])
        m = re.fullmatch(r"(\d{4})", s)
        if m:
            return date(int(m[1]), 1, 1), date(int(m[1]), 12, 31)
    except ValueError:
        return None
    return None


def compare_interval(label: tuple, rng: tuple) -> str:
    a, b = label
    lo, hi = rng
    if b < lo or a > hi:
        return "differs"
    if lo <= a and b <= hi:
        return "met"
    return "manual_review"


# ---------------------------------------------------------------- notice text parsing

_ID = r"[A-Za-z0-9][A-Za-z0-9\-]*"
_IDD = r"(?=[A-Za-z\-]*\d)[A-Za-z0-9][A-Za-z0-9\-]*"   # an identifier that contains a digit
_DATE = r"(?:[A-Za-z]+ \d{1,2}, \d{4}|\d{1,2}/\d{1,2}/\d{4}|\d{4}-\d{2}-\d{2}|\d{1,2}/\d{4})"
RX_LOT_ALL = re.compile(r"all lot codes", re.I)
RX_LOT_PREFIX = re.compile(r'lot codes? beginning with "?(?P<p>[A-Za-z0-9\-]+)"?', re.I)
RX_LOT_RANGE = re.compile(rf"lot codes? (?P<a>{_ID}) (?:through|to) (?P<b>{_ID})", re.I)
RX_LOT_LIST = re.compile(rf"lot codes? (?P<list>{_IDD}(?:(?:, and |, | and | or ){_IDD})*)", re.I)
RX_SERIAL = re.compile(rf"serial numbers? (?P<a>{_ID}) (?:through|to) (?P<b>{_ID})", re.I)
RX_MFG = re.compile(rf"manufactured (?:between|from) (?P<a>{_DATE}),? (?:and|through|to) (?P<b>{_DATE})", re.I)
RX_BEST = re.compile(rf"best by (?:dates )?(?:from )?(?P<a>{_DATE})(?: (?:through|to) (?P<b>{_DATE}))?", re.I)
RX_MODELS = re.compile(rf"model numbers? (?P<list>{_IDD}(?:(?:, and |, | and | or ){_IDD})*)", re.I)
RX_UPC = re.compile(r"UPC (?P<u>\d[\d ]{10,16}\d)")
RX_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9\-./]*[A-Za-z0-9]|[A-Za-z0-9]")
SEPARATORS_ALLOWED_TEXT = re.compile(r"with or without the hyphen", re.I)


def split_numeric(code: str) -> Optional[tuple[str, str]]:
    m = re.fullmatch(r"(.*?)(\d+)", clean(code))
    return (m[1], m[2]) if m else None


def reliable_range(a: str, b: str) -> Optional[tuple[str, str, str]]:
    """(prefix, a_num, b_num) when both ends share a prefix and a digit width and a <= b; else None."""
    pa, pb = split_numeric(a), split_numeric(b)
    if not pa or not pb:
        return None
    if pa[0].upper() != pb[0].upper() or len(pa[1]) != len(pb[1]) or int(pa[1]) > int(pb[1]):
        return None
    if re.search(r"\d", pa[0]):   # a digit inside the prefix (like 23A1) means the order is not reliable
        return None
    return pa[0], pa[1], pb[1]


def _items_in(text: str, start: int, end: int) -> list:
    out = []
    for m in RX_TOKEN.finditer(text, start, end):
        tok = m.group(0)
        if tok.lower() in ("and", "or") or not re.search(r"\d", tok):
            continue
        out.append((tok, m.start(), m.end()))
    return out


def _clause(text: str, pos: int) -> tuple:
    """The clause around pos, bounded by sentence or semicolon breaks, as (start, end)."""
    a = max(text.rfind(". ", 0, pos), text.rfind("; ", 0, pos))
    a = 0 if a < 0 else a + 2
    ends = [i for i in (text.find(". ", pos), text.find("; ", pos)) if i >= 0]
    b = min(ends) if ends else len(text.rstrip("."))
    return a, b


def _cond(field: str, op: str, values: list[str], text: str, src: str, a: int, b: int, display: str, reliable: bool = True,
          required: bool = True, **extra: Any) -> dict:
    return {"field": field, "op": op, "values": values, "quote": text[a:b], "source_field": src, "text_range": [a, b],
            "display": display, "reliable": reliable, "required": required, **extra}


def _free(taken: list[tuple[int, int]], a: int, b: int) -> bool:
    """True when [a, b) overlaps no span already taken by an earlier condition."""
    return all(b <= x or a >= y for x, y in taken)


def _lot_all_and_prefix(text: str, src: str, conds: list, taken: list) -> None:
    """"All lot codes" and "lot codes beginning with" conditions."""
    for m in RX_LOT_ALL.finditer(text):
        conds.append(_cond("lot", "all", [], text, src, m.start(), m.end(), "Every lot code"))
        taken.append(m.span())
    for m in RX_LOT_PREFIX.finditer(text):
        if _free(taken, *m.span()):
            conds.append(_cond("lot", "prefix", [m["p"]], text, src, m.start(), m.end(), f"Lot code starts with {m['p']}"))
            taken.append(m.span())


def _lot_ranges_and_lists(text: str, src: str, conds: list, taken: list) -> None:
    """Lot code ranges, then lot code lists, each only where no earlier condition took the text."""
    for m in RX_LOT_RANGE.finditer(text):
        if not _free(taken, *m.span()):
            continue
        r = reliable_range(m["a"], m["b"])
        if r:
            conds.append(_cond("lot", "range", [m["a"], m["b"]], text, src, m.start(), m.end(), f"Lot code {m['a']} to {m['b']}",
                               prefix=r[0], width=len(r[1])))
        else:
            conds.append(_cond("lot", "unparsed", [], text, src, m.start(), m.end(), "Lot range that cannot be compared reliably",
                               reliable=False))
        taken.append(m.span())
    for m in RX_LOT_LIST.finditer(text):
        if not _free(taken, *m.span()):
            continue
        items = _items_in(text, m.start("list"), m.end("list"))
        if items:
            vals = [t for t, _, _ in items]
            conds.append(_cond("lot", "list", vals, text, src, m.start(), m.end(), "Lot code " + " or ".join(vals)))
            taken.append(m.span())


def _serial_ranges(text: str, src: str, conds: list, taken: list) -> None:
    for m in RX_SERIAL.finditer(text):
        r = reliable_range(m["a"], m["b"])
        if r:
            conds.append(_cond("serial", "range", [m["a"], m["b"]], text, src, m.start(), m.end(),
                               f"Serial number {m['a']} to {m['b']}", prefix=r[0], width=len(r[1])))
        else:
            conds.append(_cond("serial", "unparsed", [], text, src, m.start(), m.end(), "Serial range that cannot be compared reliably",
                               reliable=False))
        taken.append(m.span())


def _date_ranges(text: str, src: str, conds: list, taken: list) -> None:
    """Production date ranges, then best-by dates."""
    for m in RX_MFG.finditer(text):
        a, b = parse_date(m["a"]), parse_date(m["b"])
        if a and b and a[0] <= b[1]:
            conds.append(_cond("production_date", "date_range", [a[0].isoformat(), b[1].isoformat()], text, src, m.start(), m.end(),
                               f"Made {a[0].isoformat()} to {b[1].isoformat()}"))
        else:
            conds.append(_cond("production_date", "unparsed", [], text, src, m.start(), m.end(), "Production dates that cannot be read reliably",
                               reliable=False))
        taken.append(m.span())
    for m in RX_BEST.finditer(text):
        a = parse_date(m["a"])
        b = parse_date(m["b"]) if m["b"] else a
        if a and b and a[0] <= b[1]:
            conds.append(_cond("best_by", "date_range", [a[0].isoformat(), b[1].isoformat()], text, src, m.start(), m.end(),
                               f"Best by {a[0].isoformat()}" + ("" if a == b else f" to {b[1].isoformat()}")))
        else:
            conds.append(_cond("best_by", "unparsed", [], text, src, m.start(), m.end(), "Best-by dates that cannot be read reliably",
                               reliable=False))
        taken.append(m.span())


def _mentioned_but_unparsed(text: str, src: str, conds: list) -> None:
    """A code mentioned but not parsed reliably: manual review, never silently ignored."""
    for word, field in ((r"\blots?\b", "lot"), (r"\bserial\b", "serial"), (r"\bmanufactured\b", "production_date"), (r"\bbest by\b", "best_by")):
        if any(c["field"] == field for c in conds):
            continue
        m = re.search(word, text, re.I)
        if m:
            a, b = _clause(text, m.start())
            conds.append(_cond(field, "unparsed", [], text, src, a, b, f"{FIELD_NAMES[field]} stated in a form that cannot be compared reliably",
                               reliable=False))


def parse_codes(text: str, src: str) -> list:
    """Lot, serial and date conditions from one notice field."""
    conds: list = []
    taken: list = []
    _lot_all_and_prefix(text, src, conds, taken)
    _lot_ranges_and_lists(text, src, conds, taken)
    _serial_ranges(text, src, conds, taken)
    _date_ranges(text, src, conds, taken)
    _mentioned_but_unparsed(text, src, conds)
    return conds


def notice_conditions(notice: dict) -> list:
    """Every condition a label must meet for this notice, each with its exact quote and range."""
    f = notice["fields"]
    seps = any(SEPARATORS_ALLOWED_TEXT.search(f.get(k, "")) for k in notice.get("condition_fields", []))
    conds = []
    kind = notice["kind"]
    if kind == "vehicle":
        for key, field, name in (("Make", "make", "Make"), ("Model", "model", "Model"), ("ModelYear", "model_year", "Model year")):
            t = f.get(key, "")
            conds.append(_cond(field, "equals", [t], t, key, 0, len(t), f"{name} {t}"))
        return conds
    brand_fields = notice.get("brand_fields", [])
    if brand_fields:
        t = f.get(brand_fields[0], "")
        conds.append(_cond("brand", "contains", [t], t, brand_fields[0], 0, len(t), f"Brand or firm: {t}", all_fields=brand_fields))
    for pf in notice.get("product_fields", []):
        t = f.get(pf, "")
        conds.append(_cond("product_name", "contains", [t], t, pf, 0, len(t), f"Product: {t}"))
    for mf in notice.get("model_fields", []):
        t = f.get(mf, "")
        items = _items_in(t, 0, len(t))
        if items:
            conds.append(_cond("model", "one_of", [x for x, _, _ in items], t, mf, 0, len(t), "Model " + " or ".join(x for x, _, _ in items),
                               separators_allowed=seps))
    for cf in notice.get("condition_fields", []):
        t = f.get(cf, "")
        if kind == "seat":
            for m in RX_MODELS.finditer(t):
                items = _items_in(t, m.start("list"), m.end("list"))
                if items:
                    conds.append(_cond("model", "one_of", [x for x, _, _ in items], t, cf, m.start(), m.end(),
                                       "Model number " + " or ".join(x for x, _, _ in items), separators_allowed=seps))
        conds += parse_codes(t, cf)
    uf = notice.get("upc_field")
    if uf:
        t = f.get(uf, "")
        m = RX_UPC.search(t)
        if m:
            conds.append(_cond("upc", "equals_digits", [m["u"]], t, uf, m.start(), m.end(), f"UPC {m['u']}", required=False))
    return conds


# ---------------------------------------------------------------- matching one label to one notice

def _find_ci(hay: str, needle: str) -> Optional[tuple[int, int]]:
    i = hay.lower().find(needle.lower())
    return (i, i + len(needle)) if i >= 0 and needle else None


def _compare_code(label_val: str, cond: dict) -> tuple:
    op = cond["op"]
    if op == "all":
        return "met", "every lot code is included"
    if op == "unparsed":
        return "manual_review", "the notice states this in a form that cannot be compared reliably; manual review needed"
    if op == "prefix":
        p = cond["values"][0]
        if label_val.upper().startswith(p.upper()):
            return "met", ""
        if fold_lookalike(label_val).startswith(fold_lookalike(p)) or strip_separators(label_val.upper()).startswith(strip_separators(p.upper())):
            return "manual_review", "the code differs from the notice prefix only by look-alike characters or separators"
        return "differs", "the code does not start with the notice prefix"
    if op == "list":
        for v in cond["values"]:
            if label_val.upper() == v.upper():
                return "met", ""
        for v in cond["values"]:
            rel, kind = relation(label_val, v)
            if rel:
                return "manual_review", f"close to {v}: {NEAR_NOTES.get(kind, kind)}"
        return "differs", "not in the notice's list"
    if op == "range":
        parts = split_numeric(label_val)
        if not parts:
            return "manual_review", "the code has no trailing number to compare with the range"
        if parts[0].upper() != cond["prefix"].upper():
            return "manual_review", "the code's letters or separators differ from the notice's format"
        if len(parts[1]) != cond["width"]:
            return "manual_review", "the code has a different number of digits (leading zeros count)"
        lo, hi = int(split_numeric(cond["values"][0])[1]), int(split_numeric(cond["values"][1])[1])
        return ("met", "") if lo <= int(parts[1]) <= hi else ("differs", "outside the notice's range")
    if op == "date_range":
        iv = parse_date(label_val)
        if not iv:
            return "manual_review", "the label date format cannot be read reliably"
        st = compare_interval(iv, (date.fromisoformat(cond["values"][0]), date.fromisoformat(cond["values"][1])))
        note = {"met": "", "differs": "outside the notice's dates",
                "manual_review": "the label date is less precise than the notice's boundary"}[st]
        return st, note
    return "manual_review", "unknown condition type"


def _judge_blank(row: dict, c: dict) -> None:
    """The label gives no value for this condition."""
    if c["required"]:
        row["state"] = "manual_review" if c["op"] == "unparsed" else "missing"
        row["note"] = "not entered for this label"
    else:
        row["state"], row["note"] = "not_given", "optional identifier not given"


def _judge_brand(row: dict, c: dict, label_val: str, notice: dict) -> None:
    hit = None
    for bf in c.get("all_fields", [c["source_field"]]):
        span = _find_ci(notice["fields"].get(bf, ""), label_val)
        if span:
            hit = (bf, span)
            break
    if hit:
        t = notice["fields"][hit[0]]
        row.update(state="met", quote=t[hit[1][0]:hit[1][1]], source_field=hit[0], text_range=list(hit[1]))
    else:
        row.update(state="differs", note="the notice names a different brand or firm")


def _judge_product_name(row: dict, c: dict, label_val: str) -> None:
    span = _find_ci(c["quote"], label_val)
    if span:
        row.update(state="met", quote=c["quote"][span[0]:span[1]], text_range=[c["text_range"][0] + span[0], c["text_range"][0] + span[1]])
    else:
        row.update(state="differs", note="the notice describes a different product")


def _judge_one_of(row: dict, c: dict, label_val: str) -> None:
    best, best_note = None, ""
    for v in c["values"]:
        rel, kind = relation(label_val, v, c.get("separators_allowed", False))
        if rel == "exact":
            best, best_note = "met", kind
            break
        if rel == "near" and best is None:
            best, best_note = "near", f"close to {v}: {NEAR_NOTES[kind]}"
    row.update(state=best or "differs", note=best_note if best else "model not listed in the notice")


def _judge_by_op(row: dict, c: dict, label_val: str) -> None:
    """Conditions told apart by their operator: equal values, UPC digits, a model list, or a code."""
    if c["op"] in ("equals",):
        ok = " ".join(label_val.upper().split()) == " ".join(c["values"][0].upper().split())
        row.update(state="met" if ok else "differs", note="" if ok else "different value")
        return
    if c["op"] == "equals_digits":
        ok = re.sub(r"\D", "", label_val) == re.sub(r"\D", "", c["values"][0])
        row.update(state="met" if ok else "differs",
                   note="UPC digits compared without spaces (a UPC is digits only)" if ok else "different UPC")
        return
    if c["op"] == "one_of":
        _judge_one_of(row, c, label_val)
        return
    st, note = _compare_code(label_val, c)
    row.update(state=st, note=note)


def _judge(row: dict, c: dict, label_val: str, notice: dict) -> None:
    """Fill in the state and note of one condition row."""
    if c["op"] == "all":
        row["state"], row["note"] = "met", "every lot code is included"
    elif not label_val:
        _judge_blank(row, c)
    elif c["field"] == "brand":
        _judge_brand(row, c, label_val, notice)
    elif c["field"] == "product_name":
        _judge_product_name(row, c, label_val)
    else:
        _judge_by_op(row, c, label_val)


def _verdict(rows: list, model_level: bool) -> str:
    states = [r["state"] for r in rows if r["required"] or r["state"] == "differs"]
    if "differs" in states:
        return "differs"
    if any(s in ("missing", "near", "manual_review") for s in states):
        return "possible"
    if model_level:
        return "possible"
    return "matches"


def match(values: dict, notice: dict, category: str) -> dict:
    """Compare a label with one notice. Returns the candidate with item-by-item condition rows and a verdict."""
    rows = []
    for c in notice_conditions(notice):
        field = c["field"]
        label_val = values.get(field, "")
        row = {"field": field, "field_name": FIELD_NAMES[field], "notice_condition": c["display"], "quote": c["quote"],
               "source_field": c["source_field"], "text_range": c["text_range"], "label_value": label_val, "required": c["required"],
               "state": "", "note": "", "op": c["op"]}
        _judge(row, c, label_val, notice)
        rows.append(row)
    model_level = notice["kind"] == "vehicle"
    verdict = _verdict(rows, model_level)
    return {"source": notice["source"], "notice_number": notice["notice_number"], "title": notice["title"],
            "version": notice["version"], "published": notice["published"], "notice_url": notice.get("notice_url", ""),
            "kind": notice["kind"], "conditions": rows, "verdict": verdict, "model_level_only": model_level,
            "manual_review": any(r["state"] == "manual_review" for r in rows),
            "remedy_quote": notice["fields"].get(notice.get("remedy_field") or "", ""),
            "remedy_field": notice.get("remedy_field") or "", "digest": notice.get("digest", "")}


def relevant(candidate: dict) -> bool:
    """Show a notice when the model relates (exact or near) or the brand is met; vehicles and seats were
    already selected by the source query."""
    if candidate["kind"] in ("vehicle", "seat", "food", "drug"):
        return True
    rows = {r["field"]: r for r in candidate["conditions"]}
    model = rows.get("model")
    brand = rows.get("brand")
    return bool((model and model["state"] in ("met", "near")) or (brand and brand["state"] == "met"))


# ---------------------------------------------------------------- the overall decision

ASKS = {
    "lot": "Add the lot code printed on the label",
    "serial": "Add the serial number printed on the label",
    "production_date": "Add the production date printed on the label",
    "best_by": "Add the best-by date printed on the package",
    "model": "Check the model on the label against the notice's model list",
    "brand": "Add the brand printed on the label",
    "product_name": "Add the product name printed on the package",
    "make": "Add the vehicle make", "model_year": "Add the model year", "upc": "Add the UPC",
}


def _gap(c: dict, r: dict) -> tuple[str, str]:
    """(reason, ask) for one condition row of a possible candidate that is missing, near or needs manual review."""
    if r["state"] == "missing":
        return f"{c['notice_number']} requires {r['notice_condition']}; the label value is missing", ASKS.get(r["field"], "Add this value")
    if r["state"] == "near":
        return (f"label {r['field_name'].lower()} {r['label_value']} {r['note']} ({c['notice_number']})",
                ASKS["model"] + "; or open the official notice")
    return (f"{c['notice_number']}: {r['notice_condition']}: {r['note']}",
            "Manual review: compare the label with the original notice on the official page")


def _gaps_of(c: dict, seen: set, out: list) -> None:
    """Add every gap of one possible candidate that was not listed yet."""
    for r in c["conditions"]:
        if r["state"] not in ("missing", "near", "manual_review"):
            continue
        key = (r["field"], r["state"], c["notice_number"])
        if key in seen:
            continue
        seen.add(key)
        reason, ask = _gap(c, r)
        out.append((r["field"], reason, ask, True))


def missing_for(cands: list) -> list:
    """What exactly is missing for the possible candidates: [(field, reason, ask, blocking)]."""
    out: list = []
    seen: set = set()
    for c in cands:
        if c["verdict"] != "possible":
            continue
        _gaps_of(c, seen, out)
        if c["model_level_only"]:
            out.append(("vin_status", f"{c['notice_number']} covers the {c['title'].split(':')[0]} model; that does not prove a specific vehicle is affected",
                        "Enter your VIN (17 characters) at nhtsa.gov/recalls", True))
    return out


def decide(category: str, candidates: list, unchecked: list) -> str:
    if category not in CATEGORIES:
        return "incomplete"
    verdicts = [c["verdict"] for c in candidates]
    if "matches" in verdicts:
        return "matches"
    if unchecked:
        return "incomplete"
    if "possible" in verdicts:
        return "possible"
    return "no_match"


BACKGROUND_KINDS = ("food", "drug")   # openFDA enforcement records: background only, no remedy field, no lifecycle tracking


def compose_summary(status: str, candidates: list, checked: list, unchecked: list, query: dict, category: str) -> str:
    """The program's own plain-language summary. Never says safe, never recalled or that no recall exists."""
    if status == "matches":
        c = next(x for x in candidates if x["verdict"] == "matches")
        if c["kind"] in BACKGROUND_KINDS:   # enforcement records are background only and have no remedy field
            return (f"The label meets every listed condition of enforcement record {c['notice_number']} ({c['title']}). "
                    "Enforcement records are background only: confirm the recall and what to do on FDA's official recall page.")
        return (f"The label meets every listed condition of notice {c['notice_number']} ({c['title']}). "
                "Follow the remedy in the original notice and confirm it on the official page.")
    if status == "possible":
        c = next(x for x in candidates if x["verdict"] == "possible")
        gaps = [r["field_name"].lower() for r in c["conditions"] if r["state"] in ("missing", "near", "manual_review")]
        if c["model_level_only"] and not gaps:
            return (f"Notice {c['notice_number']} covers this make, model and year. A model-level notice does not prove "
                    "a specific vehicle is involved: check the VIN at NHTSA's official lookup.")
        what = "Enforcement record" if c["kind"] in BACKGROUND_KINDS else "Notice"
        return (f"{what} {c['notice_number']} may relate to this item, but the {', '.join(dict.fromkeys(gaps))} "
                "could not be confirmed. Nothing is confirmed until that is resolved.")
    if status == "no_match":
        names = ", ".join(s["source"] for s in checked) or "none"
        return (f"No notice in the sources checked ({names}) matched this query. Sources have coverage limits and update "
                "delays, so this is not a statement about the item's history.")
    if category not in CATEGORIES:
        return (f"The check could not complete: the category '{category}' is not covered by the connected sources. "
                "This is not a 'no match'.")
    names = ", ".join(u["source"] for u in unchecked)
    return (f"The check could not complete: {names} could not be checked ({'; '.join(u['reason'] for u in unchecked)}). "
            "This is not a 'no match'. Try again later.")


def user_facing_strings(data: dict, missing: list) -> list:
    """Every sentence this product writes itself. Quotes from notices, titles and label values are excluded:
    they are the source's or the user's words and are shown as quotes."""
    out = [data.get("status_text", ""), data.get("summary", ""), data.get("explanation", ""), data.get("snapshot_notice", "")]
    out += [w.get("text", "") for w in data.get("source_warnings", [])]
    for c in data.get("candidates", []):
        out += [c.get("verdict_text", ""), c.get("background_note", "")] + [r.get("note", "") for r in c.get("conditions", [])]
    for m in missing:
        out += [m.get("reason", ""), m.get("ask", "")]
    return [s for s in out if s]


def guard(strings: list) -> list:
    """Return the forbidden phrases found (never 'safe', 'never recalled', 'no recall exists')."""
    found = []
    for s in strings:
        for rx in FORBIDDEN:
            m = rx.search(s)
            if m:
                found.append({"phrase": m.group(0), "in": s[:160]})
    return found

