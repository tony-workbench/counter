"""Date arithmetic for return windows.

Pure functions, standard library only. Calendar days and US business days (weekends and US federal
holidays, observed dates), local dates in a named time zone, and the year of a date written without one.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone

from ..core.kit import InputError

try:  # zoneinfo needs the system time zone database; fall back to fixed US rules without it
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover - Python 3.8
    ZoneInfo = None

US_ZONES = {
    "America/New_York": -5, "America/Chicago": -6, "America/Denver": -7, "America/Phoenix": -7,
    "America/Los_Angeles": -8, "America/Anchorage": -9, "Pacific/Honolulu": -10,
}
NO_DST = ("America/Phoenix", "Pacific/Honolulu")
STATE_ZONES = {
    "CA": "America/Los_Angeles", "WA": "America/Los_Angeles", "OR": "America/Los_Angeles", "NV": "America/Los_Angeles",
    "AZ": "America/Phoenix", "CO": "America/Denver", "UT": "America/Denver", "NM": "America/Denver", "MT": "America/Denver",
    "ID": "America/Denver", "WY": "America/Denver", "TX": "America/Chicago", "IL": "America/Chicago", "MN": "America/Chicago",
    "MO": "America/Chicago", "WI": "America/Chicago", "LA": "America/Chicago", "OK": "America/Chicago", "KS": "America/Chicago",
    "IA": "America/Chicago", "TN": "America/Chicago", "AL": "America/Chicago", "MS": "America/Chicago", "AR": "America/Chicago",
    "NE": "America/Chicago", "NY": "America/New_York", "NJ": "America/New_York", "MA": "America/New_York",
    "PA": "America/New_York", "FL": "America/New_York", "GA": "America/New_York", "NC": "America/New_York",
    "VA": "America/New_York", "OH": "America/New_York", "MI": "America/New_York", "MD": "America/New_York",
    "CT": "America/New_York", "SC": "America/New_York", "DC": "America/New_York", "ME": "America/New_York",
    "NH": "America/New_York", "VT": "America/New_York", "RI": "America/New_York", "DE": "America/New_York",
    "KY": "America/New_York", "IN": "America/New_York", "WV": "America/New_York", "AK": "America/Anchorage",
    "HI": "Pacific/Honolulu",
}
ABBREV = {"PST": -8, "PDT": -7, "MST": -7, "MDT": -6, "CST": -6, "CDT": -5, "EST": -5, "EDT": -4, "UTC": 0, "GMT": 0, "Z": 0}

MONTHS = {m: i + 1 for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"])}
MONTHS.update({k[:3]: v for k, v in list(MONTHS.items())})
MONTHS["sept"] = 9


def iso(d: date | None) -> str | None:
    return d.isoformat() if d else None


def parse_iso(s: str | date | None) -> date | None:
    if not s:
        return None
    if isinstance(s, date):
        return s
    return date.fromisoformat(str(s)[:10])


# ---------------------------------------------------------------- holidays and business days
def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    d = date(year, month, 1)
    d += timedelta(days=(weekday - d.weekday()) % 7)
    return d + timedelta(weeks=n - 1)


def _last_weekday(year: int, month: int, weekday: int) -> date:
    d = date(year + (month == 12), month % 12 + 1, 1) - timedelta(days=1)
    return d - timedelta(days=(d.weekday() - weekday) % 7)


def _observed(d: date) -> date:
    if d.weekday() == 5:
        return d - timedelta(days=1)
    if d.weekday() == 6:
        return d + timedelta(days=1)
    return d


def us_federal_holidays(year: int) -> set:
    """US federal holidays (observed dates) for one year."""
    days = {
        _observed(date(year, 1, 1)), _nth_weekday(year, 1, 0, 3), _nth_weekday(year, 2, 0, 3), _last_weekday(year, 5, 0),
        _observed(date(year, 6, 19)), _observed(date(year, 7, 4)), _nth_weekday(year, 9, 0, 1), _nth_weekday(year, 10, 0, 2),
        _observed(date(year, 11, 11)), _nth_weekday(year, 11, 3, 4), _observed(date(year, 12, 25)),
    }
    nxt = _observed(date(year + 1, 1, 1))   # Jan 1 on a Saturday is observed on Dec 31 of the year before
    if nxt.year == year:
        days.add(nxt)
    return days


def is_business_day(d: date) -> bool:
    return d.weekday() < 5 and d not in us_federal_holidays(d.year)


def add_days(start: date, n: int, day_type: str = "calendar", first_day_counts: bool = False) -> date:
    """Last day of an n-day window that starts at `start`.

    first_day_counts False: the day after `start` is day 1. True: `start` itself is day 1 (for business days,
    only when `start` is a business day)."""
    if n < 1:
        raise ValueError("a window has at least one day")
    if day_type == "calendar":
        return start + timedelta(days=n - 1 if first_day_counts else n)
    if day_type != "business":
        raise ValueError(f"unknown day type {day_type}")
    count, d = 0, start
    if first_day_counts and is_business_day(start):
        count = 1
    while count < n:
        d += timedelta(days=1)
        if is_business_day(d):
            count += 1
    return d


# ---------------------------------------------------------------- time zones
def _us_dst(d_utc: datetime) -> bool:
    """US daylight saving: second Sunday of March 2:00 local to first Sunday of November 2:00 local (approximated in UTC)."""
    y = d_utc.year
    start = datetime.combine(_nth_weekday(y, 3, 6, 2), datetime.min.time(), timezone.utc) + timedelta(hours=10)
    end = datetime.combine(_nth_weekday(y, 11, 6, 1), datetime.min.time(), timezone.utc) + timedelta(hours=9)
    return start <= d_utc < end


def to_local(dt: datetime, zone: str) -> datetime:
    if dt.tzinfo is None:
        raise ValueError("timestamp needs a zone")
    if ZoneInfo is not None:
        try:
            return dt.astimezone(ZoneInfo(zone))
        except (KeyError, ValueError, TypeError, OSError):      # no such zone (ZoneInfoNotFoundError is a KeyError), a malformed name, or no time zone data
            pass
    if zone not in US_ZONES:
        raise InputError(f"unknown time zone {zone}")
    utc = dt.astimezone(timezone.utc)
    off = US_ZONES[zone] + (1 if zone not in NO_DST and _us_dst(utc) else 0)
    return utc.astimezone(timezone(timedelta(hours=off)))


def local_date(value: str, zone: str) -> tuple[date, str]:
    """Local calendar date of a delivery event. Returns (date, how) where how explains any conversion.

    Accepts YYYY-MM-DD (already local) or an ISO timestamp with an offset or Z."""
    s = str(value).strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return date.fromisoformat(s), "local date as written"
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        return dt.date(), "local time as written"
    loc = to_local(dt, zone)
    how = "local date as written" if loc.date() == dt.date() else f"converted from {s} to {zone}"
    return loc.date(), how


# ---------------------------------------------------------------- reading dates in text
_DATE_PATTERNS = [
    # Monday, December 1, 2026 / Dec 1 2026 / December 1
    re.compile(r"(?:(?:mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun)[a-z]*,?\s+)?"
               r"(?P<mon>jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s+(?P<day>\d{1,2})(?:st|nd|rd|th)?"
               r"(?:,?\s+(?P<year>\d{4}))?", re.I),
    re.compile(r"(?P<year>\d{4})-(?P<mnum>\d{2})-(?P<day>\d{2})"),
    re.compile(r"\b(?P<mnum>\d{1,2})/(?P<day>\d{1,2})/(?P<year>\d{4})\b"),
]
_TIME = re.compile(r"(?:at\s+)?(?P<h>\d{1,2}):(?P<m>\d{2})\s*(?P<ap>am|pm|a\.m\.|p\.m\.)?\s*(?P<tz>[A-Z]{2,4})?", re.I)


def find_date(text: str, start: int = 0) -> dict | None:
    """First date in text[start:]. Returns {month, day, year|None, span: [a, b), time: {...}|None}."""
    best = None
    for pat in _DATE_PATTERNS:
        m = pat.search(text, start)
        if m and (best is None or m.start() < best.start()):
            best = m
    if best is None:
        return None
    g = best.groupdict()
    month = MONTHS[g["mon"].lower()] if g.get("mon") else int(g["mnum"])
    day = int(g["day"])
    year = int(g["year"]) if g.get("year") else None
    if not (1 <= month <= 12 and 1 <= day <= 31):
        return None
    span = [best.start(), best.end()]
    out = {"month": month, "day": day, "year": year, "span": span, "time": None}
    tm = _TIME.match(text, best.end()) or _TIME.match(text, best.end() + 1)
    if tm and tm.start() - best.end() <= 1:
        h, mi = int(tm.group("h")), int(tm.group("m"))
        ap = (tm.group("ap") or "").lower().replace(".", "")
        if ap == "pm" and h < 12:
            h += 12
        if ap == "am" and h == 12:
            h = 0
        tz = (tm.group("tz") or "").upper()
        out["time"] = {"hour": h, "minute": mi, "tz": tz if tz in ABBREV else None}
        out["span"] = [best.start(), tm.end()]
    return out


def resolve_year(month: int, day: int, year: int | None, anchor: date | None, not_after: date | None = None) -> tuple[date | None, str]:
    """Give a date written without a year the year that puts it closest before `not_after` (or near `anchor`).

    Cross-year example: "Dec 20" in an email sent Jan 2, 2027 is Dec 20, 2026."""
    if year:
        try:
            return date(year, month, day), "year written"
        except ValueError:
            return None, "not a real date"
    ref = not_after or anchor
    if ref is None:
        return None, "year missing and no email date to infer it"
    for y in (ref.year, ref.year - 1, ref.year + 1):
        try:
            d = date(y, month, day)
        except ValueError:
            continue
        if not_after is not None and d > not_after:
            continue
        if not_after is not None and (not_after - d).days > 300:
            continue
        return d, f"year inferred as {y} from the email date"
    return None, "year could not be inferred"


def stamp_to_local(d: date, t: dict | None, zone: str) -> tuple[date, str]:
    """Local date for a written date plus an optional time with a zone abbreviation."""
    if not t or t.get("tz") is None:
        return d, "local date as written"
    off = ABBREV[t["tz"]]
    dt = datetime(d.year, d.month, d.day, t["hour"], t["minute"], tzinfo=timezone(timedelta(hours=off)))
    loc = to_local(dt, zone)
    if loc.date() == d:
        return d, "local date as written"
    return loc.date(), f"converted {d.isoformat()} {t['hour']:02d}:{t['minute']:02d} {t['tz']} to {zone}"
