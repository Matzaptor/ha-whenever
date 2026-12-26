"""Diagnostics: settings and counts, never the content of the requests."""

from __future__ import annotations

from collections import Counter
from typing import Any

from homeassistant.core import HomeAssistant

from . import WheneverConfigEntry
from .const import CONF_EXCLUDED_ENTITIES


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: WheneverConfigEntry
) -> dict[str, Any]:
    """Return the diagnostics of the entry."""
    options = dict(entry.options)
    if CONF_EXCLUDED_ENTITIES in options:
        options[CONF_EXCLUDED_ENTITIES] = len(options[CONF_EXCLUDED_ENTITIES])
    return {
        "options": options,
        "requests": dict(
            Counter(r.status for r in entry.runtime_data.requests.values())
        ),
    }
