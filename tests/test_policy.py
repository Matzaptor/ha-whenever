"""The allow lists: everything not listed is refused."""

from types import SimpleNamespace
from typing import Any

import pytest

from custom_components.whenever.policy import Policy, PolicyChecker, PolicyError
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

from .conftest import expose

pytestmark = pytest.mark.usefixtures("house")


def call(action: str, on: Any = None, /, **data: Any) -> dict[str, Any]:
    """Build a service action."""
    step: dict[str, Any] = {"action": action}
    if on is not None:
        step["target"] = {"entity_id": on}
    if data:
        step["data"] = data
    return step


def notify(**data: Any) -> dict[str, Any]:
    """Build a phone notification."""
    return call("notify.mobile_app_phone", **data)


@pytest.mark.parametrize(
    "step",
    [
        call("light.turn_on", "light.hall", brightness_pct=50),
        call("light.turn_on", ["light.hall", "light.porch"]),
        call("homeassistant.turn_off", "light.hall"),
        call("cover.close_cover", "cover.gate"),
        call("cover.open_cover", "cover.blind"),
        notify(message="Feed the fish", title="Reminder"),
        call("persistent_notification.create", message="Hi"),
        {"delay": {"minutes": 5}},
        {"stop": "done"},
        {"condition": "state", "entity_id": "input_boolean.fed", "state": "off"},
        {
            "if": [{"condition": "state", "entity_id": "light.hall", "state": "on"}],
            "then": [call("light.turn_off", "light.hall")],
            "else": [call("light.turn_on", "light.hall")],
        },
        {
            "choose": [
                {
                    "conditions": [{"condition": "sun", "after": "sunset"}],
                    "sequence": [call("light.turn_on", "light.hall")],
                }
            ],
            "default": [notify(message="x")],
        },
        {"repeat": {"count": 3, "sequence": [notify(message="x")]}},
        {
            "repeat": {
                "while": [
                    {"condition": "state", "entity_id": "light.hall", "state": "on"}
                ],
                "sequence": [{"delay": 60}, notify(message="x")],
            }
        },
        {"parallel": [notify(message="x"), {"sequence": [{"delay": 1}]}]},
        {
            "wait_for_trigger": [
                {"trigger": "state", "entity_id": "binary_sensor.door", "to": "off"}
            ],
            "timeout": {"minutes": 1},
        },
    ],
)
def test_allowed_actions(hass: HomeAssistant, step: dict[str, Any]) -> None:
    """Ordinary actions on exposed entities pass."""
    PolicyChecker(hass, Policy()).check_actions([step])


@pytest.mark.parametrize(
    "step",
    [
        # Locks and alarm, directly or through generic actions.
        call("lock.unlock", "lock.front"),
        call("homeassistant.turn_off", "lock.front"),
        call("alarm_control_panel.alarm_disarm", "alarm_control_panel.home"),
        # Actions without an entity, which exposure cannot bound.
        call("shell_command.run"),
        call("mqtt.publish", topic="x", payload="UNLOCK"),
        call("homeassistant.stop"),
        call("homeassistant.restart"),
        call("rest_command.call"),
        call("automation.turn_off", "automation.x"),
        call("script.reload"),
        call("scene.apply", entities={"lock.front": "unlocked"}),
        call("scene.create", scene_id="x", entities={}),
        call("whenever.cancel", request_id="x"),
        {"event": "my_event"},
        {"device_id": "abc", "domain": "lock", "type": "unlock"},
        {"variables": {"a": 1}},
        {"wait_template": "{{ true }}"},
        {"set_conversation_response": "hi"},
        {"service": "light.turn_on", "entity_id": "light.hall"},
        # Smuggling a second kind of action into one step.
        {"action": "light.turn_on", "event": "x"},
        {"delay": 1, "action": "shell_command.run"},
        # Targets the check cannot see through.
        {"action": "light.turn_on", "target": {"area_id": "hall"}},
        {"action": "light.turn_on", "target": {"label_id": "x"}},
        call("light.turn_on", "all"),
        call("light.turn_on", "light.hall,lock.front"),
        call("light.turn_on", "0123456789abcdef0123456789abcdef"),
        call("light.turn_on", "light.hall", entity_id="switch.secret"),
        call("light.turn_on", "light.hall", area_id="hall"),
        {"action": "light.turn_on"},
        # Entities out of reach.
        call("switch.turn_on", "switch.secret"),
        call("light.turn_on", "light.nowhere"),
        call("light.turn_on", "switch.secret"),
        call("homeassistant.turn_on", "cover.gate"),
        call("cover.open_cover", "cover.gate"),
        call("cover.toggle", "cover.gate"),
        # Templates would get around every check.
        call("light.turn_on", "{{ 'lock.front' }}"),
        call("{{ 'lock.unlock' }}", "lock.front"),
        notify(message="{{ states('lock.front') }}"),
        {"delay": "{{ 1 }}"},
        # Commands to the phone and other notification payloads.
        notify(message="command_webview"),
        notify(message=" Command_Activity"),
        notify(message="x", data={"actions": []}),
        notify(),
        # Loops that would flood.
        {"repeat": {"count": 51, "sequence": [notify(message="x")]}},
        {"repeat": {"count": "3", "sequence": [notify(message="x")]}},
        {
            "repeat": {
                "count": 50,
                "sequence": [{"repeat": {"count": 50, "sequence": [{"delay": 1}]}}],
            }
        },
        {
            "repeat": {
                "until": [
                    {"condition": "state", "entity_id": "light.hall", "state": "on"}
                ],
                "sequence": [notify(message="x")],
            }
        },
        # Hidden deeper in the structure.
        {"parallel": [{"sequence": [call("shell_command.run")]}]},
        {"sequence": [{"if": [], "then": [call("shell_command.run")]}]},
        {"choose": [], "default": [call("shell_command.run")]},
    ],
)
def test_refused_actions(hass: HomeAssistant, step: dict[str, Any]) -> None:
    """Anything outside the allow list is refused."""
    with pytest.raises(PolicyError):
        PolicyChecker(hass, Policy()).check_actions([step])


def test_openings_option(hass: HomeAssistant) -> None:
    """The gate opens only when the option allows it."""
    PolicyChecker(hass, Policy(allow_openings=True)).check_actions(
        [call("cover.open_cover", "cover.gate")]
    )


def test_exclusion_covers_groups(hass: HomeAssistant) -> None:
    """An excluded or forbidden entity cannot be reached through a group."""
    hass.states.async_set("light.group", "off", {"entity_id": ["light.porch"]})
    expose(hass, "light.group")
    step = call("light.turn_on", "light.group")
    PolicyChecker(hass, Policy()).check_actions([step])
    with pytest.raises(PolicyError, match="excluded"):
        PolicyChecker(
            hass, Policy(excluded_entities=frozenset({"light.porch"}))
        ).check_actions([step])
    hass.states.async_set("light.group", "off", {"entity_id": ["lock.front"]})
    with pytest.raises(PolicyError, match="never"):
        PolicyChecker(hass, Policy()).check_actions([step])


def test_extra_actions(hass: HomeAssistant) -> None:
    """An administrator can allow more actions, never locks."""
    policy = Policy(extra_actions=frozenset({"shell_command.run", "lock.unlock"}))
    PolicyChecker(hass, policy).check_actions([call("shell_command.run")])
    with pytest.raises(PolicyError):
        PolicyChecker(hass, policy).check_actions([call("lock.unlock", "lock.front")])


@pytest.mark.parametrize(
    "trigger",
    [
        {"trigger": "state", "entity_id": "binary_sensor.door", "to": "on"},
        {"trigger": "state", "entity_id": "lock.front"},
        {"trigger": "zone", "entity_id": "person.anna", "zone": "zone.home"},
        {"trigger": "time", "at": "20:00:00"},
        {"trigger": "sun", "event": "sunset"},
        {"trigger": "event", "event_type": "doorbell"},
        {"trigger": "light.turned_on", "target": {"entity_id": "light.hall"}},
    ],
)
def test_allowed_triggers(hass: HomeAssistant, trigger: dict[str, Any]) -> None:
    """Exposed entities, people, zones, time and events can be watched."""
    PolicyChecker(hass, Policy()).check_triggers([trigger])


@pytest.mark.parametrize(
    "trigger",
    [
        {"trigger": "webhook", "webhook_id": "x"},
        {"trigger": "conversation", "command": "open"},
        {"platform": "webhook", "webhook_id": "x"},
        {"trigger": "time", "platform": "webhook"},
        {"triggers": [{"trigger": "time", "at": "20:00"}]},
        {"trigger": "template", "value_template": "{{ true }}"},
        {"trigger": "mqtt", "topic": "#"},
        {"trigger": "device", "device_id": "x"},
        {"trigger": "event", "event_type": "state_changed"},
        {"trigger": "event", "event_type": ["ok", "call_service"]},
        {"trigger": "state", "entity_id": "switch.secret"},
        {"trigger": "state", "entity_id": "light.hall,switch.secret"},
        {"trigger": "state", "entity_id": ["SWITCH.SECRET"]},
        {
            "trigger": "numeric_state",
            "entity_id": "light.hall",
            "above": "Switch.Secret",
        },
        {"trigger": "time", "at": "switch.secret"},
        {"trigger": "light.turned_on", "target": {"area_id": "hall"}},
        {"trigger": "state", "entity_id": "light.hall", "for": "{{ 1 }}"},
    ],
)
def test_refused_triggers(hass: HomeAssistant, trigger: dict[str, Any]) -> None:
    """Ways in from outside and unexposed states are refused."""
    with pytest.raises(PolicyError):
        PolicyChecker(hass, Policy()).check_triggers([trigger])


def test_watch_any(hass: HomeAssistant) -> None:
    """The option frees triggers and conditions, not webhooks."""
    checker = PolicyChecker(hass, Policy(watch_any=True))
    checker.check_triggers([{"trigger": "state", "entity_id": "switch.secret"}])
    checker.check_conditions(
        [{"condition": "template", "value_template": "{{ true }}"}]
    )
    with pytest.raises(PolicyError):
        checker.check_triggers([{"trigger": "webhook", "webhook_id": "x"}])


@pytest.mark.parametrize(
    "condition",
    [
        {"condition": "state", "entity_id": "switch.secret", "state": "on"},
        {"condition": "template", "value_template": "{{ true }}"},
        {"condition": "not", "conditions": [{"condition": "device"}]},
        {
            "condition": "state",
            "entity_id": "light.hall",
            "state": "switch.secret",
        },
    ],
)
def test_refused_conditions(hass: HomeAssistant, condition: dict[str, Any]) -> None:
    """Conditions read only what the assistant can see."""
    with pytest.raises(PolicyError):
        PolicyChecker(hass, Policy()).check_conditions([condition])


def speak(action: str, entity_id: str, **data: Any) -> dict[str, Any]:
    """Build an action for something that only receives a message."""
    return call(action, entity_id, **({"message": "hi"} | data))


def test_speakers(hass: HomeAssistant) -> None:
    """Announcements and notify entities need no exposure, only to exist."""
    hass.states.async_set("assist_satellite.kitchen", "idle")
    hass.states.async_set("notify.tv", "unknown")
    PolicyChecker(hass, Policy()).check_actions(
        [
            speak("assist_satellite.announce", "assist_satellite.kitchen"),
            speak("notify.send_message", "notify.tv"),
        ]
    )
    refused = [
        speak("assist_satellite.announce", "notify.tv"),
        speak("assist_satellite.announce", "assist_satellite.attic"),
        speak("assist_satellite.announce", "assist_satellite.kitchen", media_id="x"),
        call("assist_satellite.announce", message="hi"),
        speak("persistent_notification.create", "notify.tv"),
        speak("notify.mobile_app_phone", "notify.tv"),
    ]
    for step in refused:
        with pytest.raises(PolicyError):
            PolicyChecker(hass, Policy()).check_actions([step])
    with pytest.raises(PolicyError, match="excluded"):
        PolicyChecker(
            hass, Policy(excluded_entities=frozenset({"notify.tv"}))
        ).check_actions([speak("notify.send_message", "notify.tv")])


async def test_scripts_and_scenes(hass: HomeAssistant) -> None:
    """A script or scene is allowed only if everything inside it is."""
    assert await async_setup_component(
        hass,
        "script",
        {
            "script": {
                "lights": {
                    "sequence": [
                        {
                            "action": "light.turn_on",
                            "target": {"entity_id": "light.hall"},
                        }
                    ]
                },
                "unlock": {
                    "sequence": [
                        {
                            "action": "lock.unlock",
                            "target": {"entity_id": "lock.front"},
                        }
                    ]
                },
                "direct": {"sequence": [{"action": "script.unlock"}]},
                "by_area": {
                    "sequence": [
                        {
                            "if": [{"condition": "sun", "after": "sunset"}],
                            "then": [
                                {
                                    "action": "lock.unlock",
                                    "target": {"area_id": "hall"},
                                }
                            ],
                        }
                    ]
                },
                "calls_lights": {"sequence": [{"action": "script.lights"}]},
                "loops": {"sequence": [{"action": "script.loops"}]},
                "applies": {
                    "sequence": [
                        {
                            "action": "scene.apply",
                            "data": {"entities": {"lock.front": "unlocked"}},
                        }
                    ]
                },
                "indirect": {
                    "sequence": [
                        {
                            "action": "script.turn_on",
                            "target": {"entity_id": "script.unlock"},
                        }
                    ]
                },
            }
        },
    )
    assert await async_setup_component(
        hass,
        "scene",
        {
            "scene": [
                {"name": "evening", "entities": {"light.hall": "on"}},
                {"name": "open up", "entities": {"lock.front": "unlocked"}},
            ]
        },
    )
    await hass.async_block_till_done()
    for name in (
        "lights",
        "unlock",
        "indirect",
        "direct",
        "by_area",
        "calls_lights",
        "loops",
        "applies",
    ):
        expose(hass, f"script.{name}")
    for name in ("evening", "open_up"):
        expose(hass, f"scene.{name}")
    checker = PolicyChecker(hass, Policy())
    checker.check_actions(
        [
            call("script.lights"),
            call("script.calls_lights"),
            call("script.loops"),
            call("script.turn_on", "script.lights"),
            call("scene.turn_on", "scene.evening"),
            {"scene": "scene.evening"},
        ]
    )
    for step in (
        call("script.unlock"),
        call("script.direct"),
        call("script.by_area"),
        call("script.applies"),
        call("script.turn_on", "script.indirect"),
        call("scene.turn_on", "scene.open_up"),
        {"scene": "scene.open_up"},
        {"scene": "light.hall"},
        call("script.lights", target="lock.front"),
        call("script.lights", targets=["switch.x", "Alarm_Control_Panel.home"]),
    ):
        with pytest.raises(PolicyError):
            checker.check_actions([step])


@pytest.mark.parametrize(
    "step",
    [
        "text",
        {},
        {"delay": 1, "enabled": "{{ true }}"},
        {"delay": 1, "data": {}},
        {"repeat": []},
        {"repeat": {"count": 2, "while": [], "sequence": [{"delay": 1}]}},
        {"repeat": {"for_each": [], "sequence": [{"delay": 1}]}},
        {"choose": [{"conditions": [], "sequence": [], "other": 1}]},
        {"action": "nodot"},
        {"action": "light.turn_on", "data": []},
        {"action": "homeassistant.turn_on"},
        {"action": "script.anything", "target": {"entity_id": "light.hall"}},
        {"action": "light.turn_on", "target": {"entity_id": []}},
        {"action": "light.turn_on", "target": {"entity_id": [1]}},
        {
            "action": "media_player.play_media",
            "target": {"entity_id": "media_player.tv"},
            "data": {"media_content_id": "media-source://camera/camera.door"},
        },
        {
            "condition": "and",
            "enabled": "{{ true }}",
            "conditions": [{"condition": "sun", "after": "sunset"}],
        },
    ],
)
def test_malformed_actions(hass: HomeAssistant, step: Any) -> None:
    """Shapes that are not understood are refused."""
    hass.states.async_set("media_player.tv", "idle")
    expose(hass, "media_player.tv")
    with pytest.raises(PolicyError):
        PolicyChecker(hass, Policy()).check_actions([step])


def test_too_much(hass: HomeAssistant) -> None:
    """Depth and number of steps are bounded."""
    nested: dict[str, Any] = {"delay": 1}
    deep: dict[str, Any] = {"condition": "sun", "after": "sunset"}
    for _ in range(12):
        nested = {"sequence": [nested]}
        deep = {"condition": "and", "conditions": [deep]}
    checker = PolicyChecker(hass, Policy())
    with pytest.raises(PolicyError, match="deeply"):
        checker.check_actions([nested])
    with pytest.raises(PolicyError, match="deeply"):
        checker.check_conditions([deep])
    with pytest.raises(PolicyError, match="Too many"):
        checker.check_actions([{"delay": 1}] * 101)


def test_script_with_a_lock_device(hass: HomeAssistant) -> None:
    """A device action on a lock inside a script is found."""
    sequence = [{"device_id": "x", "domain": "lock", "type": "unlock"}]
    entity = SimpleNamespace(
        script=SimpleNamespace(sequence=sequence), referenced_entities=[]
    )
    hass.data["script"] = SimpleNamespace(get_entity=lambda entity_id: entity)
    hass.states.async_set("script.door", "off")
    expose(hass, "script.door")
    with pytest.raises(PolicyError, match="lock device"):
        PolicyChecker(hass, Policy()).check_actions([call("script.door")])


def test_script_that_cannot_be_read(hass: HomeAssistant) -> None:
    """Without its sequence, and with unreadable data, a script is taken as named."""
    hass.states.async_set("script.ghost", "off")
    expose(hass, "script.ghost")
    PolicyChecker(hass, Policy()).check_actions([call("script.ghost")])
    entity = SimpleNamespace(
        script=SimpleNamespace(sequence=[{"action": "scene.apply", "data": "x"}]),
        referenced_entities=[],
    )
    hass.data["script"] = SimpleNamespace(get_entity=lambda entity_id: entity)
    PolicyChecker(hass, Policy()).check_actions([call("script.ghost")])


async def test_trusted_script(hass: HomeAssistant) -> None:
    """Only the trusted script itself is taken on trust."""
    assert await async_setup_component(
        hass,
        "script",
        {
            "script": {
                "clean": {"sequence": [{"action": "script.relax_alarm"}]},
                "relax_alarm": {
                    "sequence": [
                        {
                            "action": "switch.turn_off",
                            "target": {"entity_id": "switch.alarm"},
                        }
                    ]
                },
                "outer": {"sequence": [{"action": "script.clean"}]},
            }
        },
    )
    await hass.async_block_till_done()
    hass.states.async_set("switch.alarm", "on")
    for name in ("clean", "relax_alarm", "outer"):
        expose(hass, f"script.{name}")
    excluded = frozenset({"switch.alarm", "script.relax_alarm"})
    with pytest.raises(PolicyError, match="excluded"):
        PolicyChecker(hass, Policy(excluded_entities=excluded)).check_actions(
            [call("script.clean")]
        )
    trusted = Policy(
        excluded_entities=excluded, trusted_scripts=frozenset({"script.clean"})
    )
    checker = PolicyChecker(hass, trusted)
    checker.check_actions([call("script.clean"), call("script.outer")])
    refused = [
        call("script.relax_alarm"),
        call("switch.turn_off", "switch.alarm"),
        call("script.clean", rooms=["switch.alarm"]),
    ]
    for step in refused:
        with pytest.raises(PolicyError):
            checker.check_actions([step])
    for bounded in (
        Policy(
            excluded_entities=frozenset({"script.clean"}),
            trusted_scripts=frozenset({"script.clean"}),
        ),
    ):
        with pytest.raises(PolicyError, match="excluded"):
            PolicyChecker(hass, bounded).check_actions([call("script.clean")])
    expose(hass, "script.clean", False)
    with pytest.raises(PolicyError, match="not exposed"):
        PolicyChecker(hass, trusted).check_actions([call("script.clean")])
