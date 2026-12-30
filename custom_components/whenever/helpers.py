"""Shared by the actions, the LLM tools and the list."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.util.yaml import dump

from .const import DOMAIN
from .engine import Manager, Request, RequestError


def get_manager(hass: HomeAssistant) -> Manager:
    """Return the manager of the loaded config entry."""
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.state is ConfigEntryState.LOADED:
            manager: Manager = entry.runtime_data
            return manager
    raise RequestError("Whenever is not set up")


async def async_is_admin(hass: HomeAssistant, user_id: str | None) -> bool:
    """Return whether a user is an administrator."""
    if user_id is None:
        return False
    user = await hass.auth.async_get_user(user_id)
    return user is not None and user.is_admin


def as_response(request: Request) -> dict[str, Any]:
    """Describe a request to a caller, leaving out empty fields."""
    data = request.as_dict()
    del data["requested_by"]
    # "is not False": a run count of zero must stay, though 0 == False.
    return {
        key: value
        for key, value in data.items()
        if value is not False
        and value not in (None, [], {})
        and not (key == "cooldown" and not value)
    }


def describe(request: Request) -> str:
    """Return the request as readable text."""
    parts: dict[str, Any] = {}
    if request.triggers:
        parts["when"] = request.triggers
    if request.at:
        parts["at"] = request.at
    if request.recurrence:
        parts["recurrence"] = request.recurrence
    if request.conditions:
        parts["if"] = request.conditions
    parts["do"] = request.actions
    parts["runs"] = f"{request.run_count} of {request.max_runs or 'no limit'}"
    for key in (
        "next_fire",
        "not_before",
        "expires",
        "paused_until",
        "last_run",
        "last_error",
    ):
        if value := getattr(request, key):
            parts[key] = value
    if request.cooldown:
        parts["cooldown"] = request.cooldown
    if request.skip_next:
        parts["skip_next"] = True
    return str(dump(parts))
