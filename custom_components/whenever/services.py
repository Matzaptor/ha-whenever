"""The integration actions, the same operations the LLM tools offer."""

from __future__ import annotations

from typing import Any

import probatio

from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv

from .const import DOMAIN
from .engine import DEFINITION_KEYS, OPEN_STATES
from .helpers import as_response, async_is_admin, get_manager

_LIST = probatio.All(cv.ensure_list, [dict])
_DEFINITION = {
    probatio.Optional("summary"): cv.string,
    probatio.Optional("triggers"): _LIST,
    probatio.Optional("conditions"): _LIST,
    probatio.Optional("actions"): _LIST,
    probatio.Optional("ai_condition"): probatio.Any(None, cv.string),
    probatio.Optional("at"): probatio.Any(None, cv.string),
    probatio.Optional("recurrence"): probatio.Any(None, dict),
    probatio.Optional("max_runs"): probatio.All(
        probatio.Coerce(int), probatio.Range(min=0)
    ),
    probatio.Optional("not_before"): probatio.Any(None, cv.string),
    probatio.Optional("expires"): probatio.Any(None, cv.string),
    probatio.Optional("cooldown"): probatio.All(
        probatio.Coerce(float), probatio.Range(min=0)
    ),
}
_ID = {probatio.Required("request_id"): cv.string}
_SCHEMAS = {
    "create": probatio.Schema(
        {
            **_DEFINITION,
            probatio.Required("summary"): cv.string,
            probatio.Required("actions"): _LIST,
        }
    ),
    "update": probatio.Schema({**_DEFINITION, **_ID}),
    "list": probatio.Schema(
        {probatio.Optional("include_finished", default=False): cv.boolean}
    ),
    "pause": probatio.Schema({**_ID, probatio.Optional("until"): cv.string}),
    "resume": probatio.Schema(_ID),
    "skip_next": probatio.Schema(_ID),
    "cancel": probatio.Schema(_ID),
}


async def _async_handle(call: ServiceCall) -> ServiceResponse:
    hass = call.hass
    user_id = call.context.user_id
    # A call without a user comes from Home Assistant itself.
    is_admin = user_id is None or await async_is_admin(hass, user_id)
    data: dict[str, Any] = dict(call.data)
    try:
        manager = get_manager(hass)
        if call.service == "list":
            return {
                "requests": [
                    as_response(request)
                    for request in manager.visible(user_id, is_admin)
                    if data["include_finished"] or request.status in OPEN_STATES
                ]
            }
        if call.service == "create":
            request = await manager.async_create(
                {k: v for k, v in data.items() if k in DEFINITION_KEYS},
                user_id,
                author="user",
            )
        else:
            request_id = data.pop("request_id")
            match call.service:
                case "update":
                    request = await manager.async_update(
                        request_id, data, user_id, is_admin, author="user"
                    )
                case "pause":
                    request = await manager.async_pause(
                        request_id, user_id, is_admin, data.get("until")
                    )
                case "resume":
                    request = await manager.async_resume(request_id, user_id, is_admin)
                case "skip_next":
                    request = await manager.async_skip_next(
                        request_id, user_id, is_admin
                    )
                case _:
                    request = await manager.async_cancel(request_id, user_id, is_admin)
    except (HomeAssistantError, ValueError, probatio.Invalid) as err:
        raise ServiceValidationError(str(err)) from err
    return {"request": as_response(request)} if call.return_response else None


async def _async_ai_action(call: ServiceCall) -> ServiceResponse:
    try:
        manager = get_manager(call.hass)
        report = await manager.async_ai_action(call.context, call.data["instructions"])
    except (HomeAssistantError, TimeoutError) as err:
        raise ServiceValidationError(str(err) or "The model took too long") from err
    return {"report": report} if call.return_response else None


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the actions of the integration."""
    for name, schema in _SCHEMAS.items():
        hass.services.async_register(
            DOMAIN,
            name,
            _async_handle,
            schema=schema,
            supports_response=(
                SupportsResponse.ONLY if name == "list" else SupportsResponse.OPTIONAL
            ),
        )
    hass.services.async_register(
        DOMAIN,
        "ai_action",
        _async_ai_action,
        schema=probatio.Schema({probatio.Required("instructions"): cv.string}),
        supports_response=SupportsResponse.OPTIONAL,
    )
