"""Calendar rules: on which days a request is valid and when it is due."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any, cast

from dateutil.rrule import rrule, rrulestr

from homeassistant.util import dt as dt_util

_FREQUENCIES = ("DAILY", "WEEKLY", "MONTHLY", "YEARLY")
_FORBIDDEN_PARTS = ("BYHOUR", "BYMINUTE", "BYSECOND", "COUNT", "UNTIL", "DTSTART")
# Bounds the search, so a rule that never matches cannot hang the event loop.
_HORIZON = timedelta(days=366 * 5)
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


@dataclass(frozen=True, slots=True)
class Recurrence:
    """A parsed recurrence."""

    rule: str | None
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
        rule = config.get("rrule")
        if rule is not None:
            rule = str(rule).strip().upper().removeprefix("RRULE:")
            parts = dict(part.split("=", 1) for part in rule.split(";") if "=" in part)
            if "\n" in rule or ":" in rule or parts.get("FREQ") not in _FREQUENCIES:
                raise ValueError(f"rrule needs FREQ among {', '.join(_FREQUENCIES)}")
            if bad := [part for part in _FORBIDDEN_PARTS if part in parts]:
                raise ValueError(
                    f"rrule cannot contain {bad}: use time, max_runs or expires"
                )
        recurrence = cls(
            rule=rule,
            start=_parse_date(config["start"]) if config.get("start") else today,
            times=tuple(sorted(_parse_time(value) for value in times)),
            after=_parse_time(config["after"]) if config.get("after") else None,
            before=_parse_time(config["before"]) if config.get("before") else None,
            except_dates=frozenset(_parse_date(value) for value in excluded),
        )
        recurrence._build(today)  # Fails on a malformed rule.
        return recurrence

    def _build(self, today: date) -> rrule | None:
        if self.rule is None:
            return None
        dtstart = datetime.combine(self.start, time())
        # A single line without DTSTART is always a plain rrule, never a set.
        rule = cast(rrule, rrulestr(self.rule, dtstart=dtstart))
        horizon = datetime.combine(max(today, self.start), time()) + _HORIZON
        return rule.replace(until=horizon)

    def valid_day(self, day: date) -> bool:
        """Return whether the request is valid on a day."""
        if day < self.start or day in self.except_dates:
            return False
        if (rule := self._build(day)) is None:
            return True
        midnight = datetime.combine(day, time())
        return bool(rule.between(midnight, midnight, inc=True))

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
        first = max(after.date(), self.start)
        rule = self._build(first)
        day = first
        for _ in range(_HORIZON.days):
            if rule is not None:
                match = rule.after(datetime.combine(day, time()), inc=True)
                if match is None:
                    return None
                day = match.date()
            if day not in self.except_dates:
                for moment in self.times:
                    candidate = local_datetime(
                        datetime.combine(day, moment).isoformat()
                    )
                    if candidate > after:
                        return candidate
            day += timedelta(days=1)
        return None
