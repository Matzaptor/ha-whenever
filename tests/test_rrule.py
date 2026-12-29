"""Recurrence rules, compared with a reference implementation."""

from datetime import date, datetime, timedelta

from dateutil.rrule import rrulestr
import pytest

from custom_components.whenever.rrule import Rule

# dateutil is only asked about rules that do occur: on the others it does not stop.
RULES = [
    "FREQ=DAILY",
    "FREQ=DAILY;INTERVAL=3",
    "FREQ=DAILY;BYDAY=MO,WE,FR",
    "FREQ=DAILY;BYMONTH=1,7;BYMONTHDAY=1,-1",
    "FREQ=DAILY;BYSETPOS=-1",
    "FREQ=WEEKLY",
    "FREQ=WEEKLY;INTERVAL=2;BYDAY=MO,SU",
    "FREQ=WEEKLY;INTERVAL=2;BYDAY=TU,SU;WKST=SU",
    "FREQ=WEEKLY;BYDAY=SA;BYMONTH=6,7,8",
    "FREQ=MONTHLY",
    "FREQ=MONTHLY;INTERVAL=5",
    "FREQ=MONTHLY;BYMONTHDAY=31",
    "FREQ=MONTHLY;BYMONTHDAY=-1,15",
    "FREQ=MONTHLY;BYDAY=1MO",
    "FREQ=MONTHLY;BYDAY=-1FR,2TU",
    "FREQ=MONTHLY;BYDAY=5SA",
    "FREQ=MONTHLY;BYDAY=FR;BYMONTHDAY=13",
    "FREQ=MONTHLY;BYDAY=MO,TU,WE,TH,FR;BYSETPOS=1,-1",
    "FREQ=YEARLY",
    "FREQ=YEARLY;BYMONTH=3",
    "FREQ=YEARLY;BYMONTHDAY=10",
    "FREQ=YEARLY;INTERVAL=2;BYMONTH=2;BYMONTHDAY=-1",
    "FREQ=YEARLY;BYDAY=20MO",
    "FREQ=YEARLY;BYDAY=-1SU;BYMONTH=3,10",
    "FREQ=YEARLY;BYYEARDAY=1,100,-1",
    "FREQ=YEARLY;BYDAY=SA,SU;BYSETPOS=3",
]


@pytest.mark.parametrize("text", RULES)
@pytest.mark.parametrize(
    "start", [date(2026, 12, 29), date(2028, 2, 29), date(2027, 1, 31)]
)
def test_same_days_as_the_reference(text: str, start: date) -> None:
    """Every day of five years is in the rule exactly when the reference says so."""
    midnight = datetime.combine(start, datetime.min.time())
    end = midnight + timedelta(days=366 * 5)
    expected = {
        moment.date()
        for moment in rrulestr(text, dtstart=midnight).between(midnight, end, inc=True)
    }
    rule = Rule.parse(text, start)
    days = (start + timedelta(days=offset) for offset in range(366 * 5 + 1))
    assert {day for day in days if rule.matches(day)} == expected
    assert not rule.matches(start - timedelta(days=1))


def test_weekly_position_counts_in_the_whole_week() -> None:
    """A position counts from the start of the week, not from the start date."""
    start = date(2026, 12, 30)  # A Wednesday: that week's first day is gone.
    rule = Rule.parse("FREQ=WEEKLY;BYDAY=MO,FR;BYSETPOS=1", start)
    assert not rule.matches(date(2027, 1, 1))
    assert rule.matches(date(2027, 1, 4))


def test_mixed_weekdays() -> None:
    """Every Monday and also the first Friday, as the standard says."""
    rule = Rule.parse("FREQ=MONTHLY;BYDAY=MO,1FR", date(2027, 1, 1))
    assert rule.matches(date(2027, 1, 1))
    assert rule.matches(date(2027, 1, 11))
    assert not rule.matches(date(2027, 1, 8))


@pytest.mark.parametrize("text", ["FREQ=DAILY;", ";FREQ=WEEKLY;;BYDAY=MO"])
def test_tolerated(text: str) -> None:
    """A trailing separator changes nothing."""
    assert Rule.parse(text, date(2026, 12, 28)).matches(date(2026, 12, 28))


@pytest.mark.parametrize("edge", [date.min, date.max - timedelta(days=1)])
def test_ends_of_the_calendar(edge: date) -> None:
    """A week that crosses the end of the calendar is cut, not an error."""
    rule = Rule.parse("FREQ=WEEKLY;BYDAY=MO,TH,FR;WKST=SU;BYSETPOS=1", edge)
    assert rule.matches(edge) == (edge == date.min)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "INTERVAL=1",
        "FREQ=HOURLY",
        "FREQ=DAILY;FREQ=DAILY",
        "FREQ=DAILY;INTERVAL",
        "FREQ=DAILY;INTERVAL=0",
        "FREQ=WEEKLY;INTERVAL=0",
        "FREQ=DAILY;INTERVAL=-1",
        "FREQ=DAILY;INTERVAL=two",
        "FREQ=DAILY;INTERVAL=9999999",
        "FREQ=DAILY;COUNT=3",
        "FREQ=DAILY;BYHOUR=1",
        "FREQ=YEARLY;BYEASTER=0",
        "FREQ=YEARLY;BYWEEKNO=20",
        "FREQ=DAILY;EVERY=2",
        "FREQ=DAILY;WKST=XX",
        "FREQ=DAILY;BYMONTH=13",
        "FREQ=DAILY;BYMONTH=-1",
        "FREQ=DAILY;BYMONTH=",
        "FREQ=MONTHLY;BYMONTHDAY=0",
        "FREQ=MONTHLY;BYMONTHDAY=99",
        "FREQ=YEARLY;BYYEARDAY=367",
        "FREQ=MONTHLY;BYSETPOS=0",
        "FREQ=DAILY;BYDAY=XX",
        "FREQ=WEEKLY;BYDAY=1MO",
        "FREQ=MONTHLY;BYDAY=0MO",
        "FREQ=YEARLY;BYDAY=54MO",
    ],
)
def test_refused(text: str) -> None:
    """Anything not understood is refused."""
    with pytest.raises(ValueError, match=r"rrule"):
        Rule.parse(text, date(2026, 12, 28))
