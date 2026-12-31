"""Diagnostics: settings and counts, never the content of the requests."""

from __future__ import annotations

from collections import Counter
from typing import Any

from homeassistant.core import HomeAssistant

from . import WheneverConfigEntry
from .const import (
    CONF_AI_READER_SCRIPTS,
    CONF_ALLOWED_ENTITIES,
    CONF_EXCLUDED_ENTITIES,
    CONF_TRUSTED_SCRIPTS,
)

_ENTITY_LISTS = (
    CONF_AI_READER_SCRIPTS,
    CONF_ALLOWED_ENTITIES,
    CONF_EXCLUDED_ENTITIES,
    CONF_TRUSTED_SCRIPTS,
)


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: WheneverConfigEntry
) -> dict[str, Any]:
    """Return the diagnostics of the entry."""
    options = dict(entry.options)
    for key in _ENTITY_LISTS:
        if key in options:
            options[key] = len(options[key])
    return {
        "options": options,
        "requests": dict(
            Counter(r.status for r in entry.runtime_data.requests.values())
        ),
    }
