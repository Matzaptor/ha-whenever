"""The tool class and the entity search, shared by the agent and the AI steps."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
import json
from typing import Any, override

import probatio

from homeassistant.components.homeassistant import async_should_expose
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.helpers.llm import (
    LLMContext,
    Tool,
    ToolAnnotations,
    ToolInput,
    ToolResult,
)
from homeassistant.helpers.service import async_get_cached_service_description

from .const import ASSISTANT, DOMAIN
from .policy import ALWAYS_WATCHABLE_DOMAINS, DENIED_DOMAINS, Policy

_MAX_RESULTS = 40
_STRUCTURED = ("triggers", "conditions", "actions", "recurrence")

READ = ToolAnnotations(read_only=True, open_world=False)
WRITE = ToolAnnotations(open_world=False)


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


class WheneverTool(Tool):
    """A tool that returns its errors, so that the model can correct them."""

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
        """Initialize the tool."""
        self.name = name
        self.title = title
        self.description = description
        self.parameters = parameters
        self.annotations = annotations
        self._run = run

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Run the tool."""
        try:
            args = self.parameters(_decode(tool_input.tool_args))
            return ToolResult(data=await self._run(hass, args, llm_context))
        except (HomeAssistantError, ValueError, probatio.Invalid) as err:
            return ToolResult(data={"error": str(err)}, error=True)


FIND_SCHEMA = probatio.Schema(
    {probatio.Optional("query"): str, probatio.Optional("domain"): str}
)


def _aliases(hass: HomeAssistant, entry: er.RegistryEntry | None) -> list[str]:
    if entry is None:
        return []
    return [alias for alias in entry.aliases if isinstance(alias, str)]


def _script_fields(hass: HomeAssistant, entity_id: str) -> dict[str, Any]:
    """Return what a script does and takes, to call it correctly."""
    entry = er.async_get(hass).async_get(entity_id)
    name = entry.unique_id if entry else entity_id.split(".", 1)[1]
    description = async_get_cached_service_description(hass, "script", name) or {}
    result: dict[str, Any] = {}
    if text := description.get("description"):
        result["description"] = text
    if fields := description.get("fields"):
        result["fields"] = {
            key: {k: v for k, v in field.items() if k in ("description", "required")}
            for key, field in fields.items()
        }
    return result


def find_entities(
    hass: HomeAssistant,
    policy: Policy,
    args: dict[str, Any],
    user_id: str | None,
) -> dict[str, Any]:
    """Search the entities a model may name, by name, area or domain."""
    words = str(args.get("query", "")).casefold().split()
    domain = args.get("domain")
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
        if not policy.reaches(entity_id):
            item["excluded"] = True
        elif exposed:
            item["state"] = state.state
            if device_class := state.attributes.get("device_class"):
                item["device_class"] = device_class
            if state.domain == "script":
                item |= _script_fields(hass, entity_id)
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
