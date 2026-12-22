"""Read a bank or card statement into charges, in memory only.

Understands the CSV layouts banks export (two card layouts and three checking layouts told apart by their header row)
and any CSV with a date, a description and an amount or debit column. Typed rows (date, description, amount) are read
the same way. Every charge keeps the line it came from and the exact character range of that line, so each finding
can quote it. Amounts are whole minor units (cents); no float touches one.

Some banks write money that left the account as a positive amount, others as a negative one. A layout known by its
header row has its own convention. For a bare date, description, amount export, and for typed rows, the statement
itself says which it is (`charge_sign`); when it does not, the reader raises `SignUnclear` and the person is asked.
"""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Callable


@dataclass(frozen=True)
class Charge:
    line: int            # 1-based physical line of the statement text (typed rows: the row number)
    day: date
    text: str            # the description exactly as the statement shows it
    amount: int          # money that left the account, in minor units, never negative
    start: int = 0       # [start, end) of the line in the statement text
    end: int = 0


class StatementError(ValueError):
    """The text could not be read as a statement. The message never quotes the statement."""


class SignUnclear(StatementError):
    """The statement does not show whether money that left is written positive or negative. The person is asked."""


SIGNS = {"positive": 1, "negative": -1}
# Words of a line that is money coming in, whatever the export's convention. Kept narrow on purpose: "payment" and
# "credit" alone also appear on money going out (a card payment from a checking account).
CREDIT_WORDS = re.compile(r"(?i)\b(payment\s+(received|thank\s+you)|thank\s+you|refund(ed)?|reversal|payroll|paycheck|salary|"
                          r"direct\s+dep(osit)?|deposit|interest\s+paid|cash\s?back)\b")


def charge_sign(amounts: list, said: str | None = None, usual: int | None = None) -> int:
    """+1 when money that left is written positive, -1 when it is written negative.

    `amounts` is [(signed minor units, description)]; `said` is the person's own answer ("positive" or "negative");
    `usual` is the convention to keep when the statement has no amounts to tell from. Every line votes: a plain line
    says charges have its sign, a line that reads as money coming in (a refund, a payroll deposit, "payment received")
    says charges have the other sign. One side with at least twice the votes of the other decides. Anything closer
    raises SignUnclear: the caller asks instead of guessing."""
    if said is not None:
        return SIGNS[said]
    votes = {1: 0, -1: 0}
    for minor, text in amounts:
        if minor:
            sign = 1 if minor > 0 else -1
            votes[-sign if CREDIT_WORDS.search(text or "") else sign] += 1
    if not votes[1] and not votes[-1]:
        return usual or 1
    if votes[1] >= 2 * votes[-1]:
        return 1
    if votes[-1] >= 2 * votes[1]:
        return -1
    raise SignUnclear("the statement does not show whether money you paid is written as a positive or a negative amount")


# Header layouts: which column holds what, and whether a charge is written negative.
LAYOUTS = {
    "card_transaction_date": {"date": "transaction date", "text": "description", "amount": "amount", "charge_sign": -1},
    "checking_posting_date": {"date": "posting date", "text": "description", "amount": "amount", "charge_sign": -1},
    "date_description_amount": {"date": "date", "text": "description", "amount": "amount", "charge_sign": 1},
    "checking_running_balance": {"date": "date", "text": "description", "amount": "amount", "charge_sign": -1},
    "card_posted_date_payee": {"date": "posted date", "text": "payee", "amount": "amount", "charge_sign": -1},
}
DATE_WORDS = ("transaction date", "posting date", "posted date", "date", "trans date")
TEXT_WORDS = ("description", "payee", "merchant", "name", "details")
DATE_FORMATS = ("%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d", "%d %b %Y", "%b %d, %Y", "%m-%d-%Y")
MAX_CHARGES = 3000   # about two busy years; also bounds the model calls one statement can cause
MAX_TEXT = 2_000_000


def layout_of(header: list) -> str | None:
    s = {c.strip().lower() for c in header}
    if {"transaction date", "post date", "description", "amount"} <= s:
        return "card_transaction_date"
    if {"details", "posting date", "description", "amount"} <= s:
        return "checking_posting_date"
    if {"date", "description", "amount", "running bal."} <= s:
        return "checking_running_balance"
    if {"posted date", "payee", "amount"} <= s:
        return "card_posted_date_payee"
    if {"date", "description", "amount"} <= s:
        return "date_description_amount"
    return None


def parse_day(s: str) -> date | None:
    s = s.strip()
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    return None


_GROUPED = r"\d{1,3}(?:%s\d{3})+"      # 1,204 or 1.204.500: every group after the first has three digits


def _plain_number(s: str) -> str | None:
    """Digits with the two marks an amount may carry, as digits with at most one decimal point; None when the marks
    cannot be told apart. A point is a decimal point unless a decimal comma follows it ("1.234,56"). A comma followed
    by one or two digits at the end is a decimal comma ("12,99", "1,5"); commas before groups of three digits are
    thousands marks ("1,204.50", "1,200"). Anything else ("1,2345", "1,23,456", "0,005") could be read two ways."""
    if "," not in s:
        if re.fullmatch(r"\d+(\.\d+)?", s):
            return s
        return s.replace(".", "") if re.fullmatch(_GROUPED % r"\.", s) else None
    if re.fullmatch(r"(\d+|%s),\d{1,2}" % (_GROUPED % r"\."), s):        # 12,99 and 1.234,56
        whole, frac = s.rsplit(",", 1)
        return whole.replace(".", "") + "." + frac
    if re.fullmatch(r"[1-9]\d{0,2}(,\d{3})+(\.\d+)?", s):                 # 1,200 and 1,204.50
        return s.replace(",", "")
    return None


def _bare(s: str) -> tuple:
    """(negative, the amount without sign, brackets, currency mark and spaces)."""
    s = s.strip()
    for ch in "$\u20ac\u00a3\u00a5 \u00a0":
        s = s.replace(ch, "")
    neg = s.startswith("(") and s.endswith(")")
    s = s.strip("()")
    if s.endswith("-"):
        neg, s = True, s[:-1]
    if s[:1] in ("+", "-"):
        neg, s = neg != (s[0] == "-"), s[1:]
    return neg, s


def unclear_amount(s: str) -> bool:
    """True for digits whose comma or point could be a decimal mark or a thousands mark: an amount, but which one is
    not known. Words, an empty cell and other text are not amounts at all and are not unclear."""
    _, s = _bare(s)
    return bool(re.fullmatch(r"\d[\d.,]*\d", s)) and "," in s and _plain_number(s) is None


def parse_minor(s: str, digits: int = 2) -> int | None:
    """"$1,204.50", "(12.99)", "12.99-", "12,99" or "1.234,56" as signed minor units; None when it is not an amount, or
    when its marks could be read two ways (`unclear_amount`). A third decimal is rounded half up, in whole numbers."""
    neg, s = _bare(s)
    s = _plain_number(s) if re.fullmatch(r"[\d.,]+", s or "x") else None
    if s is None:
        return None
    whole, _, frac = s.partition(".")
    frac = frac + "0" * (digits + 1)
    minor = int(whole) * 10 ** digits + (int(frac[:digits]) if digits else 0) + (1 if frac[digits] >= "5" else 0)
    return -minor if neg else minor


def _line_starts(text: str) -> list:
    """Character offset at which each physical line starts, splitting exactly where the csv reader does."""
    return [0] + [m.end() for m in re.finditer(r"\r\n|\r|\n", text)]


def read_csv(text: str, digits: int = 2, charges_are: str | None = None) -> tuple:
    """(layout, charges) of a statement given as CSV text. `charges_are` ("positive" or "negative") is the person's own
    word on how money that left is written; it is needed only when the statement itself does not show it."""
    base = 1 if text.startswith("\ufeff") else 0
    body = text[base:]
    reader = csv.reader(io.StringIO(body, newline=""))
    rows, first, last, end = [], [], [], 0
    try:
        for row in reader:              # a quoted field may span lines; keep the lines each row covers
            rows.append(row)
            first.append(end + 1)
            end = reader.line_num
            last.append(end)
    except csv.Error:
        raise StatementError("the text is not a readable CSV") from None
    starts = _line_starts(body)
    spans = []
    for a_line, b_line in zip(first, last):
        a = starts[a_line - 1]
        b = starts[b_line] if b_line < len(starts) else len(body)
        spans.append((base + a, base + a + len(body[a:b].rstrip("\r\n"))))
    for i, row in enumerate(rows):
        name = layout_of(row)
        lay = LAYOUTS.get(name) if name else _generic_layout(row)
        if lay:
            # A bare "Date,Description,Amount" export writes charges positive at one issuer and negative at others.
            return name or "generic", _rows(rows, i, lay, first, spans, digits, generic=name is None,
                                            plain=name == "date_description_amount", charges_are=charges_are)
    raise StatementError("no header with a date, a description and an amount column")


def _generic_layout(row: list[str]) -> dict[str, Any] | None:
    h = [c.strip().lower() for c in row]
    d = next((w for w in DATE_WORDS if w in h), None)
    t = next((w for w in TEXT_WORDS if w in h), None)
    if d and t and ("amount" in h or "debit" in h):
        return {"date": d, "text": t, "amount": "amount" if "amount" in h else None,
                "debit": "debit" if "debit" in h else None, "charge_sign": -1}
    return None


def _rows(rows: list[list[str]], header_at: int, lay: dict[str, Any], first: list[int], spans: list[tuple[int, int]], digits: int,
          generic: bool = False, plain: bool = False, charges_are: str | None = None) -> list[Charge]:
    h = [c.strip().lower() for c in rows[header_at]]
    di, ti = h.index(lay["date"]), h.index(lay["text"])
    ai = h.index(lay["amount"]) if lay.get("amount") else None
    bi = h.index(lay["debit"]) if lay.get("debit") else None
    ty = h.index("type") if "type" in h else None
    sign = lay["charge_sign"]
    rest = rows[header_at + 1:]
    if ai is not None and charges_are is not None:
        sign = SIGNS[charges_are]
    elif (generic or plain) and ai is not None:
        # No header tells these exports apart: the lines themselves say how a charge is written, or the person is asked.
        sign = charge_sign([(parse_minor(r[ai], digits), r[ti]) for r in rest
                            if len(r) > max(ai, ti, di) and r[ai].strip() and parse_day(r[di]) is not None
                            and (bi is None or not r[bi].strip())], usual=sign)
    out = []
    for k, row in enumerate(rest, start=header_at + 1):
        if len(row) <= max(di, ti, ai if ai is not None else 0, bi if bi is not None else 0):
            continue
        day = parse_day(row[di])
        if day is None:
            continue
        cell = row[bi] if bi is not None and row[bi].strip() else row[ai] if ai is not None else ""
        if unclear_amount(cell):     # never guessed and never dropped without a word: the person writes it one way
            raise StatementError(f"line {first[k]}: the amount could be read two ways, because its comma may be a decimal mark or a "
                                 "thousands mark. Write it with a decimal point and no other mark, as in 1234.56, and send the statement again")
        if bi is not None and row[bi].strip():
            v = parse_minor(row[bi], digits)
            amt = abs(v) if v is not None else None
        elif ai is not None:
            v = parse_minor(row[ai], digits) if row[ai].strip() else None
            amt = None if v is None else v * sign
        else:
            amt = None
        if amt is None or amt < 0:
            continue   # credits, payments, refunds and balance lines are not charges
        if amt == 0 and ty is not None and row[ty].strip().lower() not in ("sale", ""):
            continue
        text = row[ti].strip()
        if not text:
            continue
        out.append(Charge(first[k], day, text, amt, spans[k][0], spans[k][1]))
    return out


def read_rows(rows: Any, amount_of: Callable[[Any, int], int], digits: int = 2, charges_are: str | None = None) -> tuple:
    """(layout, charges, text) of typed rows. `amount_of(value)` gives signed minor units. Money that left is usually
    typed positive; rows copied from an export that writes it negative are read by the same rule as a CSV (charge_sign).
    `text` is the rows written one per line (date, tab, description, tab, amount); each charge's range points into it."""
    if not isinstance(rows, list) or not rows:
        raise StatementError("rows must be a list of {date, description, amount}")
    lines, parsed = [], []
    for n, r in enumerate(rows, start=1):
        if not isinstance(r, dict):
            raise StatementError(f"row {n} must be an object with date, description and amount")
        day = parse_day(r["date"]) if isinstance(r.get("date"), str) else None
        desc = r.get("description")
        if day is None:
            raise StatementError(f"row {n}: date must be YYYY-MM-DD")
        if not isinstance(desc, str) or not desc.strip() or len(desc) > 300 or re.search(r"[\t\r\n]", desc):
            raise StatementError(f"row {n}: description must be one line of text")
        minor = amount_of(r.get("amount"), n)
        shown = ("-" if minor < 0 else "") + (f"{abs(minor) // 10 ** digits}.{abs(minor) % 10 ** digits:0{digits}d}" if digits else str(abs(minor)))
        lines.append(f"{day.isoformat()}\t{desc.strip()}\t{shown}")
        parsed.append((day, desc.strip(), minor))
    text, out, at = "\n".join(lines), [], 0
    sign = charge_sign([(minor, desc) for _, desc, minor in parsed], charges_are)
    for n, (line, (day, desc, minor)) in enumerate(zip(lines, parsed), start=1):
        if minor * sign >= 0:      # an amount of the other sign is a credit or refund, never a charge
            out.append(Charge(n, day, desc, minor * sign, at, at + len(line)))
        at += len(line) + 1
    return "typed_rows", out, text


def read(text: str, digits: int = 2, charges_are: str | None = None) -> tuple:
    """(layout, charges) for a statement given as CSV text."""
    if not isinstance(text, str) or not text.strip():
        raise StatementError("the statement is empty")
    if len(text) > MAX_TEXT:
        raise StatementError("the statement is too long; send up to two years at a time")
    return read_csv(text, digits, charges_are)
