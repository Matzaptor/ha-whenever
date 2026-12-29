"""Calendar rules: on which days a request is valid and when it is due."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any

from homeassistant.util import dt as dt_util

from .rrule import Rule

# How far ahead an occurrence is searched, which bounds the work of every search.
_HORIZON_DAYS = 366 * 5
_KEYS = frozenset({"rrule", "time", "start", "after", "before", "except_dates"})


def _parse_time(value: Any) -> time:
    try:
        parsed = time.fromisoformat(str(value))
    except ValueError as err:
        raise ValueError(f"'{value}' is not a time, use HH:MM") from err
    return parsed.replace(tzinfo=None)


def _parse_date(value: Any) -> date:
    try:
        return date.fromisoformat(str(value))
    except ValueError as err:
        raise ValueError(f"'{value}' is not a date, use YYYY-MM-DD") from err


def local_datetime(value: str) -> datetime:
    """Parse a date and time; without an offset it is in the home time zone."""
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as err:
        raise ValueError(
            f"'{value}' is not a date and time, use YYYY-MM-DDTHH:MM"
        ) from err
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt_util.get_default_time_zone())
    # Normalizes a wall clock time skipped by daylight saving time.
    return dt_util.as_local(dt_util.as_utc(parsed))


def _days_from(first: date) -> Iterator[date]:
    """Yield the days to search, stopping before the end of the calendar."""
    end = min(first.toordinal() + _HORIZON_DAYS, date.max.toordinal())
    return map(date.fromordinal, range(first.toordinal(), end))


@dataclass(frozen=True, slots=True)
class Recurrence:
    """A parsed recurrence."""

    rule: Rule | None
    start: date
    times: tuple[time, ...]
    after: time | None
    before: time | None
    except_dates: frozenset[date]

    @classmethod
    def parse(cls, config: Mapping[str, Any], today: date) -> Recurrence:
        """Parse and validate the recurrence of a request."""
        if extra := set(config) - _KEYS:
            raise ValueError(f"Unknown recurrence keys: {sorted(extra)}")
        times = config.get("time") or []
        if not isinstance(times, list):
            times = [times]
        excluded = config.get("except_dates") or []
        if not isinstance(excluded, list):
            raise ValueError("except_dates must be a list")
        start = _parse_date(config["start"]) if config.get("start") else today
        rule = None
        if (text := config.get("rrule")) is not None:
            text = str(text).strip().upper().removeprefix("RRULE:")
            rule = Rule.parse(text, start)
        recurrence = cls(
            rule=rule,
            start=start,
            times=tuple(sorted(_parse_time(value) for value in times)),
            after=_parse_time(config["after"]) if config.get("after") else None,
            before=_parse_time(config["before"]) if config.get("before") else None,
            except_dates=frozenset(_parse_date(value) for value in excluded),
        )
        if rule and not any(map(rule.matches, _days_from(max(today, start)))):
            raise ValueError("This rrule has no date in the next 5 years")
        return recurrence

    def valid_day(self, day: date) -> bool:
        """Return whether the request is valid on a day."""
        if day < self.start or day in self.except_dates:
            return False
        return self.rule is None or self.rule.matches(day)

    def in_window(self, moment: datetime) -> bool:
        """Return whether a local moment is in a valid day and time window."""
        now = moment.time()
        after, before = self.after, self.before
        if after and before and after > before:  # Across midnight.
            if before <= now < after:
                return False
            # The early hours belong to the day the window opened.
            day = moment.date() - timedelta(days=1 if now < before else 0)
            return self.valid_day(day)
        if (after and now < after) or (before and now >= before):
            return False
        return self.valid_day(moment.date())

    def next_time(self, after: datetime) -> datetime | None:
        """Return the first scheduled moment later than a local moment."""
        if not self.times:
            return None
        for day in _days_from(max(after.date(), self.start)):
            if not self.valid_day(day):
                continue
            for moment in self.times:
                candidate = local_datetime(datetime.combine(day, moment).isoformat())
                if candidate > after:
                    return candidate
        return None
