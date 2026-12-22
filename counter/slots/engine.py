"""Slot arithmetic with no storage: opening hours, local and UTC time, daylight-saving changes, overlap.

Every instant is kept in UTC as text of one fixed shape (YYYY-MM-DDTHH:MM:SSZ), so text order is time order.
A slot grid is laid out in the local wall time of the first resource of a job. A wall time that does not exist on a
day (clocks go forward) yields no slot; a wall time that happens twice (clocks go back) yields two slots, each
marked "first" or "second" and written with its own UTC offset.
"""
from __future__ import annotations

import hashlib
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Iterable, Iterator
from zoneinfo import ZoneInfo

UTC = timezone.utc
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
MAX_RANGE_DAYS = 31
MAX_MINUTES = 24 * 60
STAMP = "%Y-%m-%dT%H:%M:%SZ"


class SlotInputError(ValueError):
    """An input the scheduling rules cannot read."""


def iso(dt: datetime) -> str:
    return dt.astimezone(UTC).replace(microsecond=0).strftime(STAMP)


def parse_utc(text: str) -> datetime:
    return datetime.strptime(text, STAMP).replace(tzinfo=UTC)


def zone(name: Any) -> ZoneInfo:
    if not isinstance(name, str) or not name.strip():
        raise SlotInputError("zone must be an IANA time zone name")
    try:
        return ZoneInfo(name.strip())
    except (KeyError, ValueError, OSError):
        raise SlotInputError(f"unknown time zone {name[:60]}") from None


def whole(value: Any, name: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise SlotInputError(f"{name} must be a whole number from {low} to {high}")
    return value


def minutes_of(text: Any) -> int:
    """'HH:MM' as minutes after local midnight; '24:00' is the end of the day."""
    try:
        if not isinstance(text, str) or len(text) != 5 or text[2] != ":":
            raise ValueError
        h, m = int(text[:2]), int(text[3:])
        if not (0 <= h <= 24 and 0 <= m <= 59) or (h == 24 and m):
            raise ValueError
    except ValueError:
        raise SlotInputError("opening hours are written HH:MM, from 00:00 to 24:00") from None
    return h * 60 + m


def clean_hours(hours: Any) -> dict[str, list[list[str]]]:
    """Weekly opening hours as {day: [[open, close], ...]} for mon..sun, windows in order and not overlapping."""
    if not isinstance(hours, dict) or not hours:
        raise SlotInputError("hours must map week days (mon..sun) to lists of [open, close]")
    out = {d: [] for d in DAYS}
    for day, windows in hours.items():
        if day not in DAYS:
            raise SlotInputError("week days are mon, tue, wed, thu, fri, sat, sun")
        if not isinstance(windows, list):
            raise SlotInputError(f"{day} must be a list of [open, close]")
        seen = []
        for w in windows:
            if not isinstance(w, (list, tuple)) or len(w) != 2:
                raise SlotInputError(f"{day} must be a list of [open, close]")
            a, b = minutes_of(w[0]), minutes_of(w[1])
            if a >= b:
                raise SlotInputError(f"{day}: a window must close after it opens")
            seen.append((a, b, [w[0], w[1]]))
        seen.sort()
        if any(x[1] > y[0] for x, y in zip(seen, seen[1:])):
            raise SlotInputError(f"{day}: opening windows overlap")
        out[day] = [x[2] for x in seen]
    return out


def windows_on(hours: dict[str, list[list[str]]], day: date) -> list[tuple[int, int]]:
    return [(minutes_of(a), minutes_of(b)) for a, b in hours.get(DAYS[day.weekday()], [])]


def resolve_local(wall: datetime, tz: ZoneInfo) -> list[datetime]:
    """The UTC instants a local wall time stands for: none (skipped hour), one, or two (repeated hour), in order."""
    found = []
    for fold in (0, 1):
        instant = wall.replace(tzinfo=tz, fold=fold).astimezone(UTC)
        if instant.astimezone(tz).replace(tzinfo=None) == wall and instant not in found:
            found.append(instant)
    return sorted(found)


def local_text(instant: datetime, tz: ZoneInfo) -> str:
    """Local time with its UTC offset, which tells a repeated hour's two readings apart."""
    return instant.astimezone(tz).replace(microsecond=0).isoformat()


def wall_text(wall: datetime) -> str:
    return wall.strftime("%Y-%m-%dT%H:%M")


def overlaps(a_start: Any, a_end: Any, b_start: Any, b_end: Any) -> bool:
    """Half-open ranges [start, end): touching ranges do not overlap."""
    return a_start < b_end and b_start < a_end


def busy_until(end: datetime, buffer_minutes: int) -> datetime:
    return end + timedelta(minutes=buffer_minutes)


def within_hours(hours: dict[str, list[list[str]]], tz: ZoneInfo, start: datetime, end: datetime) -> bool:
    """True when [start, end) lies inside one opening window of the local day it starts on."""
    ls, le = start.astimezone(tz).replace(tzinfo=None), end.astimezone(tz).replace(tzinfo=None)
    base = datetime.combine(ls.date(), time.min)
    return any(base + timedelta(minutes=a) <= ls and le <= base + timedelta(minutes=b) for a, b in windows_on(hours, ls.date()))


def candidates(hours: dict[str, list[list[str]]], tz: ZoneInfo, slot_minutes: int, day: date, duration: int) -> Iterator[dict[str, Any]]:
    """Every grid start of one local day, in wall-time order. Each is a dict with `wall`, `utc` (None when the wall
    time does not exist), `occurrence` (None, 'first' or 'second') and `code` (None when it can be a slot)."""
    base = datetime.combine(day, time.min)
    for opens, closes in windows_on(hours, day):
        t = opens
        while t < closes:
            wall = base + timedelta(minutes=t)
            instants = resolve_local(wall, tz)
            if not instants:
                yield {"wall": wall, "utc": None, "occurrence": None, "code": "local_time_does_not_exist"}
            for i, instant in enumerate(instants):
                end = (instant + timedelta(minutes=duration)).astimezone(tz).replace(tzinfo=None)
                yield {"wall": wall, "utc": instant, "occurrence": None if len(instants) == 1 else ("first", "second")[i],
                       "code": None if end <= base + timedelta(minutes=closes) else "does_not_fit_before_closing"}
            t += slot_minutes


def days(first: date, last: date) -> list[date]:
    if last < first:
        raise SlotInputError("date_to is before date_from")
    if (last - first).days >= MAX_RANGE_DAYS:
        raise SlotInputError(f"ask for at most {MAX_RANGE_DAYS} days at a time")
    return [first + timedelta(days=i) for i in range((last - first).days + 1)]


def slot_key(resource_ids: Iterable[str], start_utc: str, end_utc: str) -> str:
    """One name for 'these resources over this time', whichever job asks."""
    return hashlib.sha256("|".join([*sorted(resource_ids), start_utc, end_utc]).encode("utf-8")).hexdigest()[:32]
