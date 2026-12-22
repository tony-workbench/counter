"""What every scorer shares: exact counts, strict comparisons, and the one way a fraction is reported."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any


def ratio(count: int, of: int) -> dict:
    """A fraction as it is reported everywhere: both whole numbers, and a percent rounded down to one decimal so
    that only a full count reads 100.0. Nothing to count is "not measured", never 0 or 100."""
    if isinstance(count, bool) or isinstance(of, bool) or not isinstance(count, int) or not isinstance(of, int) or not 0 <= count <= of:
        raise ValueError("a fraction needs whole numbers with 0 <= count <= of")
    if of == 0:
        return {"count": 0, "of": 0, "percent": None, "measured": False, "text": "not measured"}
    tenths = (1000 * count) // of
    percent = f"{tenths // 10}.{tenths % 10}"
    return {"count": count, "of": of, "percent": float(percent), "measured": True, "text": f"{count} of {of} ({percent}%)"}


def need(ok: Any, message: str) -> None:
    if not ok:
        raise ValueError(message)


def is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def whole(v: Any) -> int:
    """A whole amount: an int, a float that is exactly one, or text of digits with an optional sign."""
    if is_int(v):
        return v
    if isinstance(v, float) and v == v and abs(v) < 1e15 and v == int(v):
        return int(v)
    if isinstance(v, str) and len(v) <= 20 and v.strip().lstrip("+-").isdigit() and v.strip().isascii():
        return int(v.strip())
    raise ValueError("an amount is not a whole number")


def decimal(v: Any) -> Decimal:
    """An exact decimal from a number or numeric text; anything else, or a value that is not finite, is refused."""
    if isinstance(v, bool) or not isinstance(v, (int, float, str)) or (isinstance(v, str) and len(v) > 40):
        raise ValueError("a number is not a number")
    try:
        d = Decimal(str(v).strip())
    except InvalidOperation:
        raise ValueError("a number is not a number") from None
    if not d.is_finite():
        raise ValueError("a number is not finite")
    return d


def same(a: Any, b: Any) -> bool:
    """Equal as JSON values: true is not 1, 1 equals 1.0, lists in order, objects key by key."""
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b
    if isinstance(a, str) and isinstance(b, str):
        return a == b
    if a is None or b is None:
        return a is None and b is None
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        return set(a) == set(b) and all(same(a[k], b[k]) for k in a)
    return False
