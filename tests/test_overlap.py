"""A new request that would run together with a saved one is discussed first."""

from typing import Any

import pytest

from custom_components.whenever.engine import Manager
from homeassistant.core import HomeAssistant

from .conftest import ON_DOOR, async_tool, definition


def lights(entity_id: str) -> list[dict[str, Any]]:
    return [{"action": "light.turn_on", "target": {"entity_id": entity_id}}]


NOTIFY = [{"action": "persistent_notification.create", "data": {"message": "Door"}}]
# The same target, buried in the structure of the actions.
NESTED = [
    {
        "if": [
            {"condition": "state", "entity_id": "input_boolean.fed", "state": "off"}
        ],
        "then": [{"parallel": [{"sequence": lights("light.hall")}]}],
    }
]
AT = {"triggers": [], "at": "2099-01-01T12:00"}
DAILY = {"triggers": [], "recurrence": {"time": "12:00"}}


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ({}, {}),
        ({}, {"actions": NESTED}),
        # Written another way, it is still the door opening.
        (
            {},
            {
                "triggers": [
                    {**ON_DOOR[0], "from": "off", "for": {"seconds": 5}, "id": "a"}
                ]
            },
        ),
        ({}, {"triggers": [{**ON_DOOR[0], "entity_id": ["binary_sensor.door"]}]}),
        (AT, AT),
        (DAILY, DAILY),
    ],
    ids=["same", "nested", "rewritten", "list", "at", "recurrence"],
)
async def test_overlap_is_not_saved(
    hass: HomeAssistant,
    manager: Manager,
    first: dict[str, Any],
    second: dict[str, Any],
) -> None:
    """Nothing is stored until the user has decided, or asked to keep both."""
    saved = await async_tool(hass, "create", definition(**first))
    again = await async_tool(hass, "create", definition(summary="Two", **second))
    assert not again.error, again.data
    assert "saved" not in again.data
    assert "Nothing was saved" in again.data["not_saved"]
    assert [r["id"] for r in again.data["overlapping"]] == [saved.data["saved"]["id"]]
    assert len(manager.requests) == 1

    kept = await async_tool(
        hass, "create", definition(summary="Two", keep_both=True, **second)
    )
    assert kept.data["saved"]["summary"] == "Two"
    assert len(manager.requests) == 2


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ({}, {"actions": lights("light.porch")}),
        ({"actions": NOTIFY}, {"actions": NOTIFY}),
        ({}, {"triggers": [{**ON_DOOR[0], "to": "off"}]}),
        (AT, {**AT, "at": "2099-01-02T12:00"}),
    ],
    ids=["other-target", "messages", "other-event", "other-time"],
)
async def test_independent_requests_are_saved(
    hass: HomeAssistant,
    manager: Manager,
    first: dict[str, Any],
    second: dict[str, Any],
) -> None:
    """Different things, messages and different moments do not get in the way."""
    await async_tool(hass, "create", definition(**first))
    again = await async_tool(hass, "create", definition(summary="Two", **second))
    assert "saved" in again.data, again.data
    assert len(manager.requests) == 2


async def test_overlap_of_others_and_of_finished_is_ignored(
    hass: HomeAssistant, manager: Manager
) -> None:
    """A caller is not told about requests it cannot see, or about old ones."""
    await manager.async_create(definition(), "someone else")
    mine = await async_tool(hass, "create", definition(), user_id="me")
    assert "saved" in mine.data, mine.data
    await manager.async_cancel(mine.data["saved"]["id"], "me", False)
    again = await async_tool(hass, "create", definition(), user_id="me")
    assert "saved" in again.data, again.data


async def test_scripts_and_scenes_count_as_targets(
    hass: HomeAssistant, manager: Manager
) -> None:
    """Two calls of the same script, however they are written, overlap."""
    from custom_components.whenever.overlap import targets

    assert targets([{"action": "script.clean", "data": {"rooms": ["a"]}}]) == {
        "script.clean"
    }
    assert targets(
        [
            {"action": "script.turn_on", "target": {"entity_id": "script.clean"}},
            {"scene": "scene.night"},
            {"choose": [{"sequence": lights("light.hall")}], "default": []},
            {"repeat": {"count": 2, "sequence": lights("light.porch")}},
            {"delay": {"seconds": 1}},
        ]
    ) == {"script.clean", "scene.night", "light.hall", "light.porch"}
