"""Whenever: "when X happens, do Y" requests for the conversation agent."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.storage import Store
from homeassistant.helpers.typing import ConfigType

from .ai import AiSettings
from .const import (
    CONF_AI_DAILY_LIMIT,
    CONF_AI_ENTITY,
    CONF_AI_READER_SCRIPTS,
    CONF_ALLOW_OPENINGS,
    CONF_ALLOWED_ENTITIES,
    CONF_EXCLUDED_ENTITIES,
    CONF_EXTRA_ACTIONS,
    CONF_GRACE_MINUTES,
    CONF_MAX_REQUESTS,
    CONF_PROTECT_UNATTENDED,
    CONF_TRUSTED_SCRIPTS,
    CONF_WATCH_ANY,
    DEFAULT_AI_DAILY_LIMIT,
    DEFAULT_GRACE_MINUTES,
    DEFAULT_MAX_REQUESTS,
    DOMAIN,
    STORAGE_KEY,
    STORAGE_VERSION,
)
from .engine import Manager
from .policy import Policy
from .services import async_setup_services

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
PLATFORMS = [Platform.TODO]

type WheneverConfigEntry = ConfigEntry[Manager]


def _policy(options: dict[str, Any]) -> Policy:
    return Policy(
        allowed_entities=frozenset(options.get(CONF_ALLOWED_ENTITIES, [])),
        protect_unattended=options.get(CONF_PROTECT_UNATTENDED, True),
        excluded_entities=frozenset(options.get(CONF_EXCLUDED_ENTITIES, [])),
        extra_actions=frozenset(options.get(CONF_EXTRA_ACTIONS, [])),
        trusted_scripts=frozenset(options.get(CONF_TRUSTED_SCRIPTS, [])),
        allow_openings=options.get(CONF_ALLOW_OPENINGS, False),
        watch_any=options.get(CONF_WATCH_ANY, False),
    )


def _ai(options: dict[str, Any]) -> AiSettings:
    return AiSettings(
        entity_id=options.get(CONF_AI_ENTITY),
        reader_scripts=tuple(options.get(CONF_AI_READER_SCRIPTS, [])),
        daily_limit=int(options.get(CONF_AI_DAILY_LIMIT, DEFAULT_AI_DAILY_LIMIT)),
    )


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the actions."""
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: WheneverConfigEntry) -> bool:
    """Load the requests and arm them once Home Assistant has started."""
    options = dict(entry.options)
    manager = Manager(
        hass,
        _policy(options),
        max_requests=int(options.get(CONF_MAX_REQUESTS, DEFAULT_MAX_REQUESTS)),
        grace_minutes=options.get(CONF_GRACE_MINUTES, DEFAULT_GRACE_MINUTES),
        ai=_ai(options),
    )
    await manager.async_load()
    entry.runtime_data = manager
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    async def _start(hass: HomeAssistant) -> None:
        await manager.async_start()

    entry.async_on_unload(async_at_started(hass, _start))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: WheneverConfigEntry) -> bool:
    """Release the listeners and stop the running actions."""
    if unloaded := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        await entry.runtime_data.async_stop()
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: WheneverConfigEntry) -> None:
    """Delete the stored requests with the integration."""
    await Store[dict[str, Any]](hass, STORAGE_VERSION, STORAGE_KEY).async_remove()
