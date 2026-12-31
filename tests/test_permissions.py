"""What a request reaches, depending on who wrote it and on the settings."""

from typing import Any

import pytest

from custom_components.whenever.engine import Manager, RequestError
from custom_components.whenever.policy import PolicyError
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from pytest_homeassistant.common import MockUser

from .conftest import TURN_ON, async_setup, async_tool, definition, expose

# Refused to the agent with the default settings.
BEYOND_THE_AGENT: dict[str, dict[str, Any]] = {
    "not-exposed": {
        "actions": [
            {"action": "switch.turn_on", "target": {"entity_id": "switch.secret"}}
        ]
    },
    "no-target": {"actions": [{"action": "shell_command.backup"}]},
    "lock": {
        "actions": [{"action": "lock.unlock", "target": {"entity_id": "lock.front"}}]
    },
    "gate": {
        "actions": [
            {"action": "cover.open_cover", "target": {"entity_id": "cover.gate"}}
        ]
    },
    "watch-hidden": {
        "triggers": [{"trigger": "state", "entity_id": "switch.secret", "to": "on"}]
    },
    "webhook": {"triggers": [{"trigger": "webhook", "webhook_id": "abc"}]},
}


def action(name: str, entity_id: str) -> list[dict[str, Any]]:
    return [{"action": name, "target": {"entity_id": entity_id}}]


@pytest.mark.parametrize("case", BEYOND_THE_AGENT)
async def test_a_user_reaches_more_than_the_agent(
    hass: HomeAssistant, house: None, case: str
) -> None:
    """With no user, as from an automation, a request is as free as one."""
    entry = await async_setup(hass)
    manager: Manager = entry.runtime_data
    written = definition(**BEYOND_THE_AGENT[case])
    with pytest.raises(PolicyError):
        await manager.async_create(written, None)
    request = await manager.async_create(written, None, author="user")
    assert (request.author, request.status) == ("user", "active")


async def test_rights_of_a_user_who_is_not_an_administrator(
    hass: HomeAssistant,
    house: None,
    hass_admin_user: MockUser,
    hass_read_only_user: MockUser,
) -> None:
    """Any action, which Home Assistant checks when it runs; no special triggers."""
    entry = await async_setup(hass)
    manager: Manager = entry.runtime_data
    webhook = definition(**BEYOND_THE_AGENT["webhook"])
    shell = definition(**BEYOND_THE_AGENT["no-target"])
    await manager.async_create(shell, hass_read_only_user.id, author="user")
    with pytest.raises(PolicyError, match="webhook"):
        await manager.async_create(webhook, hass_read_only_user.id, author="user")
    await manager.async_create(webhook, hass_admin_user.id, author="user")


@pytest.mark.parametrize("author", ["agent", "user"])
@pytest.mark.parametrize(
    ("settings", "changes"),
    [
        ({"excluded_entities": ["light.hall"]}, {}),
        ({"excluded_entities": ["binary_sensor.door"]}, {}),
        ({"allowed_entities": ["light.hall"]}, {}),
        ({"allowed_entities": ["binary_sensor.door"]}, {}),
        # A whitelist does not bring back what is excluded.
        (
            {
                "allowed_entities": ["light.hall", "binary_sensor.door"],
                "excluded_entities": ["light.hall"],
            },
            {},
        ),
        (
            {"excluded_entities": ["light.porch"]},
            {
                "actions": [
                    {
                        "action": "scene.apply",
                        "data": {"entities": {"light.porch": "on"}},
                    }
                ]
            },
        ),
    ],
    ids=["no-action", "no-watch", "unlisted-watch", "unlisted-action", "both", "scene"],
)
async def test_settings_bound_everybody(
    hass: HomeAssistant,
    house: None,
    author: str,
    settings: dict[str, Any],
    changes: dict[str, Any],
) -> None:
    """The blacklist hides, the whitelist limits, whoever is writing."""
    entry = await async_setup(hass, **settings)
    with pytest.raises(PolicyError):
        await entry.runtime_data.async_create(
            definition(**changes), None, author=author
        )


async def test_whitelist(hass: HomeAssistant, house: None) -> None:
    """What is listed works, and zones, people and the sun need no listing."""
    entry = await async_setup(
        hass, allowed_entities=["light.hall", "binary_sensor.door"]
    )
    manager: Manager = entry.runtime_data
    await manager.async_create(definition(), None)
    await manager.async_create(
        definition(
            conditions=[
                {"condition": "zone", "entity_id": "person.anna", "zone": "zone.home"}
            ]
        ),
        None,
    )
    for author in ("agent", "user"):
        with pytest.raises(PolicyError, match=r"switch\.secret"):
            await manager.async_create(
                definition(
                    actions=[
                        {
                            "action": "script.turn_on",
                            "target": {"entity_id": "switch.secret"},
                        }
                    ]
                ),
                None,
                author=author,
            )
    found = await async_tool(hass, "find_entities", {"query": "light"})
    hidden = {e["entity_id"] for e in found.data["entities"] if e.get("excluded")}
    assert hidden == {"light.porch"}


@pytest.mark.parametrize(
    "actions",
    [
        action("lock.unlock", "lock.front"),
        action("cover.open_cover", "cover.gate"),
        action("alarm_control_panel.alarm_disarm", "alarm_control_panel.home"),
    ],
    ids=["lock", "gate", "alarm"],
)
async def test_protections_switched_off(
    hass: HomeAssistant, house: None, actions: list[dict[str, Any]]
) -> None:
    """Without the protections the agent reaches what is exposed, and no more."""
    expose(hass, "alarm_control_panel.home")
    entry = await async_setup(hass, protect_unattended=False)
    manager: Manager = entry.runtime_data
    await manager.async_create(definition(actions=actions), None)
    for refused in ("not-exposed", "no-target"):
        with pytest.raises(PolicyError):
            await manager.async_create(definition(**BEYOND_THE_AGENT[refused]), None)


async def test_who_last_wrote_the_actions(hass: HomeAssistant, house: None) -> None:
    """A change by the agent brings a request within its reach, or is refused."""
    entry = await async_setup(hass)
    manager: Manager = entry.runtime_data
    powerful = definition(**BEYOND_THE_AGENT["no-target"])
    request = await manager.async_create(powerful, None, author="user")

    # The agent may rename it, not reshape it while it keeps what it cannot do.
    renamed = await manager.async_update(request.id, {"summary": "New"}, None, False)
    assert renamed.author == "user"
    with pytest.raises(PolicyError):
        await manager.async_update(request.id, {"cooldown": 5}, None, False)
    assert manager.requests[request.id].author == "user"
    rewritten = await manager.async_update(
        request.id, {"actions": TURN_ON}, None, False
    )
    assert rewritten.author == "agent"

    # A user changing something else leaves the actions to their author.
    kept = await manager.async_update(
        request.id, {"cooldown": 5}, None, True, author="user"
    )
    assert kept.author == "agent"
    taken = await manager.async_update(
        request.id, {"actions": powerful["actions"]}, None, True, author="user"
    )
    assert taken.author == "user"


async def test_the_action_and_the_tool_write_as_different_authors(
    hass: HomeAssistant, house: None
) -> None:
    """whenever.create is the user writing; the tool is the agent."""
    entry = await async_setup(hass)
    manager: Manager = entry.runtime_data
    data = definition(**BEYOND_THE_AGENT["no-target"])
    refused = await async_tool(hass, "create", data)
    assert refused.error
    await hass.services.async_call("whenever", "create", data, blocking=True)
    (request,) = manager.requests.values()
    assert request.author == "user"
    await hass.services.async_call(
        "whenever",
        "update",
        {"request_id": request.id, "actions": data["actions"], "max_runs": 2},
        blocking=True,
    )
    assert manager.requests[request.id].author == "user"
    changed = await async_tool(
        hass, "update", {"request_id": request.id, "max_runs": 3}
    )
    assert changed.error, changed.data
    with pytest.raises(RequestError):
        manager.get("nothing", None, True)


@pytest.mark.parametrize(
    ("settings", "author", "allowed"),
    [
        # A script that unlocks: for the user, or without the protections.
        ({}, "agent", False),
        ({}, "user", True),
        ({"protect_unattended": False}, "agent", True),
        # What is excluded stays so inside a script, for everybody.
        ({"excluded_entities": ["lock.front"]}, "user", False),
        (
            {"excluded_entities": ["lock.front"], "protect_unattended": False},
            "agent",
            False,
        ),
    ],
)
async def test_what_is_inside_a_script(
    hass: HomeAssistant,
    house: None,
    settings: dict[str, Any],
    author: str,
    allowed: bool,
) -> None:
    """Scripts are followed, whoever calls them."""
    assert await async_setup_component(
        hass,
        "script",
        {"script": {"open_up": {"sequence": action("lock.unlock", "lock.front")}}},
    )
    expose(hass, "script.open_up")
    entry = await async_setup(hass, **settings)
    written = definition(actions=[{"action": "script.open_up"}])
    create = entry.runtime_data.async_create(written, None, author=author)
    if allowed:
        assert (await create).status == "active"
    else:
        with pytest.raises(PolicyError):
            await create
