"""Tools that let a conversation agent manage requests."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
import json
from typing import Any, override

import probatio

from homeassistant.components.homeassistant import async_should_expose
from homeassistant.components.llm import LLMTools
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.helpers.llm import (
    LLM_API_ASSIST,
    LLMContext,
    Tool,
    ToolAnnotations,
    ToolInput,
    ToolResult,
)
from homeassistant.util import dt as dt_util

from .const import ASSISTANT, CONF_EXCLUDED_ENTITIES, DOMAIN
from .engine import DEFINITION_KEYS, OPEN_STATES, Request
from .helpers import as_response, async_is_admin, get_manager
from .overlap import overlapping
from .policy import ALWAYS_WATCHABLE_DOMAINS, DENIED_DOMAINS

_MAX_RESULTS = 40

SYNTAX = """\
triggers, conditions and actions use the Home Assistant automation syntax, as JSON.
Every entity_id must come from whenever__find_entities: never guess one.
Triggers (any of them fires the request):
 {"trigger":"state","entity_id":"binary_sensor.door","to":"on","for":{"minutes":10}}
 {"trigger":"zone","entity_id":"person.anna","zone":"zone.home","event":"enter"}
 {"trigger":"numeric_state","entity_id":"sensor.temp","above":25}
 {"trigger":"time","at":"20:00:00"}
 {"trigger":"sun","event":"sunset","offset":"-00:30:00"}
"from" with "to" matches only a direct change, and devices pass through other states
(a robot goes cleaning, returning, docked). To know when something finished, prefer a
sensor that says it is running, from "on" to "off"; otherwise give only "to".
A trigger fires on a change, not because something is already so, and conditions are
checked only at that moment. For "once X is so, after 12:00" add
{"trigger":"time","at":"12:00:00"} next to the change to X, with X and the time as
conditions.
Conditions (all must be true):
 {"condition":"state","entity_id":"input_boolean.fed","state":"off"}
 {"condition":"not","conditions":[...]}, also "and", "or"
 {"condition":"time","after":"18:00:00","before":"23:00:00","weekday":["mon"]}
Actions (in order):
 {"action":"light.turn_on","target":{"entity_id":"light.hall"},"data":{"brightness_pct":50}}
 {"action":"notify.mobile_app_phone","data":{"message":"..."}}
 {"action":"assist_satellite.announce","target":{"entity_id":"assist_satellite.kitchen"},"data":{"message":"..."}}
 {"delay":{"minutes":5}}, plus if/then/else, choose, repeat, wait_for_trigger
No templates, no areas or devices as targets: list each entity_id."""

CREATE_DESCRIPTION = (
    "Save a request to do something later: when an event happens, at a date or "
    "time, or on a recurring schedule. It is kept across restarts and can be "
    "listed, paused and cancelled. Use it instead of a delayed command for "
    "anything that depends on an event, a date or a clock time, or repeats. "
    "If it is unclear when or what, ask the user before calling.\n"
    "When: give 'triggers', or 'at' for one date and time, or 'recurrence' with "
    "a time. recurrence is "
    '{"rrule":"FREQ=WEEKLY;BYDAY=MO,TU","time":"08:00","except_dates":[]}; '
    "with triggers it has no time and only limits the valid days, optionally "
    'with "after" and "before". '
    "max_runs defaults to 1, or unlimited with a recurrence; 0 means unlimited. "
    '"Remind me that..." needs a notification or announcement action.\n' + SYNTAX
)

_OVERLAP = (
    "Nothing was saved: these requests run at the same moment and act on the same "
    "thing as the new one. Tell the user and agree what to do before calling again: "
    "combine them (one call if the action takes a list, otherwise the actions in "
    "order, waiting for each to finish), keep both, or drop the new one. Never change "
    "a saved request without the user's yes. To keep both, call whenever__create "
    "again with keep_both true."
)

_DEFINITION_SCHEMA = {
    probatio.Optional("triggers"): [dict],
    probatio.Optional("conditions"): [dict],
    probatio.Optional("at", description="Local YYYY-MM-DDTHH:MM"): str,
    probatio.Optional("recurrence"): dict,
    probatio.Optional("max_runs"): int,
    probatio.Optional("not_before", description="Local YYYY-MM-DDTHH:MM"): str,
    probatio.Optional("expires", description="Local YYYY-MM-DDTHH:MM"): str,
    probatio.Optional("cooldown", description="Seconds between two runs"): int,
}
_SUMMARY = "What the request does, in the user's language"
_STRUCTURED = ("triggers", "conditions", "actions", "recurrence")


def _decode(args: dict[str, Any]) -> dict[str, Any]:
    """Accept the shapes small models often send instead of the right ones."""
    result = dict(args)
    for key in _STRUCTURED:
        value = result.get(key)
        if isinstance(value, str) and value.lstrip().startswith(("[", "{")):
            try:
                value = json.loads(value)
            except json.JSONDecodeError as err:
                raise ValueError(f"'{key}' is not valid JSON: {err}") from err
        if key != "recurrence" and isinstance(value, dict):
            value = [value]
        if value is not None:
            result[key] = value
    return result


class _WheneverTool(Tool):
    integration = DOMAIN

    def __init__(
        self,
        name: str,
        title: str,
        description: str,
        parameters: probatio.Schema,
        run: Callable[
            [HomeAssistant, dict[str, Any], LLMContext], Awaitable[dict[str, Any]]
        ],
        annotations: ToolAnnotations,
    ) -> None:
        self.name = f"{DOMAIN}__{name}"
        self.title = title
        self.description = description
        self.parameters = parameters
        self.annotations = annotations
        self._run = run

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Run the tool, returning errors so that the model can correct them."""
        try:
            args = self.parameters(_decode(tool_input.tool_args))
            return ToolResult(data=await self._run(hass, args, llm_context))
        except (HomeAssistantError, ValueError, probatio.Invalid) as err:
            return ToolResult(data={"error": str(err)}, error=True)


async def _caller(
    hass: HomeAssistant, llm_context: LLMContext
) -> tuple[str | None, bool]:
    user_id = llm_context.context.user_id if llm_context.context else None
    return user_id, await async_is_admin(hass, user_id)


class _OverlapError(Exception):
    def __init__(self, requests: list[Request]) -> None:
        super().__init__()
        self.requests = requests


async def _create(
    hass: HomeAssistant, args: dict[str, Any], llm_context: LLMContext
) -> dict[str, Any]:
    user_id, is_admin = await _caller(hass, llm_context)
    manager = get_manager(hass)

    def review(new: Request) -> None:
        if found := overlapping(new, manager.visible(user_id, is_admin)):
            raise _OverlapError(found)

    try:
        request = await manager.async_create(
            args, user_id, review=None if args.get("keep_both") else review
        )
    except _OverlapError as overlap:
        return {
            "not_saved": _OVERLAP,
            "overlapping": [as_response(other) for other in overlap.requests],
        }
    return {"saved": as_response(request)}


async def _update(
    hass: HomeAssistant, args: dict[str, Any], llm_context: LLMContext
) -> dict[str, Any]:
    user_id, is_admin = await _caller(hass, llm_context)
    changes = {k: v for k, v in args.items() if k in DEFINITION_KEYS}
    request = await get_manager(hass).async_update(
        args["request_id"], changes, user_id, is_admin
    )
    return {"saved": as_response(request)}


async def _list(
    hass: HomeAssistant, args: dict[str, Any], llm_context: LLMContext
) -> dict[str, Any]:
    user_id, is_admin = await _caller(hass, llm_context)
    return {
        "requests": [
            as_response(request)
            for request in get_manager(hass).visible(user_id, is_admin)
            if args.get("include_finished") or request.status in OPEN_STATES
        ]
    }


async def _manage(
    hass: HomeAssistant, args: dict[str, Any], llm_context: LLMContext
) -> dict[str, Any]:
    user_id, is_admin = await _caller(hass, llm_context)
    manager = get_manager(hass)
    request_id = args["request_id"]
    match args["operation"]:
        case "pause":
            request = await manager.async_pause(
                request_id, user_id, is_admin, args.get("until")
            )
        case "resume":
            request = await manager.async_resume(request_id, user_id, is_admin)
        case "skip_next":
            request = await manager.async_skip_next(request_id, user_id, is_admin)
        case _:
            request = await manager.async_cancel(request_id, user_id, is_admin)
    return {"request": as_response(request)}


def _aliases(hass: HomeAssistant, entry: er.RegistryEntry | None) -> list[str]:
    if entry is None:
        return []
    return [alias for alias in entry.aliases if isinstance(alias, str)]


async def _find(
    hass: HomeAssistant, args: dict[str, Any], llm_context: LLMContext
) -> dict[str, Any]:
    user_id, _ = await _caller(hass, llm_context)
    words = str(args.get("query", "")).casefold().split()
    domain = args.get("domain")
    excluded: list[str] = []
    for entry_ in hass.config_entries.async_entries(DOMAIN):
        excluded = entry_.options.get(CONF_EXCLUDED_ENTITIES, [])
    entities = er.async_get(hass)
    devices = dr.async_get(hass)
    areas = ar.async_get(hass)
    found: list[tuple[int, str, dict[str, Any]]] = []
    requester: str | None = None
    for state in hass.states.async_all():
        entity_id = state.entity_id
        if user_id and state.domain == "person":
            requester = (
                entity_id if state.attributes.get("user_id") == user_id else requester
            )
        if state.domain in DENIED_DOMAINS and not async_should_expose(
            hass, ASSISTANT, entity_id
        ):
            continue
        exposed = async_should_expose(hass, ASSISTANT, entity_id)
        # Speakers only receive messages, so they need no exposure.
        listed = exposed or state.domain in (
            *ALWAYS_WATCHABLE_DOMAINS,
            "assist_satellite",
            "notify",
        )
        if not listed or (domain and state.domain != domain):
            continue
        registry_entry = entities.async_get(entity_id)
        area_id = None
        if registry_entry:
            area_id = registry_entry.area_id
            if not area_id and registry_entry.device_id:
                device = devices.async_get(registry_entry.device_id)
                area_id = device.area_id if device else None
        area = areas.async_get_area(area_id) if area_id else None
        names = [state.name, *_aliases(hass, registry_entry)]
        text = " ".join(
            [entity_id, *names, area.name if area else "", state.domain]
        ).casefold()
        score = sum(word in text for word in words)
        if words and not score:
            continue
        item: dict[str, Any] = {"entity_id": entity_id, "name": state.name}
        if len(names) > 1:
            item["aliases"] = names[1:]
        if area:
            item["area"] = area.name
        if exposed:
            item["state"] = state.state
            if device_class := state.attributes.get("device_class"):
                item["device_class"] = device_class
        if entity_id in excluded:
            item["excluded"] = True
        found.append((-score, entity_id, item))
    found.sort(key=lambda match: match[:2])
    result: dict[str, Any] = {
        "entities": [item for _, _, item in found[:_MAX_RESULTS]],
        "notify_actions": sorted(
            f"notify.{name}"
            for name in hass.services.async_services_for_domain("notify")
            if name != "send_message"
        ),
    }
    if len(found) > _MAX_RESULTS:
        result["more"] = f"{len(found) - _MAX_RESULTS} more: narrow the search"
    if requester:
        result["person_of_the_user"] = requester
    return result


_READ = ToolAnnotations(read_only=True, open_world=False)
_WRITE = ToolAnnotations(open_world=False)

TOOLS = (
    _WheneverTool(
        "find_entities",
        "Find entities",
        "Get the entity_id values, people, zones and notification actions to use "
        "in a request. Search by words from the name or area, or by domain.",
        probatio.Schema(
            {probatio.Optional("query"): str, probatio.Optional("domain"): str}
        ),
        _find,
        _READ,
    ),
    _WheneverTool(
        "create",
        "Create request",
        CREATE_DESCRIPTION,
        probatio.Schema(
            {
                probatio.Required("summary", description=_SUMMARY): str,
                probatio.Required("actions"): [dict],
                probatio.Optional(
                    "keep_both",
                    description="Only after the user chose to keep overlapping requests",
                ): bool,
                **_DEFINITION_SCHEMA,
            }
        ),
        _create,
        _WRITE,
    ),
    _WheneverTool(
        "update",
        "Change request",
        "Change a saved request. Give only the fields to replace, with the same "
        "syntax as whenever__create; an empty value removes the field.",
        probatio.Schema(
            {
                probatio.Required("request_id"): str,
                probatio.Optional("summary", description=_SUMMARY): str,
                probatio.Optional("actions"): [dict],
                **_DEFINITION_SCHEMA,
            }
        ),
        _update,
        _WRITE,
    ),
    _WheneverTool(
        "list",
        "List requests",
        "List the saved requests with their ids, state and definition.",
        probatio.Schema({probatio.Optional("include_finished"): bool}),
        _list,
        _READ,
    ),
    _WheneverTool(
        "manage",
        "Pause, resume or cancel",
        "Pause (optionally until a local date and time), resume, skip the next "
        "run of, or cancel a saved request. Get the id from whenever__list.",
        probatio.Schema(
            {
                probatio.Required("request_id"): str,
                probatio.Required("operation"): probatio.In(
                    ["pause", "resume", "skip_next", "cancel"]
                ),
                probatio.Optional("until"): str,
            }
        ),
        _manage,
        _WRITE,
    ),
)


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: LLMContext, api_id: str
) -> LLMTools | None:
    """Return the tools for the Assist API, when the integration is set up."""
    if api_id != LLM_API_ASSIST or not hass.config_entries.async_loaded_entries(DOMAIN):
        return None
    prompt = (
        'For "when X happens, do Y", reminders and scheduled or recurring commands '
        f"use the {DOMAIN}__ tools. Today is "
        f"{dt_util.now().strftime('%A %Y-%m-%d')}."
    )
    if llm_context.device_id:
        satellites = [
            entry.entity_id
            for entry in er.async_entries_for_device(
                er.async_get(hass), llm_context.device_id
            )
            if entry.domain == "assist_satellite"
        ]
        if satellites:
            prompt += f" The user is speaking to {satellites[0]}."
    return LLMTools(tools=list(TOOLS), prompt=prompt)
