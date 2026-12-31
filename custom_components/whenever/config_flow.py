"""Set up and options, all from the UI."""

from __future__ import annotations

import re
from typing import Any, override

import probatio

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
    OptionsFlowWithReload,
)
from homeassistant.core import callback
from homeassistant.helpers import selector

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
)
from .policy import DENIED_DOMAINS

_ACTION = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+$")

OPTIONS_SCHEMA = probatio.Schema(
    {
        probatio.Optional(CONF_ALLOWED_ENTITIES, default=[]): selector.EntitySelector(
            selector.EntitySelectorConfig(multiple=True)
        ),
        probatio.Optional(CONF_EXCLUDED_ENTITIES, default=[]): selector.EntitySelector(
            selector.EntitySelectorConfig(multiple=True)
        ),
        probatio.Optional(CONF_TRUSTED_SCRIPTS, default=[]): selector.EntitySelector(
            selector.EntitySelectorConfig(domain="script", multiple=True)
        ),
        probatio.Optional(
            CONF_PROTECT_UNATTENDED, default=True
        ): selector.BooleanSelector(),
        probatio.Optional(
            CONF_ALLOW_OPENINGS, default=False
        ): selector.BooleanSelector(),
        probatio.Optional(CONF_WATCH_ANY, default=False): selector.BooleanSelector(),
        probatio.Optional(CONF_EXTRA_ACTIONS, default=[]): selector.TextSelector(
            selector.TextSelectorConfig(multiple=True)
        ),
        probatio.Optional(
            CONF_MAX_REQUESTS, default=DEFAULT_MAX_REQUESTS
        ): selector.NumberSelector(
            selector.NumberSelectorConfig(
                min=1, max=500, step=1, mode=selector.NumberSelectorMode.BOX
            )
        ),
        probatio.Optional(
            CONF_GRACE_MINUTES, default=DEFAULT_GRACE_MINUTES
        ): selector.NumberSelector(
            selector.NumberSelectorConfig(
                min=0, max=1440, step=1, mode=selector.NumberSelectorMode.BOX
            )
        ),
        probatio.Optional(CONF_AI_ENTITY): selector.EntitySelector(
            selector.EntitySelectorConfig(domain="ai_task")
        ),
        probatio.Optional(CONF_AI_READER_SCRIPTS, default=[]): selector.EntitySelector(
            selector.EntitySelectorConfig(domain="script", multiple=True)
        ),
        probatio.Optional(
            CONF_AI_DAILY_LIMIT, default=DEFAULT_AI_DAILY_LIMIT
        ): selector.NumberSelector(
            selector.NumberSelectorConfig(
                min=0, max=10000, step=1, mode=selector.NumberSelectorMode.BOX
            )
        ),
    }
)


class WheneverConfigFlow(ConfigFlow, domain=DOMAIN):
    """Add the integration: there is nothing to ask."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm the setup."""
        if user_input is None:
            return self.async_show_form(step_id="user")
        return self.async_create_entry(title="Whenever", data={})

    @staticmethod
    @callback
    @override
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Return the options flow."""
        return WheneverOptionsFlow()


class WheneverOptionsFlow(OptionsFlowWithReload):
    """Change what requests may do."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit the options."""
        errors: dict[str, str] = {}
        if user_input is not None:
            actions = [a.strip() for a in user_input.get(CONF_EXTRA_ACTIONS, [])]
            if any(
                not _ACTION.match(a) or a.split(".")[0] in DENIED_DOMAINS
                for a in actions
            ):
                errors[CONF_EXTRA_ACTIONS] = "invalid_action"
            else:
                return self.async_create_entry(
                    data={**user_input, CONF_EXTRA_ACTIONS: actions}
                )
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                OPTIONS_SCHEMA, user_input or self.config_entry.options
            ),
            errors=errors,
        )
