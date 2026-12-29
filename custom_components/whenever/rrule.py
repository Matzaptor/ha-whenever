"""The subset of RFC 5545 recurrence rules that requests may use.

A rule only answers whether one day is part of it, in a bounded time. Nothing here
searches for the next occurrence, so no rule can keep the event loop busy: callers
walk a fixed number of days themselves.
"""

from __future__ import annotations

from calendar import isleap, monthrange
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
import re

_WEEKDAYS = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")
_FREQUENCIES = ("DAILY", "WEEKLY", "MONTHLY", "YEARLY")
_TIME_PARTS = ("BYHOUR", "BYMINUTE", "BYSECOND", "COUNT", "UNTIL", "DTSTART")
_PARTS = frozenset(
    {
        "FREQ",
        "INTERVAL",
        "WKST",
        "BYMONTH",
        "BYMONTHDAY",
        "BYYEARDAY",
        "BYDAY",
        "BYSETPOS",
    }
)
_NUMBER = re.compile(r"[+-]?[0-9]{1,6}")
_WEEKDAY = re.compile(rf"([+-]?[0-9]{{1,2}})?({'|'.join(_WEEKDAYS)})")


def _numbers(
    parts: dict[str, str], name: str, limit: int, *, signed: bool = True
) -> frozenset[int]:
    """Read a list of numbers between 1 and limit, or -limit and -1 if signed."""
    if name not in parts:
        return frozenset()
    values = set()
    for text in parts[name].split(","):
        value = int(text) if _NUMBER.fullmatch(text) else 0
        if not (1 <= (abs(value) if signed else value) <= limit):
            raise ValueError(f"rrule: '{text}' is not a valid {name}")
        values.add(value)
    return frozenset(values)


def _weekdays(text: str, freq: str) -> frozenset[tuple[int, int]]:
    """Read BYDAY as (ordinal, weekday) pairs, where ordinal 0 means every."""
    values = set()
    for item in text.split(","):
        if not (match := _WEEKDAY.fullmatch(item)):
            raise ValueError(f"rrule: '{item}' is not a valid BYDAY")
        ordinal = int(match[1] or 0)
        if match[1] and not (freq in ("MONTHLY", "YEARLY") and 1 <= abs(ordinal) <= 53):
            raise ValueError(
                f"rrule: '{item}' needs FREQ=MONTHLY or YEARLY and a number from 1"
            )
        values.add((ordinal, _WEEKDAYS.index(match[2])))
    return frozenset(values)


@dataclass(frozen=True, slots=True)
class Rule:
    """A parsed rule and the day it starts from."""

    freq: str
    start: date
    interval: int
    week_start: int
    months: frozenset[int]
    month_days: frozenset[int]
    year_days: frozenset[int]
    weekdays: frozenset[tuple[int, int]]
    positions: frozenset[int]

    @classmethod
    def parse(cls, text: str, start: date) -> Rule:
        """Parse and validate the text of a rule."""
        parts: dict[str, str] = {}
        for part in filter(None, text.split(";")):
            name, separator, value = part.partition("=")
            if not separator or name in parts:
                raise ValueError(f"rrule: cannot read '{part}'")
            parts[name] = value
        if (freq := parts.get("FREQ", "")) not in _FREQUENCIES:
            raise ValueError(f"rrule needs FREQ among {', '.join(_FREQUENCIES)}")
        if bad := [name for name in _TIME_PARTS if name in parts]:
            raise ValueError(
                f"rrule cannot contain {bad}: use time, max_runs or expires"
            )
        if unknown := sorted(set(parts) - _PARTS):
            raise ValueError(f"rrule parts not supported: {unknown}")
        interval = parts.get("INTERVAL", "1")
        if not _NUMBER.fullmatch(interval) or int(interval) < 1:
            raise ValueError("rrule: INTERVAL must be a number, 1 or more")
        week_start = parts.get("WKST", "MO")
        if week_start not in _WEEKDAYS:
            raise ValueError(f"rrule: '{week_start}' is not a valid WKST")

        months = _numbers(parts, "BYMONTH", 12, signed=False)
        month_days = _numbers(parts, "BYMONTHDAY", 31)
        year_days = _numbers(parts, "BYYEARDAY", 366)
        weekdays = _weekdays(parts["BYDAY"], freq) if "BYDAY" in parts else frozenset()
        # Without a part that picks days, they come from the start date.
        if not (month_days or year_days or weekdays):
            if freq == "WEEKLY":
                weekdays = frozenset({(0, start.weekday())})
            elif freq != "DAILY":
                month_days = frozenset({start.day})
                if freq == "YEARLY" and not months:
                    months = frozenset({start.month})
        return cls(
            freq=freq,
            start=start,
            interval=int(interval),
            week_start=_WEEKDAYS.index(week_start),
            months=months,
            month_days=month_days,
            year_days=year_days,
            weekdays=weekdays,
            positions=_numbers(parts, "BYSETPOS", 366),
        )

    def matches(self, day: date) -> bool:
        """Return whether a day is an occurrence of the rule."""
        if day < self.start or not self._in_interval(day) or not self._selects(day):
            return False
        return not self.positions or day in _at_positions(self, *self._period(day))

    def _week(self, day: date) -> int:
        # Day number 1 is a Monday.
        return (day.toordinal() - 1 - self.week_start) // 7

    def _in_interval(self, day: date) -> bool:
        match self.freq:
            case "DAILY":
                elapsed = (day - self.start).days
            case "WEEKLY":
                elapsed = self._week(day) - self._week(self.start)
            case "MONTHLY":
                elapsed = (day.year - self.start.year) * 12
                elapsed += day.month - self.start.month
            case _:
                elapsed = day.year - self.start.year
        return elapsed % self.interval == 0

    def _period(self, day: date) -> tuple[int, int]:
        """Return the first and last day number of the period BYSETPOS counts in."""
        match self.freq:
            case "DAILY":
                first = last = day.toordinal()
            case "WEEKLY":
                first = self._week(day) * 7 + 1 + self.week_start
                last = first + 6
            case "MONTHLY":
                first = day.replace(day=1).toordinal()
                last = first + monthrange(day.year, day.month)[1] - 1
            case _:
                first = date(day.year, 1, 1).toordinal()
                last = date(day.year, 12, 31).toordinal()
        return max(first, 1), min(last, date.max.toordinal())

    def _selects(self, day: date) -> bool:
        """Apply the BY parts that look at one day alone."""
        month_length = monthrange(day.year, day.month)[1]
        year_day = day.timetuple().tm_yday
        year_length = 366 if isleap(day.year) else 365
        if self.months and day.month not in self.months:
            return False
        if self.month_days and self.month_days.isdisjoint(
            (day.day, day.day - month_length - 1)
        ):
            return False
        if self.year_days and self.year_days.isdisjoint(
            (year_day, year_day - year_length - 1)
        ):
            return False
        if not self.weekdays:
            return True
        # An ordinal counts within the month, or within the year of a yearly
        # rule that names no month.
        if self.freq == "MONTHLY" or self.months:
            position, length = day.day, month_length
        else:
            position, length = year_day, year_length
        ordinals = (0, (position - 1) // 7 + 1, -((length - position) // 7 + 1))
        return not self.weekdays.isdisjoint(
            (ordinal, day.weekday()) for ordinal in ordinals
        )


@lru_cache(maxsize=32)
def _at_positions(rule: Rule, first: int, last: int) -> frozenset[date]:
    """Return the days of a period that BYSETPOS keeps."""
    days = [
        day
        for day in map(date.fromordinal, range(first, last + 1))
        if rule._selects(day)
    ]
    return frozenset(
        days[position - 1 if position > 0 else position]
        for position in rule.positions
        if abs(position) <= len(days)
    )
