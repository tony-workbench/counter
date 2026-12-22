"""From the lines of a bill to everyone's share. Every decision here is code, in whole minor units.

A reading is the bill as copied: {"currency", "lines": [{"item", "qty", "price"}], "subtotal", "charges": [{"label",
"kind", "amount", "included"}], "total"}. An amount is the text as printed ("45.000", "$12.50", "(3.00)") or an
int of minor units; a float is never an amount. A mapping says who had what: {"people", "lines": [{"line", "who",
"parts"}], "rest", "tip", "tip_confirmed", "fixes"}.

settle(reading, mapping, usual_tip) returns one of
  {"status": "split", ...}   shares add up to the total exactly
  {"status": "flag", ...}    the bill as read does not add up: which line looks misread, never a split
  {"status": "ask", ...}     something only the buyer can say (who had a line, an unreadable price, a second tip)

- check(): do the items add up to the subtotal, and subtotal plus charges to the total? If not, name the line that
  most likely was misread, or say a line may be missing.
- split(): each person's items (shared items evenly, or by the parts given), then tax, tip, service and discounts in
  proportion to their items, rounded so the shares add up exactly to the total (largest remainder).
"""
from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from typing import Any, Callable, Iterator, Optional

from ..core.money import MINOR_DIGITS, Money

CHARGE_KINDS = ("tax", "service", "tip", "discount", "rounding", "other")
MAX_TIP_PCT = 50


class ReadError(ValueError):
    """A printed amount that cannot be turned into money."""


# ---------------------------------------------------------------- printed amounts
def _clean(text: Any) -> tuple[str, bool]:
    s = str(text).strip().replace("\u2212", "-")
    neg = s.startswith("-") or s.endswith("-") or (s.startswith("(") and s.endswith(")"))
    if re.search(r"\d[^0-9.,]+\d", s):          # digits, something else, digits again: two numbers, not one
        raise ReadError(f"ambiguous amount: {text!r}")
    if "-" in s:
        if s.count("-") != 1 or re.search(r"\d.*-.*\d", s):
            raise ReadError(f"ambiguous sign: {text!r}")
        neg = True
    s = re.sub(r"[^0-9.,]", "", s)
    return s, neg


def parse(text: Any, decimals: int) -> int:
    """Whole minor units. An int is minor units already. In printed text a separator followed by 3 digits is a
    thousands separator; a final separator followed by 1-2 digits is the decimal point."""
    if text is None or isinstance(text, (bool, float)):
        raise ReadError("missing")
    if isinstance(text, int):
        return text
    if "?" in str(text):
        raise ReadError(f"a digit could not be read in {text!r}")
    s, neg = _clean(text)
    if not re.search(r"\d", s):
        raise ReadError(f"no digits in {text!r}")
    m = re.search(r"[.,](\d{1,2})$", s)
    if m:
        whole, frac = s[: m.start()], m.group(1).ljust(2, "0")
    else:
        whole, frac = s, "00"
    if re.search(r"[.,](?!\d{3}(?:[.,]|$))", whole):
        raise ReadError(f"odd separators in {text!r}")
    whole = re.sub(r"[.,]", "", whole) or "0"
    if decimals == 0 and frac != "00":
        raise ReadError(f"cents on a bill in a currency without cents: {text!r}")
    units = int(whole) * 100 + int(frac) if decimals == 2 else int(whole)
    return -units if neg else units


def _one_slip(a: int, b: int) -> bool:
    """True if b could be a misread of a: one digit changed, one digit dropped or added, or two neighbours swapped."""
    x, y = str(abs(a)), str(abs(b))
    if x == y:
        return False
    if len(x) == len(y):
        diff = [i for i in range(len(x)) if x[i] != y[i]]
        if len(diff) == 1:
            return True
        return len(diff) == 2 and diff[1] == diff[0] + 1 and x[diff[0]] == y[diff[1]] and x[diff[1]] == y[diff[0]]
    short, long_ = (x, y) if len(x) < len(y) else (y, x)
    if len(long_) - len(short) != 1:
        return False
    return any(long_[:i] + long_[i + 1:] == short for i in range(len(long_)))


def suspects(values: list[int], gap: int) -> list[int]:
    """Indexes of values that, read as value+gap instead, differ by one digit slip (a likely misread)."""
    return [i for i, v in enumerate(values) if v + gap >= 0 and _one_slip(v, v + gap)]


def check(lines: list[int], subtotal: int | None, charges: list[int], total: int | None) -> dict[str, Any]:
    """Code's yes/no on whether a reading adds up. Returns {"ok": True} or a problem:
    {"ok": False, "where": "items"|"total"|"missing_total"|"no_items", "gap": int,
     "suspect": ("line"|"subtotal"|"charge"|"total", index) or None, "either": [...]}."""
    items = sum(lines)
    if total is None:
        return {"ok": False, "where": "missing_total", "gap": 0, "suspect": None}
    if not lines:
        return {"ok": False, "where": "no_items", "gap": 0, "suspect": None}
    if subtotal is not None and items != subtotal:
        # some bills print a charge (a member discount, say) above the subtotal: the order on paper is
        # unknown, so accept any split of the charges into "before the subtotal" and "after" that adds up exactly
        if len(charges) <= 8:
            for mask in range(1, 1 << len(charges)):
                before = sum(c for i, c in enumerate(charges) if mask >> i & 1)
                if items + before == subtotal and subtotal + sum(charges) - before == total:
                    return {"ok": True}
        gap = subtotal - items                  # how much the lines would need to change
        s = suspects(lines, gap)
        if len(s) == 1:
            return {"ok": False, "where": "items", "gap": gap, "suspect": ("line", s[0])}
        either = [("line", i) for i in s] if 1 < len(s) <= 3 else []
        # or the subtotal itself was misread, and the lines plus charges make the total
        if items + sum(charges) == total:
            return {"ok": False, "where": "items", "gap": gap, "suspect": ("subtotal", 0)}
        return {"ok": False, "where": "items", "gap": gap, "suspect": None, "either": either}
    base = items
    if base + sum(charges) != total:
        gap = total - base - sum(charges)
        cands = [("line", i) for i in suspects(lines, gap)] if subtotal is None else []
        cands += [("charge", i) for i in suspects(charges, gap)]
        cands += [("total", 0)] if _one_slip(total, total - gap) else []
        return {"ok": False, "where": "total", "gap": gap, "suspect": cands[0] if len(cands) == 1 else None,
                "either": cands if 1 < len(cands) <= 3 else []}
    return {"ok": True}


def largest_remainder(exact: dict[str, Fraction], total: int) -> dict[str, int]:
    """Round each exact share to whole minor units so they add up to total exactly.
    Floors first, then one unit each to the largest remainders (ties: name order)."""
    floor = {k: (v.numerator // v.denominator) for k, v in exact.items()}
    left = total - sum(floor.values())
    order = sorted(exact, key=lambda k: (-(exact[k] - floor[k]), k))
    for k in order[:left]:
        floor[k] += 1
    return floor


def split(lines: list[int], who: list[dict[str, Fraction]], total: int) -> dict[str, Any]:
    """lines: item amounts in minor units. who[i]: person -> part of line i (parts of a line sum to 1).
    total: what the group pays (the bill's total plus any tip added).
    Returns {"shares": {person: units}, "items": {person: Fraction units of items}, "exact": {person: Fraction}}."""
    if len(lines) != len(who):
        raise ValueError("each line needs its own allocation")
    items_total = sum(lines)
    if items_total <= 0:
        raise ValueError("no item amounts to split by")
    mine = {}
    for amount, parts in zip(lines, who):
        if amount == 0 and not parts:
            continue
        if any(part < 0 for part in parts.values()) or sum(parts.values()) != 1:
            raise ValueError("each line must be shared out completely with non-negative parts")
        for person, part in parts.items():
            mine[person] = mine.get(person, Fraction(0)) + part * amount
    exact = {p: v * total / items_total for p, v in mine.items()}   # tax, tip, service, discounts in proportion
    shares = largest_remainder(exact, total)
    if sum(shares.values()) != total:
        raise ValueError("shares do not add up to the total")
    return {"shares": shares, "items": mine, "exact": exact}


# ---------------------------------------------------------------- the reading
def name_of(n: Any) -> str:
    n = re.sub(r"\s+", " ", str(n or "").strip().lower())
    return "you" if n in ("i", "me", "myself", "my", "you") else n


def show(n: str) -> str:
    return "You" if n == "you" else n[:1].upper() + n[1:]


def money(units: int, currency: str) -> dict[str, Any]:
    return Money(units, currency).to_json()


def _copy(reading: dict[str, Any]) -> dict[str, Any]:
    return {**reading, "lines": [dict(l) for l in reading.get("lines") or []], "charges": [dict(c) for c in reading.get("charges") or []]}


def fold_item_discounts(reading: dict[str, Any]) -> dict[str, Any]:
    """A negative line right under an item is that item's own discount: fold it into the item, so it goes to whoever
    had the item. Anything that cannot be folded is left for parse_reading to refuse."""
    dec = MINOR_DIGITS.get(reading.get("currency"))
    if dec is None:
        return reading
    out = []
    for l in (dict(l) for l in reading.get("lines") or []):
        try:
            v = parse(l.get("price"), dec)
        except ReadError:
            out.append(l)
            continue
        if v < 0 and out:
            try:
                prev = parse(out[-1].get("price"), dec)
            except ReadError:
                out.append(l)
                continue
            if prev + v >= 0:
                out[-1] = {**out[-1], "price": prev + v, "item": f"{out[-1].get('item') or '?'} (after {l.get('item') or 'discount'})"}
                continue
        out.append(l)
    return {**reading, "lines": out}


def _amount_fields(reading: dict[str, Any]) -> Iterator[tuple[tuple[Any, ...], Any]]:
    """(path, value) for every amount in a reading."""
    for i, l in enumerate(reading.get("lines") or []):
        yield ("lines", i, "price"), l.get("price")
    for i, c in enumerate(reading.get("charges") or []):
        yield ("charges", i, "amount"), c.get("amount")
    yield ("subtotal",), reading.get("subtotal")
    yield ("total",), reading.get("total")


def _put(reading: dict[str, Any], path: tuple[Any, ...], value: Any) -> dict[str, Any]:
    r = _copy(reading)
    if len(path) == 1:
        r[path[0]] = value
    else:
        r[path[0]][path[1]][path[2]] = value
    return r


def parse_reading(reading: dict[str, Any]) -> dict[str, Any]:
    """Numbers out of the copied text. Raises ReadError naming the part that could not be read."""
    dec = MINOR_DIGITS[reading["currency"]]
    lines = []
    for i, l in enumerate(reading.get("lines") or []):
        try:
            lines.append(parse(l.get("price"), dec))
        except ReadError as e:
            raise ReadError(f"the price of line {i + 1} ({l.get('item') or '?'})") from e
    charges, labels = [], []
    tip_line = service = False
    for c in reading.get("charges") or []:
        if c.get("included"):
            continue
        kind = c.get("kind") if c.get("kind") in CHARGE_KINDS else "other"
        try:
            v = parse(c.get("amount"), dec)
        except ReadError as e:
            raise ReadError(f"the {c.get('label') or kind} amount") from e
        charges.append(-abs(v) if kind == "discount" else v)
        labels.append(c.get("label") or kind)
        tip_line |= kind == "tip"
        service |= kind == "service"
    sub, tot = reading.get("subtotal"), reading.get("total")
    try:
        subtotal = parse(sub, dec) if sub not in (None, "") else None
    except ReadError as e:
        raise ReadError("the subtotal") from e
    try:
        total = parse(tot, dec) if tot not in (None, "") else None
    except ReadError as e:
        raise ReadError("the total") from e
    if total is None and subtotal is not None and not charges:
        total = subtotal                      # no total line and nothing added: the subtotal is what is paid
    if any(v < 0 for v in lines):
        bad = next(i for i, v in enumerate(lines) if v < 0)
        raise ReadError(f"negative:line {bad + 1} ({reading['lines'][bad].get('item') or '?'})")
    return {"decimals": dec, "lines": lines, "charges": charges, "labels": labels,
            "subtotal": subtotal, "total": total, "tip_line": tip_line, "service": service}


def fill_unclear_digit(reading: dict[str, Any]) -> tuple[dict[str, Any], Optional[str]]:
    """A reader writes "?" for a digit it cannot see. If exactly one amount has exactly one such digit, and exactly one
    digit 0-9 makes the bill add up, code uses that digit and says so. Otherwise nothing changes."""
    unclear = [(path, text) for path, text in _amount_fields(reading) if isinstance(text, str) and "?" in text]
    if len(unclear) != 1 or unclear[0][1].count("?") != 1:
        return reading, None
    path, text = unclear[0]
    fits = []
    for d in "0123456789":
        r = _put(reading, path, text.replace("?", d))
        try:
            p = parse_reading(r)
        except ReadError:
            continue
        if p["total"] is not None and check(p["lines"], p["subtotal"], p["charges"], p["total"])["ok"]:
            fits.append((d, r))
    if len(fits) != 1:
        return reading, None
    d, r = fits[0]
    where = "the total" if path == ("total",) else "the subtotal" if path == ("subtotal",) else (
        f"line {path[1] + 1}" if path[0] == "lines" else f"the {reading['charges'][path[1]].get('label') or 'charge'}")
    return r, f"one digit of {where} was hard to read; {text.replace('?', d)} is the only reading that adds up"


def _apply_fix(r: dict[str, Any], what: str, amount: Any) -> None:
    """Put one corrected amount where `what` says: the subtotal, the total, a line by number, a charge by number or name."""
    numbered = re.fullmatch(r"charge\s*#\s*(\d+)", what)
    if what in ("subtotal", "total"):
        r[what] = amount
        return
    if numbered:                      # "charge #2": the second charge, whatever it is called
        if 1 <= int(numbered.group(1)) <= len(r["charges"]):
            r["charges"][int(numbered.group(1)) - 1]["amount"] = amount
        return
    if what.isdigit() and 1 <= int(what) <= len(r["lines"]):
        r["lines"][int(what) - 1]["price"] = amount
        return
    if what.startswith("charge"):
        name = what.split(":", 1)[-1].strip()
        hits = [c for c in r["charges"] if name and (name in str(c.get("label") or "").lower() or name == c.get("kind"))]
        if len(hits) == 1:          # only when it names exactly one charge
            hits[0]["amount"] = amount


def apply_fixes(reading: dict[str, Any], fixes: Any) -> dict[str, Any]:
    """The buyer's own corrections of what the bill says ("line 3 is 15.00") replace what was copied."""
    r = _copy(reading)
    for fx in fixes if isinstance(fixes, list) else []:
        if not isinstance(fx, dict):
            continue
        what, amount = str(fx.get("what", "")).strip().lower(), fx.get("amount")
        if amount in (None, "") or isinstance(amount, (bool, float)):
            continue
        _apply_fix(r, what, amount)
    return r


def line_name(reading: dict[str, Any], i: int) -> str:
    return str(reading["lines"][i].get("item") or "").strip() or f"line {i + 1}"


def _flag_part(c: tuple[str, int], p: dict[str, Any], names: list[str], f: Callable[[int], str]) -> str:
    if c[0] == "line":
        return f"line {c[1] + 1} ({names[c[1]]} {f(p['lines'][c[1]])})"
    return "the total" if c[0] == "total" else f"the {p['labels'][c[1]]} line ({f(p['charges'][c[1]])})"


def _flag_tail(p: dict[str, Any], chk: dict[str, Any], names: list[str], f: Callable[[int], str]) -> str:
    """Which part looks misread, and the question to ask about it."""
    s = chk["suspect"]
    if s and s[0] == "line":
        i = s[1]
        return (f" Line {i + 1}, {names[i]} {f(p['lines'][i])}, looks misread: {f(p['lines'][i] + chk['gap'])} would make it add up. "
                "What does that line say?")
    if s and s[0] == "charge":
        i = s[1]
        return f" The {p['labels'][i]} line, {f(p['charges'][i])}, looks misread. What does it say?"
    if s and s[0] == "subtotal":
        return " The subtotal looks misread. What does it say?"
    if s and s[0] == "total":
        return " The total looks misread. What does it say?"
    if chk.get("either"):
        ws = [_flag_part(c, p, names, f) for c in chk["either"]]
        tail = f"{', '.join(ws[:-1])} or {ws[-1]} looks misread. What does the paper say?"
        return " " + tail[0].upper() + tail[1:]
    return " A line may be cut off, missing or misread. Which one is it?"


def flag_text(reading: dict[str, Any], p: dict[str, Any], chk: dict[str, Any]) -> str:
    cur = reading["currency"]
    f = lambda u: Money(u, cur).fmt()  # noqa: E731
    names = [line_name(reading, i) for i in range(len(reading["lines"]))]
    items = sum(p["lines"])
    if chk["where"] == "missing_total":
        return "I can't find the total on this bill, so I can't check it adds up. What does the total say?"
    if chk["where"] == "no_items":
        return "I can't find any items on this bill. Which lines does it have?"
    if chk["where"] == "items":
        head = f"The items add up to {f(items)}, but the subtotal says {f(p['subtotal'])}."
    else:
        base = p["subtotal"] if p["subtotal"] is not None else items
        parts = " + ".join([f(base)] + [f"{lab} {f(v)}" for lab, v in zip(p["labels"], p["charges"])])
        head = f"{parts} = {f(base + sum(p['charges']))}, but the total says {f(p['total'])}."
    return head + _flag_tail(p, chk, names, f) + " I won't split a bill that doesn't add up."


def suspect_of(reading: dict[str, Any], p: dict[str, Any], chk: dict[str, Any]) -> tuple[Optional[dict[str, Any]], list[dict[str, Any]]]:
    """The part that looks misread, for a screen: which line, what was read and what would make the bill add up."""
    cur = reading["currency"]

    def one(c: tuple[str, int], with_fix: bool) -> dict[str, Any]:
        kind, i = c
        if kind == "line":
            out = {"kind": "line", "line": i + 1, "item": line_name(reading, i), "read_as": money(p["lines"][i], cur)}
            if with_fix:
                out["would_add_up"] = money(p["lines"][i] + chk["gap"], cur)
            return out
        if kind == "charge":
            return {"kind": "charge", "label": p["labels"][i], "read_as": money(p["charges"][i], cur)}
        return {"kind": kind, "read_as": money(p[kind], cur) if p.get(kind) is not None else None}
    return (one(chk["suspect"], True) if chk.get("suspect") else None), [one(c, False) for c in chk.get("either") or []]


# ---------------------------------------------------------------- who had what
def who_had(reading: dict[str, Any], mapping: dict[str, Any]) -> tuple[list[dict[str, Fraction]], list[int], list[str], list[int]]:
    """Per line: person -> part (parts of a line add up to 1).
    Returns (who, unassigned line indexes, people, line indexes whose parts could not be used)."""
    n = len(reading["lines"])
    people = [name_of(x) for x in mapping.get("people") or [] if name_of(x)] if isinstance(mapping.get("people"), list) else []
    weights = [dict() for _ in range(n)]
    bad = []
    for e in mapping.get("lines") if isinstance(mapping.get("lines"), list) else []:
        if not isinstance(e, dict) or isinstance(e.get("line"), (bool, float)):
            continue
        try:
            i = int(e.get("line")) - 1
        except (TypeError, ValueError):
            continue
        if not 0 <= i < n:
            continue
        names = [name_of(x) for x in e.get("who") or [] if name_of(x)] if isinstance(e.get("who"), list) else []
        parts = e.get("parts")
        ws = [Fraction(1)] * len(names)
        if parts is not None:
            try:
                ok = isinstance(parts, list) and len(parts) == len(names) and all(
                    not isinstance(x, bool) and Fraction(str(x)) > 0 for x in parts)
            except (ValueError, ZeroDivisionError):
                ok = False
            if not ok:
                bad.append(i)
                continue
            ws = [Fraction(str(x)) for x in parts]
        for who, w in zip(names, ws):
            weights[i][who] = weights[i].get(who, Fraction(0)) + w
            if who not in people:
                people.append(who)
    rest = [name_of(x) for x in mapping.get("rest") or [] if name_of(x)] if isinstance(mapping.get("rest"), list) else []
    for x in rest:
        if x not in people:
            people.append(x)
    unassigned = []
    for i in range(n):
        if not weights[i] and rest and i not in bad:
            weights[i] = {x: Fraction(1) for x in dict.fromkeys(rest)}
        if not weights[i]:
            unassigned.append(i)
    who = [{k: v / sum(w.values()) for k, v in w.items()} if w else {} for w in weights]
    return who, unassigned, people, sorted(set(bad))


def _pct(text: Any) -> Optional[Decimal]:
    if isinstance(text, (bool, float)):
        return None
    m = re.fullmatch(r"\s*([0-9]+(?:[.,][0-9]+)?)\s*%?\s*", str(text))
    return Decimal(m.group(1).replace(",", ".")) if m else None


def _unreadable(e: ReadError) -> dict[str, Any]:
    if str(e).startswith("negative:"):
        return {"status": "ask", "reason": "unreadable", "field": "bill",
                "message": f"{str(e)[9].upper()}{str(e)[10:]} shows a negative price. What does it say?"}
    return {"status": "ask", "reason": "unreadable", "field": "bill", "message": f"I can't read {e} on this bill. What does it say?"}


def _bill_problem(reading: dict[str, Any], p: dict[str, Any], cur: str) -> Optional[dict[str, Any]]:
    """The flag for a bill that does not add up, or the question for one with nothing to split; None when it can be split."""
    chk = check(p["lines"], p["subtotal"], p["charges"], p["total"])
    if not chk["ok"]:
        base = p["subtotal"] if p["subtotal"] is not None else sum(p["lines"])
        sums = {"items": sum(p["lines"]), "subtotal": p["subtotal"], "charges": [[lab, v] for lab, v in zip(p["labels"], p["charges"])],
                "total": p["total"], "adds_to": base + sum(p["charges"])}
        suspect, either = suspect_of(reading, p, chk)
        return {"status": "flag", "reason": chk["where"], "gap": chk["gap"], "suspect": suspect, "either": either, "sums": sums,
                "currency": cur, "message": flag_text(reading, p, chk)}
    if p["total"] <= 0:
        return {"status": "ask", "reason": "zero_total", "field": "bill", "message": "The total is zero, so there is nothing to split."}
    if sum(p["lines"]) <= 0:
        return {"status": "ask", "reason": "no_items", "field": "bill",
                "message": "I can't see any priced items on this bill, so I can't tell who owes what. What did each person have?"}
    return None


def _owners(reading: dict[str, Any], mapping: dict[str, Any],
            p: dict[str, Any]) -> tuple[list[dict[str, Fraction]], list[str], Optional[dict[str, Any]]]:
    """(who had each line, the people, the question to ask when a line has no usable owner)."""
    who, unassigned, people, bad = who_had(reading, mapping)
    if bad:
        names = ", ".join(line_name(reading, i) for i in bad)
        return who, people, {"status": "ask", "reason": "parts", "field": "who", "lines": [i + 1 for i in bad],
                             "message": f"How was {names} shared? I couldn't use the parts given."}
    unassigned = [i for i in unassigned if p["lines"][i] != 0]     # a free line needs no owner
    if unassigned:
        names = ", ".join(line_name(reading, i) for i in unassigned)
        return who, people, {"status": "ask", "reason": "unassigned", "field": "who", "lines": [i + 1 for i in unassigned],
                             "message": f"Who had {names}?"}
    return who, people, None


def _tip(mapping: dict[str, Any], p: dict[str, Any], usual_tip: Any, cur: str) -> tuple[int, str, Optional[dict[str, Any]]]:
    """(the tip to add in minor units, how to name it, the question to ask when the tip needs the buyer's word)."""
    f = lambda u: Money(u, cur).fmt()  # noqa: E731
    items = sum(p["lines"])
    tip, tip_note = 0, ""
    t = mapping.get("tip") if isinstance(mapping.get("tip"), dict) else {}
    confirmed = mapping.get("tip_confirmed") is True
    asked = t.get("percent") not in (None, "") or t.get("amount") not in (None, "")
    if asked and p["tip_line"] and not confirmed:
        return 0, "", {"status": "ask", "reason": "double_tip", "field": "tip_confirmed",
                       "message": "The bill already has a tip line. Add your tip on top of it? Say yes with the tip, or no."}
    if t.get("percent") not in (None, ""):
        pct = _pct(t["percent"])
        if pct is None or (pct > MAX_TIP_PCT and not confirmed):
            return 0, "", {"status": "ask", "reason": "big_tip", "field": "tip_confirmed",
                           "message": f"A tip of {str(t['percent']).rstrip('% ')}%? Please confirm the tip."}
        tip = int((Decimal(items) * pct / 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))
        tip_note = f"tip {pct:g}%"
    elif t.get("amount") not in (None, ""):
        try:
            tip = parse(t["amount"], p["decimals"])
        except ReadError:
            return 0, "", {"status": "ask", "reason": "unreadable", "field": "add_tip", "message": "How much tip should I add?"}
        if tip < 0 or (tip * 100 > items * MAX_TIP_PCT and not confirmed):
            return 0, "", {"status": "ask", "reason": "big_tip", "field": "tip_confirmed", "message": f"A tip of {f(tip)}? Please confirm the tip."}
        tip_note = "tip"
    elif usual_tip and not (p["tip_line"] or p["service"]):
        pct = _pct(usual_tip)
        if pct is not None and 0 < pct <= MAX_TIP_PCT:
            tip = int((Decimal(items) * pct / 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))
            tip_note = f"your usual tip {pct:g}%"
    return tip, tip_note, None


def _had(reading: dict[str, Any], who: list[dict[str, Fraction]], s: dict[str, Any]) -> str:
    """What one person had, in words: each line, with the fraction when it was shared."""
    parts = []
    for i in s["items"]:
        part = who[i][s["person"]]
        parts.append(line_name(reading, i) if part == 1 else f"{part.numerator}/{part.denominator} {line_name(reading, i)}")
    return ", ".join(parts)


def _split_result(reading: dict[str, Any], p: dict[str, Any], who: list[dict[str, Fraction]], people: list[str],
                  tipped: tuple[int, str], filled: str | None) -> dict[str, Any]:
    cur = reading.get("currency")
    f = lambda u: Money(u, cur).fmt()  # noqa: E731
    tip, tip_note = tipped
    pay = p["total"] + tip
    out = split(p["lines"], who, pay)
    order = [x for x in people if x in out["shares"]] + sorted(set(out["shares"]) - set(people))
    shares = [{"person": x, "amount": out["shares"][x], "shown": f(out["shares"][x]),
               "items": [i for i, w in enumerate(who) if x in w]} for x in order]
    for s in shares:
        s["had"] = _had(reading, who, s)
    if len(shares) > 1 and all(len(w) == len(shares) and len(set(w.values())) == 1 for w in who if w):
        lead = ", ".join(f"{show(s['person'])} {s['shown']}" for s in shares) + " (everything shared evenly)"
    else:
        lead = "; ".join(f"{show(s['person'])} {s['shown']} ({s['had']})" for s in shares)
    how = f"bill {f(p['total'])} + {tip_note} {f(tip)}" if tip else "the bill's total"
    return {"status": "split", "currency": cur, "bill_total": p["total"], "tip": tip, "tip_note": tip_note, "total": pay,
            "shares": shares, "who": [{k: str(v) for k, v in w.items()} for w in who], "line_amounts": p["lines"],
            "nothing_assigned": [x for x in people if x not in out["shares"]], "note": filled, "reading": reading,
            "message": f"{lead}. Adds up to {f(pay)} ({how}). Tax{' and tip' if tip or p['tip_line'] or p['service'] else ''} "
                       "split in proportion to what each person had." + (f" Note: {filled}." if filled else "")}


def settle(reading: dict[str, Any], mapping: dict[str, Any], usual_tip: Any = None) -> dict[str, Any]:
    mapping = mapping if isinstance(mapping, dict) else {}
    cur = reading.get("currency")
    if cur not in MINOR_DIGITS:
        return {"status": "ask", "reason": "currency", "field": "bill.currency",
                "message": "Which currency is this bill in? I know " + ", ".join(sorted(MINOR_DIGITS)) + "."}
    reading = apply_fixes(reading, mapping.get("fixes"))
    reading, filled = fill_unclear_digit(reading)
    try:
        p = parse_reading(reading)
    except ReadError as e:
        return _unreadable(e)
    stop = _bill_problem(reading, p, cur)
    if stop is not None:
        return stop
    who, people, stop = _owners(reading, mapping, p)
    if stop is not None:
        return stop
    tip, tip_note, stop = _tip(mapping, p, usual_tip, cur)
    if stop is not None:
        return stop
    return _split_result(reading, p, who, people, (tip, tip_note), filled)
