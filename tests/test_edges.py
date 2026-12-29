"""Rare paths: races, restarts, failures and limits."""

from datetime import timedelta
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest

from custom_components.whenever.const import KEEP_FINISHED
from custom_components.whenever.engine import Manager, RequestError
from custom_components.whenever.policy import Policy, PolicyChecker, PolicyError
from custom_components.whenever.schedule import Recurrence
from custom_components.whenever.todo import WheneverList
from homeassistant.components.todo import TodoItem, TodoItemStatus
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import MockConfigEntry

from .conftest import TURN_ON, async_open_door, async_setup, async_tool, definition
from .test_engine import advance, soon


async def reload(hass: HomeAssistant, entry: MockConfigEntry) -> Manager:
    """Restart the integration."""
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    manager: Manager = entry.runtime_data
    return manager


async def test_restart_with_every_state(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    light_calls: list[ServiceCall],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Finished, paused, waiting and broken requests survive a restart."""
    # Far from 08:00, so that the daily request is not due during the test.
    await hass.config.async_set_time_zone("UTC")
    freezer.move_to("2026-12-28 12:00:00+00:00")
    manager: Manager = entry.runtime_data
    cancelled = await manager.async_create(definition(), None)
    await manager.async_cancel(cancelled.id, None, False)
    forever = await manager.async_create(definition(max_runs=0), None)
    await manager.async_pause(forever.id, None, False, None)
    timed = await manager.async_create(definition(), None)
    await manager.async_pause(timed.id, None, False, soon(minutes=5))
    over = await manager.async_create(definition(expires=soon(minutes=5)), None)
    broken = await manager.async_create(definition(), None)
    broken.triggers = [{"trigger": "nonsense"}]
    daily = await manager.async_create(
        definition(triggers=[], recurrence={"time": "08:00"}), None
    )
    later = daily.next_fire
    assert await hass.config_entries.async_unload(entry.entry_id)
    freezer.tick(timedelta(minutes=10))
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    requests = entry.runtime_data.requests
    assert [
        requests[r.id].status for r in (cancelled, forever, timed, over, broken, daily)
    ] == ["cancelled", "paused", "active", "expired", "paused", "active"]
    assert requests[broken.id].last_error
    assert requests[daily.id].next_fire == later


async def test_missed_recurrence(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    light_calls: list[ServiceCall],
    freezer: FrozenDateTimeFactory,
) -> None:
    """A missed occurrence of a recurrence is reported and the next one armed."""
    created = await entry.runtime_data.async_create(
        definition(triggers=[], recurrence={"time": "08:00"}), None
    )
    assert await hass.config_entries.async_unload(entry.entry_id)
    freezer.tick(timedelta(days=2))
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    request = entry.runtime_data.requests[created.id]
    assert (request.status, request.last_error) == ("active", "missed")
    assert request.next_fire
    assert request.next_fire > dt_util.now().isoformat()
    assert not light_calls


async def test_stopped_engine_does_nothing(
    hass: HomeAssistant, manager: Manager, light_calls: list[ServiceCall]
) -> None:
    """A late callback after the unload is ignored."""
    request = await manager.async_create(definition(), None)
    await manager.async_stop()
    await manager.async_start()
    await manager._async_fire(request.id, {})
    await manager._async_fire("gone", {})
    await manager._async_expire_due("gone")
    await manager._async_resume_due("gone")
    assert not light_calls


async def test_unload_stops_running_actions(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    light_calls: list[ServiceCall],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Waiting actions are stopped with the integration."""
    await entry.runtime_data.async_create(
        definition(
            actions=[
                {"delay": {"minutes": 5}},
                {"action": "light.turn_on", "target": {"entity_id": "light.hall"}},
            ]
        ),
        None,
    )
    hass.states.async_set("binary_sensor.door", "on")
    await hass.async_block_till_done()
    assert await hass.config_entries.async_unload(entry.entry_id)
    await advance(hass, freezer, minutes=6)
    assert not light_calls


async def test_still_running_is_not_started_again(
    hass: HomeAssistant,
    manager: Manager,
    light_calls: list[ServiceCall],
    freezer: FrozenDateTimeFactory,
) -> None:
    """One run of a request at a time."""
    request = await manager.async_create(
        definition(max_runs=0, actions=[{"delay": {"minutes": 5}}]), None
    )
    hass.states.async_set("binary_sensor.door", "on")
    await hass.async_block_till_done()
    freezer.tick(timedelta(seconds=5))
    hass.states.async_set("binary_sensor.door", "off")
    hass.states.async_set("binary_sensor.door", "on")
    await hass.async_block_till_done()
    assert request.run_count == 1
    await manager.async_cancel(request.id, None, False)


async def test_refused_changes(manager: Manager) -> None:
    """Invalid changes are reported."""
    request = await manager.async_create(definition(), None)
    invalid: list[dict[str, Any]] = [{"cooldown": -1}, {"actions": []}]
    for changes in invalid:
        with pytest.raises(RequestError):
            await manager.async_update(request.id, changes, None, False)
    with pytest.raises(RequestError, match="past"):
        await manager.async_pause(request.id, None, False, "2001-01-01T00:00")
    await manager.async_rename(request.id, "  ", None, False)
    assert request.summary == "Door light"


async def test_update_clears_and_ignores(manager: Manager) -> None:
    """Empty values remove a field; unknown ones are ignored."""
    request = await manager.async_create(definition(expires=soon(days=1)), None)
    changed = await manager.async_update(
        request.id,
        {
            "expires": "",
            "max_runs": 0,
            "status": "done",
            "triggers": [],
            "at": soon(days=1),
        },
        None,
        False,
    )
    assert (changed.expires, changed.max_runs, changed.status) == (None, None, "active")
    assert changed.triggers == []
    assert changed.next_fire == changed.at


async def test_failed_rearm_keeps_the_old_request(manager: Manager) -> None:
    """If the new version cannot be armed the old one stays."""
    request = await manager.async_create(definition(), None)
    original = manager._async_arm
    calls = 0

    async def fail_once(*args: Any, **kwargs: Any) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RequestError("boom")
        await original(*args, **kwargs)

    with patch.object(manager, "_async_arm", fail_once), pytest.raises(RequestError):
        await manager.async_update(request.id, {"summary": "New"}, None, False)
    assert manager.requests[request.id] is request
    assert request.id in manager._unsubs


async def test_triggers_that_cannot_attach(manager: Manager) -> None:
    """A request whose triggers attach to nothing is not saved."""
    with pytest.raises(RequestError, match="set up"):
        await manager.async_create(
            definition(triggers=[{"trigger": "time", "at": "08:00", "enabled": False}]),
            None,
        )
    assert not manager.requests


async def test_resume_after_the_date(
    hass: HomeAssistant, manager: Manager, freezer: FrozenDateTimeFactory
) -> None:
    """A date that passed during a pause expires the request."""
    request = await manager.async_create(
        definition(triggers=[], at=soon(minutes=5)), None
    )
    await manager.async_pause(request.id, None, False, None)
    freezer.tick(timedelta(minutes=10))
    await manager.async_resume(request.id, None, False)
    assert request.status == "expired"


async def test_expiry_between_arm_and_fire(
    hass: HomeAssistant,
    manager: Manager,
    light_calls: list[ServiceCall],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Expiry and pause end are honoured even if their timer is late."""
    request = await manager.async_create(definition(expires=soon(minutes=5)), None)
    paused = await manager.async_create(definition(max_runs=0), None)
    await manager.async_pause(paused.id, None, False, soon(minutes=5))
    freezer.tick(timedelta(minutes=10))
    for item in (request, paused):
        await manager._async_arm(item)
    assert (request.status, paused.status) == ("expired", "active")


async def test_not_before(
    hass: HomeAssistant,
    manager: Manager,
    light_calls: list[ServiceCall],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Nothing happens before the start of a request."""
    await manager.async_create(definition(not_before=soon(hours=1)), None)
    daily = await manager.async_create(
        definition(triggers=[], recurrence={"time": "08:00"}, not_before=soon(days=3)),
        None,
    )
    await async_open_door(hass)
    assert not light_calls
    assert daily.next_fire
    assert daily.next_fire > (dt_util.now() + timedelta(days=2)).isoformat()


async def test_last_occurrence(
    hass: HomeAssistant,
    manager: Manager,
    light_calls: list[ServiceCall],
    freezer: FrozenDateTimeFactory,
) -> None:
    """A schedule with no further occurrence ends."""
    request = await manager.async_create(
        definition(triggers=[], recurrence={"time": "08:00"}), None
    )
    with patch.object(manager, "_next_fire", return_value=None):
        await advance(hass, freezer, days=1)
    assert request.status == "done"


async def test_history_is_bounded(manager: Manager) -> None:
    """Only the latest finished requests are kept."""
    for _ in range(KEEP_FINISHED + 3):
        request = await manager.async_create(definition(), None)
        await manager.async_cancel(request.id, None, False)
    assert len(manager.requests) == KEEP_FINISHED


async def test_failure_of_a_removed_request(
    hass: HomeAssistant, manager: Manager
) -> None:
    """A run failing after its request was forgotten is only logged."""
    request = await manager.async_create(definition(), None)

    class Broken:
        async def async_run(self, *args: Any, **kwargs: Any) -> None:
            raise ValueError("boom")

        async def async_unload(self) -> None:
            return None

    del manager.requests[request.id]
    await manager._async_run(request, Broken(), {})  # type: ignore[arg-type]


async def test_no_second_expiry_notice(manager: Manager) -> None:
    """A request that did run expires silently."""
    request = await manager.async_create(definition(max_runs=0), None)
    request.run_count = 1
    with patch.object(manager, "_notify") as notify:
        manager._expire(request)
    notify.assert_not_called()


async def test_failed_unload_keeps_running(
    hass: HomeAssistant, entry: MockConfigEntry, light_calls: list[ServiceCall]
) -> None:
    """If the list cannot be unloaded the requests stay armed."""
    await entry.runtime_data.async_create(definition(), None)
    with patch.object(
        hass.config_entries, "async_unload_platforms", return_value=False
    ):
        assert not await hass.config_entries.async_unload(entry.entry_id)
    await async_open_door(hass)
    assert len(light_calls) == 1


async def test_diagnostics_hide_entities(hass: HomeAssistant, house: None) -> None:
    """Excluded entities are only counted."""
    from custom_components.whenever.diagnostics import (
        async_get_config_entry_diagnostics,
    )

    entry = await async_setup(hass, excluded_entities=["light.hall"])
    data = await async_get_config_entry_diagnostics(hass, entry)
    assert data["options"] == {"excluded_entities": 1}
    found = await async_tool(hass, "find_entities", {"query": "hall"})
    assert found.data["entities"][0]["excluded"] is True


async def test_area_of_the_device(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """An entity without its own area has the one of its device."""
    from homeassistant.helpers import area_registry as ar, device_registry as dr

    from .conftest import expose

    area = ar.async_get(hass).async_create("Cellar")
    devices = dr.async_get(hass)
    device = devices.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={("test", "d")}
    )
    devices.async_update_device(device.id, area_id=area.id)
    er.async_get(hass).async_get_or_create(
        "light", "test", "d", device_id=device.id, suggested_object_id="cellar"
    )
    hass.states.async_set("light.cellar", "off")
    expose(hass, "light.cellar")
    found = await async_tool(hass, "find_entities", {"query": "cellar"})
    assert found.data["entities"][0]["area"] == "Cellar"


async def test_device_without_satellite(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    """A device that is not a satellite is not named; other APIs get nothing."""
    from custom_components.whenever import llm as platform
    from homeassistant.core import Context
    from homeassistant.helpers import llm

    context = llm.LLMContext(
        platform="test",
        context=Context(),
        language="en",
        assistant="conversation",
        device_id="unknown",
    )
    tools = platform.async_get_tools(hass, context, "assist")
    assert tools
    assert "speaking to" not in (tools.prompt or "")
    assert platform.async_get_tools(hass, context, "other") is None


async def test_list_ignores_empty_updates(
    hass: HomeAssistant, manager: Manager
) -> None:
    """An item without id, or with nothing to change, is left alone."""
    request = await manager.async_create(definition(), None)
    entity = WheneverList("x", manager)
    entity.hass = hass
    await entity.async_update_todo_item(TodoItem(summary="x"))
    await entity.async_update_todo_item(
        TodoItem(uid=request.id, status=TodoItemStatus.NEEDS_ACTION)
    )
    assert request.status == "active"


def test_policy_shapes(hass: HomeAssistant, house: None) -> None:
    """Remaining shapes of triggers, conditions and actions."""
    checker = PolicyChecker(hass, Policy())
    checker.check_triggers({"trigger": "state", "entity_id": "binary_sensor.door"})
    checker.check_conditions(
        [
            {
                "condition": "state",
                "entity_id": "light.hall",
                "state": ["on", "off"],
                "attribute": [{"x": 1}],
            },
            {"condition": "light.is_on", "target": {"entity_id": "light.hall"}},
        ]
    )
    checker.check_actions(
        [
            {"repeat": {"for_each": ["a", "b"], "sequence": [{"delay": 1}]}},
            {
                "choose": [
                    {
                        "conditions": [{"condition": "sun", "after": "sunset"}],
                        "sequence": [{"delay": 1}],
                    }
                ]
            },
            {"if": [{"condition": "sun", "after": "sunset"}], "then": [{"delay": 1}]},
        ]
    )
    refused: list[list[Any]] = [
        [{"entity_id": "light.hall"}],
        [{"condition": "or", "conditions": [], "extra": 1}],
    ]
    for conditions in refused:
        with pytest.raises(PolicyError):
            checker.check_conditions(conditions)
    registry_id = er.async_get(hass).async_get_or_create("light", "test", "r").id
    with pytest.raises(PolicyError, match="registry"):
        checker.check_triggers([{"trigger": "event", "event_type": registry_id}])
    loop = {"condition": "sun", "after": "sunset"}
    for delay in (None, "nonsense", 0):
        steps: list[dict[str, Any]] = [{"delay": delay}]
        with pytest.raises(PolicyError, match="delay"):
            checker.check_actions([{"repeat": {"while": [loop], "sequence": steps}}])
    with pytest.raises(PolicyError, match="delay"):
        checker.check_actions(
            [
                {
                    "repeat": {
                        "while": [loop],
                        "sequence": [{"delay": 5, "enabled": False}],
                    }
                }
            ]
        )


async def test_extra_action_targets_are_checked(
    hass: HomeAssistant, house: None
) -> None:
    """An additional action still needs exposed targets."""
    checker = PolicyChecker(hass, Policy(extra_actions=frozenset({"my.do"})))
    checker.check_actions([{"action": "my.do", "target": {"entity_id": "light.hall"}}])
    with pytest.raises(PolicyError):
        checker.check_actions(
            [{"action": "my.do", "target": {"entity_id": "switch.secret"}}]
        )


def test_empty_recurrence() -> None:
    """Without any key every day is valid."""
    today = dt_util.now().date()
    assert Recurrence.parse({}, today).valid_day(today)


def test_recurrence_exhausted_by_excluded_days() -> None:
    """The search gives up when every day it looks at is excluded."""
    today = dt_util.now().date()
    excluded = [(today + timedelta(days=n)).isoformat() for n in range(3)]
    rule = Recurrence.parse({"time": "08:00", "except_dates": excluded}, today)
    with patch("custom_components.whenever.schedule._HORIZON_DAYS", 2):
        assert rule.next_time(dt_util.now()) is None


async def test_advance_without_a_due_time(manager: Manager) -> None:
    """The next occurrence is counted from now when none was due."""
    request = await manager.async_create(
        definition(triggers=[], recurrence={"time": "08:00"}), None
    )
    first = request.next_fire
    manager._advance(request, None)
    assert request.next_fire == first


def test_group_members_without_state(hass: HomeAssistant, house: None) -> None:
    """A member that has no state yet is still checked by domain."""
    from .conftest import expose

    checker = PolicyChecker(hass, Policy())
    turn_on = [{"action": "light.turn_on", "target": {"entity_id": "light.g"}}]
    hass.states.async_set("light.g", "off", {"entity_id": ["light.later"]})
    expose(hass, "light.g")
    checker.check_actions(turn_on)
    hass.states.async_set("light.g", "off", {"entity_id": ["lock.later"]})
    with pytest.raises(PolicyError):
        checker.check_actions(turn_on)
    checker.check_conditions(
        [{"condition": "and", "conditions": [{"condition": "sun", "after": "sunset"}]}]
    )


# Accepted by 0.2.1, where the first search for its next date never returned.
STUCK = {"rrule": "FREQ=DAILY;INTERVAL=0", "time": "08:00"}
STUCK_WINDOW = {"rrule": "FREQ=DAILY;BYMONTH=2;BYMONTHDAY=30"}


async def test_stored_recurrence_no_longer_accepted(
    hass: HomeAssistant, entry: MockConfigEntry, light_calls: list[ServiceCall]
) -> None:
    """After an update such a request is paused and reported, and can be cancelled."""
    manager: Manager = entry.runtime_data
    daily = await manager.async_create(
        definition(triggers=[], recurrence={"time": "08:00"}), None
    )
    window = await manager.async_create(
        definition(recurrence={"rrule": "FREQ=DAILY"}), None
    )
    daily.recurrence = STUCK
    window.recurrence = STUCK_WINDOW
    manager = await reload(hass, entry)
    for request_id in (daily.id, window.id):
        request = manager.requests[request_id]
        assert request.status == "paused"
        assert request.last_error
        assert request.next_fire is None
        with pytest.raises(ValueError, match="rrule"):
            await manager.async_resume(request_id, None, False)
        assert manager.requests[request_id].status == "paused"
    await async_open_door(hass)
    assert not light_calls
    await manager.async_cancel(daily.id, None, False)
    assert manager.requests[daily.id].status == "cancelled"


async def test_stored_recurrence_when_a_pause_ends(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The end of a pause reports it too."""
    manager: Manager = entry.runtime_data
    request = await manager.async_create(
        definition(triggers=[], recurrence={"time": "08:00"}), None
    )
    await manager.async_pause(request.id, None, False, soon(minutes=5))
    request.recurrence = STUCK
    await advance(hass, freezer, minutes=6)
    assert request.status == "paused"
    assert request.paused_until is None
    assert request.last_error


async def test_endless_rule_is_refused(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    """Neither the action nor the tool saves a rule that used to hang."""
    with pytest.raises(ServiceValidationError, match="INTERVAL"):
        await hass.services.async_call(
            "whenever",
            "create",
            {"summary": "Stuck", "actions": TURN_ON, "recurrence": STUCK},
            blocking=True,
        )
    result = await async_tool(
        hass,
        "create",
        {"summary": "Stuck", "actions": TURN_ON, "recurrence": STUCK},
    )
    assert "INTERVAL" in str(result)
    assert not entry.runtime_data.requests
