"""Fixtures for the Whenever tests."""

from typing import Any

import pytest

from custom_components.whenever.const import DOMAIN
from custom_components.whenever.engine import Manager
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers import llm
from homeassistant.setup import async_setup_component
from pytest_homeassistant.common import MockConfigEntry, async_mock_service


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Load the integration from custom_components."""


@pytest.fixture
async def house(hass: HomeAssistant) -> None:
    """A small house: some entities exposed to the assistant, some not."""
    assert await async_setup_component(hass, "homeassistant", {})
    hass.states.async_set("light.hall", "off", {"friendly_name": "Hall light"})
    hass.states.async_set("light.porch", "off", {"friendly_name": "Porch light"})
    hass.states.async_set("binary_sensor.door", "off", {"device_class": "door"})
    hass.states.async_set("input_boolean.fed", "off")
    hass.states.async_set("switch.secret", "off")
    hass.states.async_set("lock.front", "locked")
    hass.states.async_set("alarm_control_panel.home", "armed_away")
    hass.states.async_set("cover.gate", "closed", {"device_class": "gate"})
    hass.states.async_set("cover.blind", "closed", {"device_class": "blind"})
    hass.states.async_set("person.anna", "not_home")
    hass.states.async_set("zone.home", "0", {"latitude": 1, "longitude": 1})
    for entity_id in (
        "light.hall",
        "light.porch",
        "binary_sensor.door",
        "input_boolean.fed",
        "lock.front",
        "cover.gate",
        "cover.blind",
    ):
        expose(hass, entity_id)
    expose(hass, "switch.secret", False)


def expose(hass: HomeAssistant, entity_id: str, value: bool = True) -> None:
    """Change the exposure of an entity."""
    from homeassistant.components.homeassistant.exposed_entities import (
        async_expose_entity,
    )

    async_expose_entity(hass, "conversation", entity_id, value)


async def async_setup(hass: HomeAssistant, **options: Any) -> MockConfigEntry:
    """Set up the integration."""
    entry = MockConfigEntry(domain=DOMAIN, title="Whenever", options=options)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


@pytest.fixture
async def entry(hass: HomeAssistant, house: None) -> MockConfigEntry:
    """The integration with default options."""
    return await async_setup(hass)


@pytest.fixture
def manager(entry: MockConfigEntry) -> Manager:
    """The engine of the loaded integration."""
    engine: Manager = entry.runtime_data
    return engine


@pytest.fixture
def light_calls(hass: HomeAssistant) -> list[ServiceCall]:
    """Record light.turn_on calls."""
    return async_mock_service(hass, "light", "turn_on")


ON_DOOR = [{"trigger": "state", "entity_id": "binary_sensor.door", "to": "on"}]
TURN_ON = [{"action": "light.turn_on", "target": {"entity_id": "light.hall"}}]


def definition(**changes: Any) -> dict[str, Any]:
    """A request that turns the hall light on when the door opens."""
    return {"summary": "Door light", "triggers": ON_DOOR, "actions": TURN_ON} | changes


async def async_open_door(hass: HomeAssistant) -> None:
    """Make the door trigger fire once."""
    hass.states.async_set("binary_sensor.door", "off", {"device_class": "door"})
    await hass.async_block_till_done()
    hass.states.async_set("binary_sensor.door", "on", {"device_class": "door"})
    await hass.async_block_till_done(wait_background_tasks=True)


async def async_tool(
    hass: HomeAssistant, name: str, args: dict[str, Any], user_id: str | None = None
) -> Any:
    """Call a tool the way a conversation agent does."""
    from homeassistant.core import Context

    context = llm.LLMContext(
        platform="test",
        context=Context(user_id=user_id),
        language="en",
        assistant="conversation",
        device_id=None,
    )
    api = await llm.async_get_api(hass, "assist", context)
    return await api.async_call_tool(llm.ToolInput(f"whenever__{name}", args))
