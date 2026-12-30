"""The tools, the actions, the list and the setup."""

from typing import Any

import pytest

from custom_components.whenever.const import DOMAIN
from custom_components.whenever.engine import Manager
from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import Context, HomeAssistant, ServiceCall
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import llm
from pytest_homeassistant.common import MockConfigEntry, MockUser

from .conftest import async_setup, async_tool, definition, expose


async def test_tools_are_offered(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """The Assist API has the tools, with schemas a model can read."""
    context = llm.LLMContext(
        platform="test",
        context=Context(),
        language="en",
        assistant="conversation",
        device_id=None,
    )
    api = await llm.async_get_api(hass, "assist", context)
    tools = {t.name: t for t in api.tools if t.name.startswith("whenever__")}
    assert sorted(tools) == [
        "whenever__create",
        "whenever__find_entities",
        "whenever__list",
        "whenever__manage",
        "whenever__update",
    ]
    assert "whenever__ tools" in api.api_prompt
    import probatio

    schema = probatio.to_openapi(tools["whenever__create"].parameters)
    assert schema["properties"]["triggers"]["type"] == "array"
    assert set(schema["required"]) == {"summary", "actions"}


async def test_conversation(
    hass: HomeAssistant, manager: Manager, light_calls: list[ServiceCall]
) -> None:
    """Find, create, list, change and cancel, as a model would."""
    found = await async_tool(hass, "find_entities", {"query": "hall"})
    assert [e["entity_id"] for e in found.data["entities"]] == ["light.hall"]

    # Small models often send JSON as a string, or one object for a list.
    args = definition(
        triggers='[{"trigger":"state","entity_id":"binary_sensor.door","to":"on"}]',
        actions={"action": "light.turn_on", "target": {"entity_id": "light.hall"}},
    )
    saved = await async_tool(hass, "create", args)
    assert not saved.error, saved.data
    request_id = saved.data["saved"]["id"]

    listed = await async_tool(hass, "list", {})
    assert [r["id"] for r in listed.data["requests"]] == [request_id]
    changed = await async_tool(
        hass, "update", {"request_id": request_id, "summary": "New"}
    )
    assert changed.data["saved"]["summary"] == "New"
    for operation in ("pause", "resume", "skip_next", "cancel"):
        result = await async_tool(
            hass, "manage", {"request_id": request_id, "operation": operation}
        )
        assert not result.error, result.data
    assert (await async_tool(hass, "list", {})).data["requests"] == []


async def test_find_hides_what_is_not_exposed(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    """The search shows exposed entities, people and zones, nothing else."""
    found = await async_tool(hass, "find_entities", {})
    ids = {e["entity_id"] for e in found.data["entities"]}
    assert {"light.hall", "person.anna", "zone.home"} <= ids
    assert not ids & {"switch.secret", "alarm_control_panel.home"}
    person = next(e for e in found.data["entities"] if e["entity_id"] == "person.anna")
    assert "state" not in person


@pytest.mark.parametrize(
    "args",
    [
        definition(actions=[{"action": "lock.unlock"}]),
        definition(actions="[not json"),
        definition(triggers=[{"trigger": "nonsense"}]),
        definition(triggers=[{"trigger": "state"}]),
        {"summary": "x"},
    ],
)
async def test_tool_errors(
    hass: HomeAssistant, manager: Manager, args: dict[str, Any]
) -> None:
    """Mistakes come back as errors the model can read, and nothing is saved."""
    result = await async_tool(hass, "create", args)
    assert result.error
    assert result.data["error"]
    assert not manager.requests


async def test_actions(
    hass: HomeAssistant, manager: Manager, light_calls: list[ServiceCall]
) -> None:
    """The same operations as Home Assistant actions."""

    async def act(name: str, data: dict[str, Any]) -> dict[str, Any]:
        response = await hass.services.async_call(
            DOMAIN, name, data, blocking=True, return_response=True
        )
        assert response is not None
        return response

    created = (await act("create", definition()))["request"]
    assert created["run_count"] == 0
    assert "skip_next" not in created
    request_id = created["id"]
    await act("update", {"request_id": request_id, "max_runs": 2})
    for name in ("pause", "resume", "skip_next"):
        await act(name, {"request_id": request_id})
    assert (await act("list", {}))["requests"][0]["max_runs"] == 2
    await act("cancel", {"request_id": request_id})
    assert (await act("list", {}))["requests"] == []
    assert (await act("list", {"include_finished": True}))["requests"]
    with pytest.raises(ServiceValidationError):
        await act("cancel", {"request_id": request_id})


async def test_list(
    hass: HomeAssistant,
    manager: Manager,
    hass_admin_user: MockUser,
) -> None:
    """The list shows open requests; ticking or deleting one cancels it."""
    first = await manager.async_create(
        definition(summary="One", not_before="2099-01-01T00:00", cooldown=90), None
    )
    second = await manager.async_create(definition(summary="Two"), "someone")

    async def act(name: str, data: dict[str, Any], **kwargs: Any) -> Any:
        return await hass.services.async_call(
            "todo",
            name,
            {"entity_id": "todo.whenever", **data},
            blocking=True,
            **kwargs,
        )

    items = await act("get_items", {}, return_response=True)
    assert [i["summary"] for i in items["todo.whenever"]["items"]] == ["One", "Two"]
    assert "binary_sensor.door" in items["todo.whenever"]["items"][0]["description"]
    assert (
        "not_before: '2099-01-01T00:00:00"
        in (items["todo.whenever"]["items"][0]["description"])
    )
    assert "cooldown: 90" in items["todo.whenever"]["items"][0]["description"]
    assert "skip_next" not in items["todo.whenever"]["items"][0]["description"]
    await manager.async_skip_next(first.id, None, False)
    items = await act("get_items", {}, return_response=True)
    assert "skip_next: true" in items["todo.whenever"]["items"][0]["description"]
    await act("update_item", {"item": first.id, "rename": "Uno"})
    assert first.summary == "Uno"
    await act("update_item", {"item": first.id, "status": "completed"})
    assert first.status == "cancelled"
    # Without a user, another person's request cannot be removed.
    with pytest.raises(Exception, match="no request"):
        await act("remove_item", {"item": second.id})
    await act(
        "remove_item",
        {"item": second.id},
        context=Context(user_id=hass_admin_user.id),
    )
    assert second.status == "cancelled"
    assert (state := hass.states.get("todo.whenever"))
    assert state.state == "0"


async def test_config_and_options(hass: HomeAssistant, house: None) -> None:
    """One instance, set up and tuned from the UI."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    again = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert again["type"] is FlowResultType.ABORT

    entry = result["result"]
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    bad = await hass.config_entries.options.async_configure(
        flow["flow_id"], {"extra_actions": ["lock.unlock"]}
    )
    assert bad["errors"] == {"extra_actions": "invalid_action"}
    done = await hass.config_entries.options.async_configure(
        flow["flow_id"],
        {
            "excluded_entities": ["light.hall"],
            "extra_actions": ["shell_command.x"],
            "trusted_scripts": ["script.clean"],
        },
    )
    assert done["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.runtime_data.policy.excluded_entities == {"light.hall"}
    assert entry.runtime_data.policy.trusted_scripts == {"script.clean"}


async def test_diagnostics(hass: HomeAssistant, house: None) -> None:
    """Diagnostics count requests without their content."""
    from custom_components.whenever.diagnostics import (
        async_get_config_entry_diagnostics,
    )

    entry = await async_setup(hass)
    await entry.runtime_data.async_create(definition(), None)
    data = await async_get_config_entry_diagnostics(hass, entry)
    assert data["requests"] == {"active": 1}
    assert "Door light" not in str(data)


async def test_find_details(
    hass: HomeAssistant, entry: MockConfigEntry, hass_admin_user: MockUser
) -> None:
    """Areas, the user's own person, speakers and notifications are reported."""
    from homeassistant.helpers import area_registry as ar, entity_registry as er

    registry = er.async_get(hass)
    area = ar.async_get(hass).async_create("Kitchen")
    lamp = registry.async_get_or_create(
        "light", "test", "lamp", suggested_object_id="lamp", original_name="Lamp"
    )
    registry.async_update_entity(lamp.entity_id, area_id=area.id, aliases=["Bulb"])
    hass.states.async_set("light.lamp", "off", {"friendly_name": "Lamp"})
    hass.states.async_set("person.anna", "home", {"user_id": hass_admin_user.id})
    hass.states.async_set("assist_satellite.kitchen", "idle")
    hass.services.async_register("notify", "mobile_app_phone", lambda call: None)
    expose(hass, "light.lamp")

    found = await async_tool(
        hass, "find_entities", {"query": "kitchen bulb"}, hass_admin_user.id
    )
    first = found.data["entities"][0]
    assert (first["entity_id"], first["area"], first["aliases"]) == (
        "light.lamp",
        "Kitchen",
        ["Bulb"],
    )
    assert found.data["person_of_the_user"] == "person.anna"
    assert found.data["notify_actions"] == ["notify.mobile_app_phone"]
    speakers = await async_tool(hass, "find_entities", {"domain": "assist_satellite"})
    assert [e["entity_id"] for e in speakers.data["entities"]] == [
        "assist_satellite.kitchen"
    ]
    for number in range(50):
        hass.states.async_set(f"person.p{number}", "home")
    assert "more" in (await async_tool(hass, "find_entities", {})).data


async def test_satellite_is_named(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """The model is told which satellite it is answering."""
    from homeassistant.helpers import device_registry as dr, entity_registry as er

    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={("test", "sat")}
    )
    er.async_get(hass).async_get_or_create(
        "assist_satellite",
        "test",
        "sat",
        device_id=device.id,
        suggested_object_id="kitchen",
    )
    context = llm.LLMContext(
        platform="test",
        context=Context(),
        language="en",
        assistant="conversation",
        device_id=device.id,
    )
    api = await llm.async_get_api(hass, "assist", context)
    assert "speaking to assist_satellite.kitchen" in api.api_prompt


async def test_without_setup(hass: HomeAssistant, house: None) -> None:
    """The actions say so when the integration is not set up."""
    entry = await async_setup(hass)
    assert await hass.config_entries.async_unload(entry.entry_id)
    with pytest.raises(ServiceValidationError, match="not set up"):
        await hass.services.async_call(
            DOMAIN, "cancel", {"request_id": "x"}, blocking=True
        )
