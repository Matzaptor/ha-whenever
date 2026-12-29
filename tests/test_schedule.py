"""Calendar rules."""

from datetime import date, datetime
from typing import Any

import pytest

from custom_components.whenever.schedule import Recurrence, local_datetime
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

TODAY = date(2026, 12, 28)  # A Monday.


@pytest.fixture(autouse=True)
async def rome(hass: HomeAssistant) -> None:
    """Use a time zone with daylight saving time."""
    await hass.config.async_set_time_zone("Europe/Rome")


def at(text: str) -> datetime:
    """A local moment."""
    return local_datetime(text)


def parse(**config: Any) -> Recurrence:
    """Parse a recurrence starting today."""
    return Recurrence.parse(config, TODAY)


def test_every_other_week() -> None:
    """Intervals count from the start date."""
    rule = parse(rrule="rrule:freq=weekly;interval=2;byday=mo", time=["20:00", "08:00"])
    assert rule.next_time(at("2026-12-28T09:00")) == at("2026-12-28T20:00")
    assert rule.next_time(at("2026-12-28T21:00")) == at("2027-01-11T08:00")


def test_time_without_rule() -> None:
    """A time alone means every day, from the start date."""
    rule = parse(time="08:00", start="2027-01-02", except_dates=["2027-01-02"])
    assert rule.next_time(at("2026-12-28T09:00")) == at("2027-01-03T08:00")
    assert not rule.valid_day(date(2027, 1, 1))


def test_daylight_saving() -> None:
    """A wall clock time skipped in spring still happens, one hour later."""
    rule = parse(time="02:30")
    moment = rule.next_time(at("2027-03-28T00:00"))
    assert moment is not None
    assert (moment.hour, moment.minute) == (3, 30)
    assert dt_util.as_utc(moment).hour == 1


def test_window_across_midnight() -> None:
    """The early hours belong to the day the window opened."""
    rule = parse(rrule="FREQ=WEEKLY;BYDAY=MO", after="22:00", before="06:00")
    assert rule.in_window(at("2026-12-28T23:00"))
    assert rule.in_window(at("2026-12-29T05:00"))
    assert not rule.in_window(at("2026-12-28T05:00"))
    assert not rule.in_window(at("2026-12-28T12:00"))
    day = parse(after="08:00", before="09:00")
    assert not day.in_window(at("2026-12-28T07:00"))
    assert not day.in_window(at("2026-12-28T09:00"))
    assert day.next_time(at("2026-12-28T07:00")) is None


def test_offset_is_kept() -> None:
    """A date with an offset keeps the instant."""
    assert at("2026-12-28T10:00:00+00:00") == at("2026-12-28T11:00")


@pytest.mark.parametrize(
    "config",
    [
        {"every": "day"},
        {"rrule": "FREQ=HOURLY"},
        {"rrule": "FREQ=DAILY;BYHOUR=1"},
        {"rrule": "FREQ=DAILY;BYDAY=XX"},
        {"rrule": "DTSTART:20261228\nRRULE:FREQ=DAILY"},
        {"time": "8 pm"},
        {"start": "monday"},
        {"except_dates": "2026-12-28"},
    ],
)
def test_invalid(config: dict[str, Any]) -> None:
    """Anything not understood is refused."""
    with pytest.raises(ValueError, match=r"."):
        parse(**config)


@pytest.mark.parametrize(
    "config",
    [
        {"rrule": "FREQ=DAILY;BYMONTH=2;BYMONTHDAY=30"},
        {"rrule": "FREQ=YEARLY;BYMONTH=4;BYMONTHDAY=31"},
        {"rrule": "FREQ=MONTHLY;BYDAY=6MO"},
        {"rrule": "FREQ=MONTHLY;BYDAY=MO;BYSETPOS=6"},
        # Every seven days from a Monday is never a Tuesday.
        {"rrule": "FREQ=DAILY;INTERVAL=7;BYDAY=TU"},
        {"rrule": "FREQ=DAILY", "start": "9999-12-31"},
    ],
)
def test_never_occurs(config: dict[str, Any]) -> None:
    """A rule without any date is refused, whatever the reason."""
    with pytest.raises(ValueError, match="no date"):
        parse(**config)


def test_search_is_bounded() -> None:
    """A search looks at a fixed number of days, however far the start is."""
    rule = parse(rrule="FREQ=DAILY", time="08:00", start="0001-01-01")
    assert rule.next_time(at("2026-12-28T09:00")) == at("2026-12-29T08:00")
    gone = parse(time="08:00", start="9999-12-30")
    assert gone.next_time(at("9999-12-30T09:00")) is None
