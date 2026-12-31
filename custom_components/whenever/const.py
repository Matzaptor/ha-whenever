"""Constants for the Whenever integration."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "whenever"

STORAGE_KEY: Final = f"{DOMAIN}.requests"
STORAGE_VERSION: Final = 1

# The assistant whose entity exposure bounds what a request may touch.
ASSISTANT: Final = "conversation"

CONF_AI_DAILY_LIMIT: Final = "ai_daily_limit"
CONF_AI_ENTITY: Final = "ai_task_entity"
CONF_AI_READER_SCRIPTS: Final = "ai_reader_scripts"
CONF_ALLOWED_ENTITIES: Final = "allowed_entities"
CONF_ALLOW_OPENINGS: Final = "allow_openings"
CONF_EXCLUDED_ENTITIES: Final = "excluded_entities"
CONF_EXTRA_ACTIONS: Final = "extra_actions"
CONF_GRACE_MINUTES: Final = "grace_minutes"
CONF_MAX_REQUESTS: Final = "max_requests"
CONF_PROTECT_UNATTENDED: Final = "protect_unattended"
CONF_TRUSTED_SCRIPTS: Final = "trusted_scripts"
CONF_WATCH_ANY: Final = "watch_any"

DEFAULT_AI_DAILY_LIMIT: Final = 50
DEFAULT_GRACE_MINUTES: Final = 15
DEFAULT_MAX_REQUESTS: Final = 50

# The action that hands a step of a request to a model.
AI_ACTION: Final = f"{DOMAIN}.ai_action"

# Anti-loop limits.
MAX_RUNS_PER_HOUR: Final = 20
MIN_COOLDOWN_SECONDS: Final = 1.0
MAX_REPEAT: Final = 50
MAX_ACTION_STEPS: Final = 100
MAX_DEPTH: Final = 10

# How many finished requests are kept for the history.
KEEP_FINISHED: Final = 30

SIGNAL_UPDATED: Final = f"{DOMAIN}_updated"
