"""Requests from creation to their end."""

from datetime import timedelta
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest

from custom_components.whenever.engine import Manager, RequestError
from custom_components.whenever.policy import PolicyError
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_mock_service,
)

from .conftest import ON_DOOR, TURN_ON, async_open_door, definition, expose


async def advance(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, **delta: float
) -> None:
    """Move the clock and let the timers run."""
    freezer.tick(timedelta(**delta))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


def notifications(hass: HomeAssistant) -> dict[str, Any]:
    """The persistent notifications shown."""
    return dict(hass.data.get("persistent_notification", {}))


def soon(**delta: float) -> str:
    """A local date and time in the future, as a model writes it."""
    return (dt_util.now() + timedelta(**delta)).strftime("%Y-%m-%dT%H:%M:%S")


async def test_once(
    hass: HomeAssistant, manager: Manager, light_calls: list[ServiceCall]
) -> None:
    """By default a request runs once and ends."""
    request = await manager.async_create(definition(), None)
    await async_open_door(hass)
    await async_open_door(hass)
    assert len(light_calls) == 1
    assert light_calls[0].data["entity_id"] == ["light.hall"]
    assert (request.status, request.run_count) == ("done", 1)


async def test_repeats_with_cooldown(
    hass: HomeAssistant,
    manager: Manager,
    light_calls: list[ServiceCall],
    freezer: FrozenDateTimeFactory,
) -> None:
    """A request with a cooldown ignores what happens too soon."""
    request = await manager.async_create(definition(max_runs=0, cooldown=60), None)
    await async_open_door(hass)
    await async_open_door(hass)
    assert len(light_calls) == 1
    await advance(hass, freezer, seconds=61)
    await async_open_door(hass)
    assert len(light_calls) == 2
    assert request.status == "active"


async def test_conditions_and_skip(
    hass: HomeAssistant, manager: Manager, light_calls: list[ServiceCall]
) -> None:
    """Conditions gate the run, and the next run can be skipped."""
    request = await manager.async_create(
        definition(
            conditions=[
                {"condition": "state", "entity_id": "input_boolean.fed", "state": "off"}
            ]
        ),
        None,
    )
    hass.states.async_set("input_boolean.fed", "on")
    await async_open_door(hass)
    assert not light_calls
    hass.states.async_set("input_boolean.fed", "off")
    await manager.async_skip_next(request.id, None, False)
    await async_open_door(hass)
    assert not light_calls
    await async_open_door(hass)
    assert len(light_calls) == 1


async def test_pause_resume_cancel(
    hass: HomeAssistant,
    manager: Manager,
    light_calls: list[ServiceCall],
    freezer: FrozenDateTimeFactory,
) -> None:
    """A paused request does nothing until resumed, on time or by hand."""
    request = await manager.async_create(definition(max_runs=0), None)
    await manager.async_pause(request.id, None, False, soon(hours=1))
    await async_open_door(hass)
    assert not light_calls
    await advance(hass, freezer, hours=1, seconds=1)
    assert request.status == "active"
    await async_open_door(hass)
    assert len(light_calls) == 1
    await manager.async_cancel(request.id, None, False)
    await advance(hass, freezer, seconds=5)
    await async_open_door(hass)
    assert len(light_calls) == 1
    with pytest.raises(RequestError, match="already cancelled"):
        await manager.async_resume(request.id, None, False)


async def test_at_and_expiry(
    hass: HomeAssistant,
    manager: Manager,
    light_calls: list[ServiceCall],
    freezer: FrozenDateTimeFactory,
) -> None:
    """A date fires once; an expired request that never ran says so."""
    once = await manager.async_create(
        definition(triggers=[], at=soon(minutes=10)), None
    )
    waiting = await manager.async_create(definition(expires=soon(minutes=20)), None)
    await advance(hass, freezer, minutes=11)
    assert len(light_calls) == 1
    assert once.status == "done"
    assert f"whenever_{waiting.id}" not in notifications(hass)
    await advance(hass, freezer, minutes=10)
    assert waiting.status == "expired"
    assert f"whenever_{waiting.id}" in notifications(hass)


async def test_recurrence(
    hass: HomeAssistant,
    manager: Manager,
    light_calls: list[ServiceCall],
    freezer: FrozenDateTimeFactory,
) -> None:
    """A recurrence with a time fires every day it names, except those excluded."""
    await hass.config.async_set_time_zone("Europe/Rome")
    freezer.move_to("2026-12-28 07:00:00+01:00")  # A Monday.
    request = await manager.async_create(
        definition(
            triggers=[],
            recurrence={
                "rrule": "FREQ=WEEKLY;BYDAY=MO,TU,WE",
                "time": "08:00",
                "except_dates": ["2026-12-29"],
            },
        ),
        None,
    )
    assert request.next_fire == "2026-12-28T08:00:00+01:00"
    await advance(hass, freezer, hours=1, seconds=1)
    assert len(light_calls) == 1
    assert request.next_fire == "2026-12-30T08:00:00+01:00"
    assert request.status == "active"


async def test_recurrence_limits_triggers(
    hass: HomeAssistant,
    manager: Manager,
    light_calls: list[ServiceCall],
    freezer: FrozenDateTimeFactory,
) -> None:
    """With triggers the recurrence says when they count."""
    await hass.config.async_set_time_zone("Europe/Rome")
    freezer.move_to("2026-12-26 12:00:00+01:00")  # A Saturday.
    await manager.async_create(
        definition(recurrence={"rrule": "FREQ=WEEKLY;BYDAY=MO", "after": "18:00"}),
        None,
    )
    await async_open_door(hass)
    freezer.move_to("2026-12-28 12:00:00+01:00")
    await async_open_door(hass)
    assert not light_calls
    freezer.move_to("2026-12-28 19:00:00+01:00")
    await async_open_door(hass)
    assert len(light_calls) == 1


@pytest.mark.parametrize(
    "changes",
    [
        {"summary": " "},
        {"actions": []},
        {"triggers": []},
        {"at": "2001-01-01T00:00", "triggers": []},
        {"at": "2999-01-01T00:00"},
        {"at": "tomorrow", "triggers": []},
        {"expires": "2001-01-01T00:00"},
        {"recurrence": {"rrule": "FREQ=MINUTELY"}},
        {"recurrence": {"rrule": "FREQ=DAILY", "time": "08:00"}},
        {"recurrence": {"rrule": "FREQ=DAILY;COUNT=3"}},
        {
            "triggers": [],
            "recurrence": {
                "rrule": "FREQ=YEARLY;BYMONTH=2;BYMONTHDAY=31",
                "time": "08:00",
            },
        },
        # Accepted as a recurrence, but the calendar ends before its first run.
        {"triggers": [], "recurrence": {"time": "08:00", "start": "9999-12-31"}},
        {"max_runs": -1},
        # It would end at 'at' without ever running.
        {"triggers": [], "at": "2099-01-01T09:00", "not_before": "2099-01-02T00:00"},
        # Home Assistant swallows this error: the run would count as a success.
        {"actions": [{"stop": "Busy", "error": True}]},
        {
            "actions": [
                {
                    "if": [
                        {"condition": "state", "entity_id": "light.hall", "state": "on"}
                    ],
                    "then": [{"stop": "Busy", "error": True}],
                }
            ]
        },
    ],
)
async def test_invalid_definitions(manager: Manager, changes: dict[str, Any]) -> None:
    """A request that cannot work is not saved."""
    with pytest.raises((HomeAssistantError, ValueError)):
        await manager.async_create(definition(**changes), None)
    assert not manager.requests


async def test_limit(hass: HomeAssistant, manager: Manager) -> None:
    """The number of open requests is bounded."""
    manager._max_requests = 1
    await manager.async_create(definition(), None)
    with pytest.raises(RequestError, match="cancel one"):
        await manager.async_create(definition(), None)


async def test_loop_is_paused(
    hass: HomeAssistant,
    manager: Manager,
    light_calls: list[ServiceCall],
    freezer: FrozenDateTimeFactory,
) -> None:
    """A request that keeps firing is paused and reported."""
    request = await manager.async_create(definition(max_runs=0), None)
    for _ in range(25):
        await async_open_door(hass)
        await advance(hass, freezer, seconds=2)
    assert len(light_calls) == 20
    assert request.status == "paused"
    assert f"whenever_{request.id}" in notifications(hass)


async def test_exposure_is_checked_again(
    hass: HomeAssistant, manager: Manager, light_calls: list[ServiceCall]
) -> None:
    """Revoking the exposure of an entity stops the requests that use it."""
    request = await manager.async_create(definition(), None)
    expose(hass, "light.hall", False)
    await async_open_door(hass)
    assert not light_calls
    assert request.status == "paused"
    assert "not exposed" in (request.last_error or "")
    with pytest.raises(PolicyError):
        await manager.async_create(definition(), None)


async def test_runs_as_the_requester(
    hass: HomeAssistant, manager: Manager, light_calls: list[ServiceCall]
) -> None:
    """Actions carry the user, so that Home Assistant applies permissions."""
    await manager.async_create(definition(), "user-1")
    await async_open_door(hass)
    assert light_calls[0].context.user_id == "user-1"


async def test_visibility(manager: Manager) -> None:
    """People see their own requests and those made without a user."""
    mine = await manager.async_create(definition(), "me")
    voice = await manager.async_create(definition(), None)
    assert manager.visible("other", False) == [voice]
    assert manager.visible(None, False) == [voice]
    assert manager.visible("me", False) == [mine, voice]
    assert manager.visible("boss", True) == [mine, voice]
    with pytest.raises(RequestError, match="no request"):
        await manager.async_cancel(mine.id, "other", False)


async def test_update(
    hass: HomeAssistant, manager: Manager, light_calls: list[ServiceCall]
) -> None:
    """A change replaces the fields given and rearms; a bad one changes nothing."""
    request = await manager.async_create(definition(), None)
    with pytest.raises(PolicyError):
        await manager.async_update(
            request.id, {"actions": [{"action": "shell_command.x"}]}, None, False
        )
    assert manager.requests[request.id].actions == TURN_ON
    updated = await manager.async_update(
        request.id,
        {
            "actions": [
                {"action": "light.turn_on", "target": {"entity_id": "light.porch"}}
            ]
        },
        "someone",
        False,
    )
    assert updated.requested_by == "someone"
    await async_open_door(hass)
    assert light_calls[0].data["entity_id"] == ["light.porch"]


async def test_ignored_firing_is_not_stored(
    hass: HomeAssistant, manager: Manager, light_calls: list[ServiceCall]
) -> None:
    """A firing that changes nothing does not write to disk."""
    await manager.async_create(
        definition(
            conditions=[
                {"condition": "state", "entity_id": "input_boolean.fed", "state": "on"}
            ]
        ),
        None,
    )
    with patch.object(manager._store, "async_save") as save:
        await async_open_door(hass)
    assert not light_calls
    assert not save.called


@pytest.mark.parametrize(
    ("changes", "error"),
    [
        ({"at": "2000-01-01T09:00"}, "'at' is in the past"),
        (
            {"at": None, "recurrence": {"time": "08:00", "start": "9999-12-31"}},
            "never occurs",
        ),
    ],
)
async def test_update_cannot_end_a_request(
    manager: Manager, changes: dict[str, Any], error: str
) -> None:
    """A change that would end the request at once is refused."""
    request = await manager.async_create(
        {"summary": "Later", "actions": TURN_ON, "at": soon(hours=8)}, None
    )
    with pytest.raises(RequestError, match=error):
        await manager.async_update(request.id, changes, None, False)
    stored = manager.requests[request.id]
    assert (stored.status, stored.at, stored.next_fire) == (
        "active",
        request.at,
        request.next_fire,
    )


async def test_update_cannot_lower_max_runs_below_the_runs_done(
    hass: HomeAssistant, manager: Manager, light_calls: list[ServiceCall]
) -> None:
    """A limit already reached would otherwise allow one more run."""
    request = await manager.async_create(definition(max_runs=0), None)
    await async_open_door(hass)
    with pytest.raises(RequestError, match="already ran"):
        await manager.async_update(request.id, {"max_runs": 1}, None, False)


async def test_failed_action_is_recorded(hass: HomeAssistant, manager: Manager) -> None:
    """An action that fails is kept on the request and reported."""
    async_mock_service(
        hass, "light", "turn_on", raise_exception=HomeAssistantError("bulb broken")
    )
    request = await manager.async_create(definition(), None)
    await async_open_door(hass)
    assert request.last_error == "bulb broken"
    assert f"whenever_{request.id}" in notifications(hass)


async def test_cancel_stops_running_actions(
    hass: HomeAssistant,
    manager: Manager,
    light_calls: list[ServiceCall],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Cancelling also stops the actions of a run waiting in a delay."""
    request = await manager.async_create(
        definition(actions=[{"delay": {"minutes": 5}}, *TURN_ON]), None
    )
    hass.states.async_set("binary_sensor.door", "on")
    await hass.async_block_till_done()
    await manager.async_cancel(request.id, None, False)
    await advance(hass, freezer, minutes=6)
    assert not light_calls


async def test_survives_reload(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    light_calls: list[ServiceCall],
) -> None:
    """Requests are stored and armed again."""
    created = await entry.runtime_data.async_create(definition(), None)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    await async_open_door(hass)
    assert len(light_calls) == 1
    assert entry.runtime_data.requests[created.id].status == "done"


@pytest.mark.parametrize(("late", "runs"), [(5, 1), (60, 0)])
async def test_missed_while_off(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    light_calls: list[ServiceCall],
    freezer: FrozenDateTimeFactory,
    late: int,
    runs: int,
) -> None:
    """A missed time still runs within the grace period, else it is reported."""
    created = await entry.runtime_data.async_create(
        definition(triggers=[], at=soon(minutes=10)), None
    )
    assert await hass.config_entries.async_unload(entry.entry_id)
    freezer.tick(timedelta(minutes=10 + late))
    assert await hass.config_entries.async_setup(entry.entry_id)
    await advance(hass, freezer, seconds=2)
    assert len(light_calls) == runs
    request = entry.runtime_data.requests[created.id]
    assert request.status == ("done" if runs else "expired")
    assert (f"whenever_{created.id}" in notifications(hass)) is not bool(runs)


async def test_unload_releases_triggers(
    hass: HomeAssistant, entry: MockConfigEntry, light_calls: list[ServiceCall]
) -> None:
    """An unloaded integration does nothing."""
    await entry.runtime_data.async_create(definition(triggers=ON_DOOR), None)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await async_open_door(hass)
    assert not light_calls
    assert await hass.config_entries.async_remove(entry.entry_id)
