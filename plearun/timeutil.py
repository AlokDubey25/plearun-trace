"""Turn any timestamp we meet into a Time...so...
Timestamps in raw records show up in all kinds of shapes...
epoch numbers in seconds, milliseconds, microseconds, or nanoseconds...
ISO strings with or without offsets; standalone clock times like 9:15 PM or 14:30...
or plain garbage....
"""
from __future__ import annotations

import calendar
import math
import re
from datetime import date

from .models import UNKNOWN_TIME, Time

_ISO = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})[T ](\d{1,2}):(\d{2})"
    r"(?::(\d{2})(?:[.,](\d{1,9}))?)?\s*(Z|[+-]\d{2}(?::?\d{2})?)?$",
    re.I,
)
_CLOCK = re.compile(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?\s*([ap])\.?m\.?$|^(\d{1,2}):(\d{2})(?::(\d{2}))?$", re.I)
_NUMBER = re.compile(r"^\d+(?:\.\d+)?$")

_MONTHS = {m.lower(): i for i, m in enumerate(calendar.month_name) if m}
_MONTHS.update({m.lower(): i for i, m in enumerate(calendar.month_abbr) if m})
_LONG_DATE = re.compile(r"\b([A-Za-z]{3,9})\.? (\d{1,2}),? (\d{4})\b")
_ISO_DATE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_TZ_IN_TEXT = re.compile(r"\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?\s*(Z|[+-]\d{2}:?\d{2})\b")

MAX_EPOCH_S = 4102444800  # year 2100: anything later is not a timestamp

"""Convert a timezone token into a signed offset in seconds...
rejecting out-of-range hrs or mins"""
def tz_seconds(token: str) -> int:
    """'Z' -> 0, '-05:00' -> -18000, '+0530' -> 19800, '+05' -> 18000."""
    if token.upper() == "Z":
        return 0
    sign = -1 if token[0] == "-" else 1
    digits = token[1:].replace(":", "")
    hours = int(digits[:2])
    minutes = int(digits[2:4]) if len(digits) >= 4 else 0
    if hours > 14 or minutes > 59:
        raise ValueError("bad timezone")
    return sign * (hours * 3600 + minutes * 60)


def _epoch(x: float) -> Time:
    """Epoch number of unknown unit: ns, us, ms or s, told apart by size."""
    if not math.isfinite(x) or x <= 0:
        return UNKNOWN_TIME
    if x >= 1e17:
        secs, flag = x / 1e9, "epoch_ns"
    elif x >= 1e14:
        secs, flag = x / 1e6, "epoch_us"
    elif x >= 1e11:
        secs, flag = x / 1e3, "epoch_ms"
    elif x >= 1e8:
        secs, flag = x, "epoch_s"
    else:
        return UNKNOWN_TIME  # too small to be a plausible epoch value
    if secs > MAX_EPOCH_S:
        return UNKNOWN_TIME
    precision = 1.0 if (flag == "epoch_s" and secs == int(secs)) else 0.001
    return Time(secs, "absolute", precision, (flag,))

"""Parse one timestamp, using a hint date and timezone for HH:MM times..."""
def _parse(value, hint_date, hint_tz_s) -> Time:
    if value is None or isinstance(value, bool):
        return UNKNOWN_TIME
    if isinstance(value, (int, float)):
        return _epoch(float(value))
    s = str(value).strip()
    if not s:
        return UNKNOWN_TIME
    if _NUMBER.match(s):
        return _epoch(float(s))

    m = _ISO.match(s)
    if m:
        year, mon, day, hh, mm = (int(m.group(i)) for i in range(1, 6))
        ss = int(m.group(6)) if m.group(6) else 0
        frac = int(m.group(7)) / 10 ** len(m.group(7)) if m.group(7) else 0.0
        if not (0 <= hh <= 23 and 0 <= mm <= 59 and 0 <= ss <= 59):
            return UNKNOWN_TIME
        date(year, mon, day)  # raises ValueError on e.g. month 13
        as_utc = calendar.timegm((year, mon, day, hh, mm, ss, 0, 0, 0)) + frac
        precision = 0.001 if m.group(7) else (1.0 if m.group(6) else 60.0)
        if m.group(8):
            return Time(as_utc - tz_seconds(m.group(8)), "absolute", precision, ())
        tz = hint_tz_s if hint_tz_s is not None else 0
        flags = ("assumed_tz",) if hint_tz_s is not None else ("assumed_tz", "assumed_utc")
        return Time(as_utc - tz, "naive", precision, flags)

    m = _CLOCK.match(s)
    if m:
        if m.group(4):  # 12-hour form with am/pm
            hh, mm, ss, ampm = int(m.group(1)), int(m.group(2)), m.group(3), m.group(4).lower()
            if not 1 <= hh <= 12:
                return UNKNOWN_TIME
            hh = hh % 12 + (12 if ampm == "p" else 0)
        else:
            hh, mm, ss = int(m.group(5)), int(m.group(6)), m.group(7)
        ss = int(ss) if ss else 0
        if not (0 <= hh <= 23 and 0 <= mm <= 59 and 0 <= ss <= 59):
            return UNKNOWN_TIME
        precision = 1.0 if (m.group(3) or m.group(7)) else 60.0
        if hint_date is None:
            return Time(None, "naive", precision, ("no_date",))
        base = calendar.timegm((hint_date.year, hint_date.month, hint_date.day, hh, mm, ss, 0, 0, 0))
        tz = hint_tz_s if hint_tz_s is not None else 0
        flags = ["assumed_date", "assumed_tz"]
        if hint_tz_s is None:
            flags.append("assumed_utc")
        return Time(base - tz, "naive", precision, tuple(flags))
    return UNKNOWN_TIME

"""Parse one timestamp... it guard so invalid inputs safely fall back to UNKNOWN_TIME."""
def parse_time(value, hint_date: date | None = None, hint_tz_s: int | None = None) -> Time:
    """Parse one timestamp.

    hint_date   incident date from the report, used only for HH:MM times.
    hint_tz_s   timezone offset in seconds (e.g. -18000) assumed for times
                that carry no timezone of their own.
    """
    try:
        return _parse(value, hint_date, hint_tz_s)
    except (ValueError, OverflowError):
        return UNKNOWN_TIME

"""Scan report text for the first valid calendar date"""
def find_incident_date(text: str) -> date | None:
    """First plausible calendar date in the report text (ISO or 'March 2, 2026')."""
    for m in _ISO_DATE.finditer(text):
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            continue
    for m in _LONG_DATE.finditer(text):
        month = _MONTHS.get(m.group(1).lower())
        if month:
            try:
                return date(int(m.group(3)), month, int(m.group(2)))
            except ValueError:
                continue
    return None

"""Scan record texts for explicit UTC offsets and return the most frequent one"""
def detect_tz_seconds(texts) -> int | None:
    """Most common explicit UTC offset among timestamps in the record texts.

    Used only as the zone to assume for timestamps that have none.
    """
    counts: dict[int, int] = {}
    for text in texts:
        for m in _TZ_IN_TEXT.finditer(text):
            try:
                tz = tz_seconds(m.group(1))
            except ValueError:
                continue
            counts[tz] = counts.get(tz, 0) + 1
    if not counts:
        return None
    return max(sorted(counts), key=lambda k: counts[k])
