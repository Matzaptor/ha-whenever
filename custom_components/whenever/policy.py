"""What a request is allowed to watch and to do.

The settings bound what every request may name: everything, or an allow list,
less the excluded entities. Who wrote the request only narrows that. The agent
is a language model, so it stays within what is exposed to Assist and within
allow lists of actions; a user writes as freely as in an automation.

The checks run on the raw, JSON-compatible configuration, before Home Assistant
turns strings into templates, and they run again before every execution, so that
revoking the exposure of an entity also stops the requests that already use it.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
import re
from typing import Any

from homeassistant.components.cover import CoverDeviceClass
from homeassistant.components.homeassistant import async_should_expose
from homeassistant.components.homeassistant.scene import entities_in_scene
from homeassistant.components.script import DOMAIN as SCRIPT_DOMAIN, entities_in_script
from homeassistant.core import HomeAssistant, split_entity_id, valid_entity_id
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv, entity_registry as er

from .const import AI_ACTION, ASSISTANT, MAX_ACTION_STEPS, MAX_DEPTH, MAX_REPEAT

# Kept from the agent while the protections for unattended runs are on.
DENIED_DOMAINS = frozenset({"alarm_control_panel", "lock"})
# Readable by triggers and conditions even when not exposed.
ALWAYS_WATCHABLE_DOMAINS = frozenset({"person", "sun", "zone"})

OPENING_DEVICE_CLASSES = frozenset(
    {
        CoverDeviceClass.DOOR,
        CoverDeviceClass.GARAGE,
        CoverDeviceClass.GATE,
        CoverDeviceClass.WINDOW,
    }
)
_OPENING_SERVICES = frozenset(
    {
        "open_cover",
        "open_cover_tilt",
        "set_cover_position",
        "set_cover_tilt_position",
        "toggle",
        "toggle_cover_tilt",
        "turn_on",
    }
)

_ON_OFF = frozenset({"turn_on", "turn_off", "toggle"})
_SELECT = frozenset(
    {"select_option", "select_next", "select_previous", "select_first", "select_last"}
)

# Services that act only on the entities named in their target.
CONTROL_SERVICES: dict[str, frozenset[str]] = {
    # Locks and alarm panels only without the protections, see DENIED_DOMAINS.
    "alarm_control_panel": frozenset(
        {
            "alarm_arm_away",
            "alarm_arm_custom_bypass",
            "alarm_arm_home",
            "alarm_arm_night",
            "alarm_arm_vacation",
            "alarm_disarm",
            "alarm_trigger",
        }
    ),
    "lock": frozenset({"lock", "open", "unlock"}),
    "button": frozenset({"press"}),
    "climate": _ON_OFF
    | {
        "set_temperature",
        "set_hvac_mode",
        "set_preset_mode",
        "set_fan_mode",
        "set_humidity",
        "set_swing_mode",
    },
    "counter": frozenset({"increment", "decrement", "reset"}),
    "cover": frozenset(
        {
            "open_cover",
            "close_cover",
            "stop_cover",
            "toggle",
            "set_cover_position",
            "open_cover_tilt",
            "close_cover_tilt",
            "stop_cover_tilt",
            "set_cover_tilt_position",
            "toggle_cover_tilt",
        }
    ),
    "fan": _ON_OFF
    | {"set_percentage", "set_preset_mode", "oscillate", "set_direction"},
    "humidifier": _ON_OFF | {"set_humidity", "set_mode"},
    "input_boolean": _ON_OFF,
    "input_button": frozenset({"press"}),
    "input_datetime": frozenset({"set_datetime"}),
    "input_number": frozenset({"set_value", "increment", "decrement"}),
    "input_select": _SELECT,
    "input_text": frozenset({"set_value"}),
    "lawn_mower": frozenset({"start_mowing", "pause", "dock"}),
    "light": _ON_OFF,
    "media_player": _ON_OFF
    | {
        "media_play",
        "media_pause",
        "media_stop",
        "media_play_pause",
        "media_next_track",
        "media_previous_track",
        "volume_set",
        "volume_up",
        "volume_down",
        "volume_mute",
        "select_source",
        "shuffle_set",
        "repeat_set",
        "play_media",
    },
    "number": frozenset({"set_value"}),
    "scene": frozenset({"turn_on"}),
    "script": _ON_OFF,
    "select": _SELECT,
    "switch": _ON_OFF,
    "text": frozenset({"set_value"}),
    "timer": frozenset({"start", "pause", "cancel", "finish"}),
    "todo": frozenset({"add_item", "update_item", "remove_item"}),
    "vacuum": frozenset(
        {
            "start",
            "pause",
            "stop",
            "return_to_base",
            "locate",
            "set_fan_speed",
            "clean_spot",
        }
    ),
    "water_heater": frozenset(
        {"turn_on", "turn_off", "set_temperature", "set_operation_mode"}
    ),
}
# Domains the generic homeassistant.turn_on, turn_off and toggle may target.
_GENERIC_DOMAINS = frozenset(
    {
        "climate",
        "fan",
        "humidifier",
        "input_boolean",
        "light",
        "media_player",
        "scene",
        "script",
        "switch",
    }
)
_SCRIPT_ADMIN_SERVICES = frozenset({"reload", *_ON_OFF})

_TARGET_KEYS = frozenset(
    {"entity_id", "device_id", "area_id", "label_id", "floor_id", "target"}
)
# Companion app messages that are commands to the phone, not notifications.
_COMMAND_MESSAGES = ("command_", "request_location_update", "remove_channel")

_COMMON_KEYS = frozenset({"alias", "enabled", "continue_on_error"})
_ACTION_KEYS: dict[str, frozenset[str]] = {
    "action": frozenset({"action", "target", "data"}),
    "choose": frozenset({"choose", "default"}),
    "condition": frozenset(),  # checked as a condition
    "delay": frozenset({"delay"}),
    "if": frozenset({"if", "then", "else"}),
    "parallel": frozenset({"parallel"}),
    "repeat": frozenset({"repeat"}),
    "scene": frozenset({"scene"}),
    "sequence": frozenset({"sequence"}),
    "stop": frozenset({"stop", "error"}),
    "wait_for_trigger": frozenset(
        {"wait_for_trigger", "timeout", "continue_on_timeout"}
    ),
}

_RESTRICTED_TRIGGERS = frozenset(
    {
        "calendar",
        "event",
        "homeassistant",
        "numeric_state",
        "state",
        "sun",
        "tag",
        "time",
        "time_pattern",
        "zone",
    }
)
# These open a way in from outside, or change how the agent hears commands.
_DENIED_TRIGGERS = frozenset({"conversation", "webhook"})
_RESTRICTED_CONDITIONS = frozenset(
    {
        "and",
        "not",
        "numeric_state",
        "or",
        "state",
        "sun",
        "time",
        "trigger",
        "zone",
    }
)
# Events that carry what any entity or action does.
_DENIED_EVENTS = frozenset({"*", "call_service", "state_changed", "state_reported"})

_TEMPLATE = re.compile(r"\{\{|\{%|\{#")


class PolicyError(HomeAssistantError):
    """A request asks for something it is not allowed to do."""


@dataclass(frozen=True, slots=True)
class Policy:
    """The options that bound what requests may do."""

    # Empty means everything.
    allowed_entities: frozenset[str] = frozenset()
    excluded_entities: frozenset[str] = frozenset()
    protect_unattended: bool = True
    extra_actions: frozenset[str] = frozenset()
    trusted_scripts: frozenset[str] = frozenset()
    allow_openings: bool = False
    watch_any: bool = False

    def reaches(self, entity_id: str) -> bool:
        """Return whether a request may name an entity, whoever writes it."""
        if entity_id in self.excluded_entities:
            return False
        return (
            not self.allowed_entities
            or entity_id in self.allowed_entities
            or split_entity_id(entity_id)[0] in ALWAYS_WATCHABLE_DOMAINS
        )


async def async_is_admin(hass: HomeAssistant, user_id: str | None) -> bool:
    """Return whether a user is an administrator."""
    if user_id is None:
        return False
    user = await hass.auth.async_get_user(user_id)
    return user is not None and user.is_admin


def _strings(value: Any) -> Iterator[str]:
    """Yield every string in a configuration, keys excluded."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def _mappings(value: Any) -> Iterator[Mapping[str, Any]]:
    """Yield every object of a configuration."""
    if isinstance(value, Mapping):
        yield value
        for item in value.values():
            yield from _mappings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _mappings(item)


def _reject_templates(value: Any, where: str) -> None:
    if isinstance(value, Mapping):
        for key, item in value.items():
            if "template" in str(key) or _TEMPLATE.search(str(key)):
                raise PolicyError(f"Templates are not allowed in {where}: {key}")
            _reject_templates(item, where)
    elif isinstance(value, list):
        for item in value:
            _reject_templates(item, where)
    elif isinstance(value, str) and _TEMPLATE.search(value):
        raise PolicyError(f"Templates are not allowed in {where}")


def _as_list(value: Any, what: str) -> list[Any]:
    if isinstance(value, Mapping):
        return [value]
    if not isinstance(value, list) or not value:
        raise PolicyError(f"{what} must be a non-empty list")
    return value


def _entity_list(value: Any, what: str) -> list[str]:
    """Return explicit entity ids: no registry ids, wildcards or name lists."""
    items = [value] if isinstance(value, str) else value
    if not isinstance(items, list) or not items:
        raise PolicyError(f"{what} needs at least one entity_id")
    for item in items:
        if not isinstance(item, str) or not valid_entity_id(item):
            raise PolicyError(
                f"{what}: '{item}' is not an entity_id. Give each entity_id "
                "separately, as returned by the find tool"
            )
    return items


class PolicyChecker:
    """Check the triggers, conditions and actions of one request."""

    def __init__(
        self,
        hass: HomeAssistant,
        policy: Policy,
        *,
        saving: bool = False,
        by_user: bool = False,
        is_admin: bool = False,
    ) -> None:
        """Check a request, written by the agent unless 'by_user'.

        'saving' adds the checks on what is written.
        """
        self._hass = hass
        self._policy = policy
        self._saving = saving
        self._by_user = by_user
        # Choosing any trigger takes an administrator, as writing automations does.
        self._any_kind = by_user and is_admin
        # The rules stricter than what the assistant can do live.
        self._protected = not by_user and policy.protect_unattended
        self._steps = 0

    # Entities

    def _exists(self, entity_id: str) -> None:
        if (
            self._hass.states.get(entity_id) is None
            and er.async_get(self._hass).async_get(entity_id) is None
        ):
            raise PolicyError(
                f"Entity {entity_id} does not exist. Use the find tool to get "
                "the right entity_id"
            )

    def _exposed(self, entity_id: str) -> None:
        if self._by_user:
            return
        if not async_should_expose(self._hass, ASSISTANT, entity_id):
            raise PolicyError(f"Entity {entity_id} is not exposed to the assistant")

    def _reachable(self, entity_id: str) -> None:
        if entity_id in self._policy.excluded_entities:
            raise PolicyError(f"Entity {entity_id} is excluded by the settings")
        if not self._policy.reaches(entity_id):
            raise PolicyError(
                f"Entity {entity_id} is not among those the settings allow"
            )

    def _check_controllable(
        self, entity_id: str, service: str, seen: set[str] | None = None
    ) -> None:
        """Check that acting on an entity, and on what it contains, is allowed."""
        seen = set() if seen is None else seen
        if entity_id in seen:
            return
        seen.add(entity_id)
        domain = split_entity_id(entity_id)[0]
        if self._protected and domain in DENIED_DOMAINS:
            raise PolicyError(f"Requests can never act on {domain} entities")
        # What is inside a script or group only has to avoid the excluded ones.
        if entity_id in self._policy.excluded_entities:
            raise PolicyError(f"Entity {entity_id} is excluded by the settings")
        state = self._hass.states.get(entity_id)
        if (
            domain == "cover"
            and self._protected
            and not self._policy.allow_openings
            and service in _OPENING_SERVICES
            and state is not None
            and state.attributes.get("device_class") in OPENING_DEVICE_CLASSES
        ):
            raise PolicyError(
                f"Opening doors, gates, garages and windows is disabled ({entity_id})"
            )
        # An administrator vouches for what a trusted script does.
        if entity_id in self._policy.trusted_scripts:
            return
        # Groups, scripts and scenes are only as safe as what is inside them.
        members: list[str] = []
        if domain == "script":
            members = [
                *entities_in_script(self._hass, entity_id),
                *self._called_by_script(entity_id),
            ]
        elif domain == "scene":
            members = entities_in_scene(self._hass, entity_id)
        if state is not None:
            group = state.attributes.get("entity_id")
            if isinstance(group, (list, tuple)):
                members = [*members, *group]
        for member in members:
            self._check_controllable(member, service, seen)

    def _called_by_script(self, entity_id: str) -> list[str]:
        """Return what a script reaches without naming it as a target.

        referenced_entities does not see "action: script.name", the entities of
        scene.apply, nor the domain of an action without an entity.
        """
        component = self._hass.data.get(SCRIPT_DOMAIN)
        entity = component.get_entity(entity_id) if component else None
        script = getattr(entity, "script", None)
        if script is None:
            return []
        members: list[str] = []
        for step in _mappings(script.sequence):
            denied = DENIED_DOMAINS if self._protected else frozenset[str]()
            if "device_id" in step and step.get("domain") in denied:
                raise PolicyError(f"{entity_id} acts on a {step['domain']} device")
            action = step.get("action")
            if not isinstance(action, str) or "." not in action:
                continue
            domain, name = action.split(".", 1)
            if domain in denied:
                raise PolicyError(f"{entity_id} uses {action}, never allowed")
            if domain == "script" and name not in _SCRIPT_ADMIN_SERVICES:
                members.append(action)
            elif action in ("scene.apply", "scene.create"):
                entities = step.get("data", {})
                if isinstance(entities, Mapping):
                    members.extend(map(str, entities.get("entities", {})))
        return members

    def _check_target(self, entity_id: str, service: str) -> None:
        self._exists(entity_id)
        self._exposed(entity_id)
        self._reachable(entity_id)
        self._check_controllable(entity_id, service)

    def _check_watched(self, config: Any) -> None:
        """Check every entity that a trigger or condition can read."""
        if isinstance(config, Mapping):
            for key, value in config.items():
                if key in ("entity_id", "zone") and value is not None:
                    for entity_id in _entity_list(value, str(key)):
                        self._exists(entity_id)
                        self._reachable(entity_id)
                else:
                    self._check_watched(value)
        elif isinstance(config, list):
            for item in config:
                self._check_watched(item)
        if self._policy.watch_any:
            return
        # Entity ids also hide in values: numeric_state limits, times, states.
        registry = er.async_get(self._hass)
        for text in _strings(config):
            if registry.entities.get_entry(text) is not None:
                raise PolicyError("Use entity_id, not the entity registry id")
            for part in text.split(","):
                candidate = part.strip().lower()
                if not valid_entity_id(candidate) or (
                    self._hass.states.get(candidate) is None
                    and registry.async_get(candidate) is None
                ):
                    continue
                self._reachable(candidate)
                if split_entity_id(candidate)[0] not in ALWAYS_WATCHABLE_DOMAINS:
                    self._exposed(candidate)

    def _check_new_style_target(self, config: Mapping[str, Any], what: str) -> None:
        target = config.get("target")
        if not isinstance(target, Mapping) or set(target) != {"entity_id"}:
            raise PolicyError(f"{what}: target must list entity_id only")

    # Triggers and conditions

    def check_triggers(self, triggers: Any) -> None:
        """Check a list of triggers."""
        for trigger in _as_list(triggers, "triggers"):
            if not isinstance(trigger, Mapping) or not isinstance(
                kind := trigger.get("trigger"), str
            ):
                raise PolicyError("Each trigger needs a 'trigger' key with its type")
            if "platform" in trigger or "triggers" in trigger:
                raise PolicyError("Use only the 'trigger' key to give the type")
            if kind in _DENIED_TRIGGERS and not self._any_kind:
                raise PolicyError(f"The {kind} trigger is not allowed")
            if not self._policy.watch_any:
                _reject_templates(trigger, "triggers")
                if "." in kind:
                    self._check_new_style_target(trigger, kind)
                elif kind not in _RESTRICTED_TRIGGERS and not self._any_kind:
                    raise PolicyError(f"The {kind} trigger is disabled by the settings")
                if kind == "event" and not self._any_kind:
                    events = trigger.get("event_type")
                    events = events if isinstance(events, list) else [events]
                    if any(
                        not isinstance(event, str) or event in _DENIED_EVENTS
                        for event in events
                    ):
                        raise PolicyError("This event type is disabled by the settings")
            self._check_watched(trigger)

    def check_conditions(self, conditions: Any, depth: int = 0) -> None:
        """Check a list of conditions."""
        if depth > MAX_DEPTH:
            raise PolicyError("Conditions are nested too deeply")
        for condition in _as_list(conditions, "conditions"):
            if not isinstance(condition, Mapping) or not isinstance(
                kind := condition.get("condition"), str
            ):
                raise PolicyError("Each condition needs a 'condition' key")
            if kind in ("and", "or", "not"):
                if set(condition) - {"condition", "conditions", "alias", "enabled"}:
                    raise PolicyError(f"Unexpected keys in the {kind} condition")
                _reject_templates(condition.get("enabled"), "conditions")
                self.check_conditions(condition.get("conditions"), depth + 1)
                continue
            if not self._policy.watch_any:
                _reject_templates(condition, "conditions")
                if "." in kind:
                    self._check_new_style_target(condition, kind)
                elif kind not in _RESTRICTED_CONDITIONS and not self._any_kind:
                    raise PolicyError(
                        f"The {kind} condition is disabled by the settings"
                    )
            self._check_watched(condition)

    # Actions

    def check_actions(self, actions: Any) -> None:
        """Check a list of actions."""
        self._steps = 0
        self._check_sequence(actions, 0, 1)

    def _check_sequence(self, actions: Any, depth: int, times: int) -> None:
        if depth > MAX_DEPTH:
            raise PolicyError("Actions are nested too deeply")
        for step in _as_list(actions, "actions"):
            self._check_step(step, depth, times)

    def _check_step(self, step: Any, depth: int, times: int) -> None:
        if not isinstance(step, Mapping):
            raise PolicyError("Each action must be an object")
        self._steps += times
        if self._steps > MAX_ACTION_STEPS:
            raise PolicyError("Too many action steps")
        keys = set(step) - _COMMON_KEYS
        kinds = [kind for kind in _ACTION_KEYS if kind in keys]
        if len(kinds) != 1:
            raise PolicyError(
                f"Action not allowed: {sorted(keys)}. Allowed: "
                f"{', '.join(sorted(_ACTION_KEYS))}"
            )
        kind = kinds[0]
        if not isinstance(step.get("enabled", True), bool):
            raise PolicyError("'enabled' must be true or false")
        if kind == "condition":
            self.check_conditions([step], depth + 1)
            return
        if extra := keys - _ACTION_KEYS[kind]:
            raise PolicyError(f"Keys not allowed in a {kind} action: {sorted(extra)}")
        _reject_templates(
            {k: v for k, v in step.items() if k in ("alias", "stop", "delay")},
            "actions",
        )
        # Home Assistant swallows it: the run would count as a success. A request
        # already stored keeps running.
        if kind == "stop" and self._saving and step.get("error", False) is not False:
            raise PolicyError("'stop' cannot have 'error': nothing would report it")
        depth += 1
        match kind:
            case "action":
                self._check_call(step)
            case "scene":
                _reject_templates(step["scene"], "actions")
                for entity_id in _entity_list(step["scene"], "scene"):
                    if split_entity_id(entity_id)[0] != "scene":
                        raise PolicyError("'scene' needs a scene entity")
                    self._check_target(entity_id, "turn_on")
            case "choose":
                for choice in _as_list(step["choose"], "choose"):
                    if not isinstance(choice, Mapping) or set(choice) - {
                        "alias",
                        "conditions",
                        "sequence",
                    }:
                        raise PolicyError("A choice has 'conditions' and 'sequence'")
                    self.check_conditions(choice.get("conditions"), depth)
                    self._check_sequence(choice.get("sequence"), depth, times)
                if "default" in step:
                    self._check_sequence(step["default"], depth, times)
            case "if":
                self.check_conditions(step["if"], depth)
                self._check_sequence(step.get("then"), depth, times)
                if "else" in step:
                    self._check_sequence(step["else"], depth, times)
            case "parallel":
                for branch in _as_list(step["parallel"], "parallel"):
                    if isinstance(branch, Mapping) and "sequence" in branch:
                        self._check_step(branch, depth, times)
                    else:
                        self._check_sequence([branch], depth, times)
            case "sequence":
                self._check_sequence(step["sequence"], depth, times)
            case "repeat":
                self._check_repeat(step["repeat"], depth, times)
            case "wait_for_trigger":
                self.check_triggers(step["wait_for_trigger"])
                _reject_templates(step.get("timeout"), "actions")

    def _check_repeat(self, repeat: Any, depth: int, times: int) -> None:
        if not isinstance(repeat, Mapping):
            raise PolicyError("'repeat' must be an object")
        modes = [m for m in ("count", "for_each", "while", "until") if m in repeat]
        if len(modes) != 1 or set(repeat) - {modes[0], "sequence"}:
            raise PolicyError("'repeat' needs one of count, for_each, while, until")
        sequence = _as_list(repeat.get("sequence"), "repeat sequence")
        match modes[0]:
            case "count":
                count = repeat["count"]
                if not isinstance(count, int) or not 0 < count <= MAX_REPEAT:
                    raise PolicyError(f"repeat count must be 1 to {MAX_REPEAT}")
                times *= count
            case "for_each":
                items = repeat["for_each"]
                if not isinstance(items, list) or not 0 < len(items) <= MAX_REPEAT:
                    raise PolicyError(f"for_each needs a list of 1 to {MAX_REPEAT}")
                _reject_templates(items, "actions")
                times *= len(items)
            case mode:
                self.check_conditions(repeat[mode], depth)
                # A loop without a pause would spin and flood the house.
                if not any(_is_pause(step) for step in sequence):
                    raise PolicyError(
                        f"A repeat {mode} loop needs a delay of at least a second"
                    )
        self._check_sequence(sequence, depth, times)

    def _check_call(self, step: Mapping[str, Any]) -> None:
        action = step["action"]
        data = step.get("data", {})
        target = step.get("target", {})
        _reject_templates({"action": action, "data": data, "target": target}, "actions")
        if not isinstance(action, str) or "." not in action:
            raise PolicyError("'action' must be written as domain.name")
        if not isinstance(data, Mapping) or not isinstance(target, Mapping):
            raise PolicyError("'data' and 'target' must be objects")
        # The instructions are text for a model, which gets its own checked tools.
        if action == AI_ACTION:
            text = data.get("instructions")
            if (
                target
                or set(data) != {"instructions"}
                or not isinstance(text, str)
                or not text.strip()
            ):
                raise PolicyError(f"{action} takes only data.instructions")
            return
        if target and set(target) != {"entity_id"}:
            raise PolicyError(
                "Target single entities with target.entity_id: areas, devices and "
                "labels are not allowed"
            )
        if in_data := _TARGET_KEYS & set(data):
            raise PolicyError(f"Move {sorted(in_data)} from data to target.entity_id")
        entities = _entity_list(target["entity_id"], action) if target else list[str]()
        domain, service = action.split(".", 1)

        if self._protected and domain in DENIED_DOMAINS:
            raise PolicyError(f"Requests can never use {domain} actions")
        if not _is_message(domain, action):
            self._check_data(data)
        if self._by_user:
            self._check_any_call(action, entities, data)
        elif action in self._policy.extra_actions:
            for entity_id in entities:
                self._check_target(entity_id, service)
        elif domain == "notify":
            self._check_notify(service, entities, data)
        elif action == "persistent_notification.create":
            self._check_message(data, {"message", "title", "notification_id"})
            if entities:
                raise PolicyError(f"{action} takes no target")
        elif action == "assist_satellite.announce":
            self._check_message(data, {"message", "preannounce"})
            self._check_speakers(entities, "assist_satellite", action)
        elif domain == "homeassistant" and service in _ON_OFF:
            if not entities:
                raise PolicyError(f"{action} needs target.entity_id")
            for entity_id in entities:
                if split_entity_id(entity_id)[0] not in _GENERIC_DOMAINS:
                    raise PolicyError(f"Use the action of the domain of {entity_id}")
                self._check_target(entity_id, service)
        elif domain == "script" and service not in _SCRIPT_ADMIN_SERVICES:
            # script.<name> runs that script and takes its fields as data.
            if entities:
                raise PolicyError(f"{action} takes no target")
            self._check_target(action, "turn_on")
        elif service in CONTROL_SERVICES.get(domain, ()):
            if not entities:
                raise PolicyError(f"{action} needs target.entity_id")
            for entity_id in entities:
                if split_entity_id(entity_id)[0] != domain:
                    raise PolicyError(f"{action} cannot target {entity_id}")
                self._check_target(entity_id, service)
            if any(
                value.startswith("media-source://camera") for value in _strings(data)
            ):
                raise PolicyError("Casting cameras is not allowed")
        else:
            raise PolicyError(f"The action {action} is not allowed")

    def _check_any_call(
        self, action: str, entities: list[str], data: Mapping[str, Any]
    ) -> None:
        """A user's action: any service, bounded by the entities it names."""
        domain, service = action.split(".", 1)
        if domain == "script" and service not in _SCRIPT_ADMIN_SERVICES:
            entities = [*entities, action]
        # The entities of a scene are keys, which _check_data does not read.
        if isinstance(states := data.get("entities"), Mapping):
            entities = [*entities, *map(str, states)]
        for entity_id in entities:
            self._check_target(entity_id, service)

    def _check_data(self, data: Mapping[str, Any]) -> None:
        """Refuse to hand a script or service something it must not touch."""
        for text in _strings(data):
            for part in text.split(","):
                candidate = part.strip().lower()
                if not valid_entity_id(candidate):
                    continue
                denied = split_entity_id(candidate)[0] in DENIED_DOMAINS
                # Under an allow list, only what is an entity can be outside it.
                unlisted = self._hass.states.get(
                    candidate
                ) is not None and not self._policy.reaches(candidate)
                if (
                    (self._protected and denied)
                    or candidate in self._policy.excluded_entities
                    or unlisted
                ):
                    raise PolicyError(f"{candidate} cannot be passed to an action")

    def _check_speakers(self, entities: list[str], domain: str, action: str) -> None:
        """Check targets that only receive a message, exposed or not."""
        if not entities:
            raise PolicyError(f"{action} needs target.entity_id")
        for entity_id in entities:
            if split_entity_id(entity_id)[0] != domain:
                raise PolicyError(f"{action} cannot target {entity_id}")
            self._exists(entity_id)
            self._reachable(entity_id)

    def _check_notify(
        self, service: str, entities: list[str], data: Mapping[str, Any]
    ) -> None:
        self._check_message(data, {"message", "title"})
        if service == "send_message":
            self._check_speakers(entities, "notify", "notify.send_message")
        elif entities:
            raise PolicyError(f"notify.{service} takes no target")

    def _check_message(self, data: Mapping[str, Any], allowed: set[str]) -> None:
        if extra := set(data) - allowed:
            raise PolicyError(
                f"Only {sorted(allowed)} can be sent, not {sorted(extra)}"
            )
        message = data.get("message")
        if not isinstance(message, str) or not message.strip():
            raise PolicyError("A message text is required")
        if message.strip().lower().startswith(_COMMAND_MESSAGES):
            raise PolicyError("Commands to the phone app are not allowed")


def _is_message(domain: str, action: str) -> bool:
    """Return whether an action only delivers a text."""
    return domain == "notify" or action in (
        "persistent_notification.create",
        "assist_satellite.announce",
    )


def _is_pause(step: Any) -> bool:
    if not isinstance(step, Mapping) or "delay" not in step:
        return False
    if step.get("enabled", True) is not True:
        return False
    try:
        return cv.positive_time_period(step["delay"]).total_seconds() >= 1
    except Exception:  # noqa: BLE001 - any invalid delay is not a pause
        return False
