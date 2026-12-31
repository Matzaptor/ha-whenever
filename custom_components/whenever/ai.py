"""AI steps: a model judges a condition, or carries out an action, unattended.

The model gets no tool of the assistant, only those built here. It reads what is
exposed to Assist and within the settings, and what it does goes through the same
checks as a request written by the agent: it is the agent that is writing.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, override

import probatio

from homeassistant.components.homeassistant import async_should_expose
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    config_validation as cv,
    entity_registry as er,
    script as script_helper,
    selector,
)
from homeassistant.helpers.json import json_dumps
from homeassistant.helpers.llm import (
    API,
    ActionTool,
    APIInstance,
    LLMContext,
    Tool,
    selector_serializer,
)
from homeassistant.util import dt as dt_util
from homeassistant.util.json import json_loads_object

from .const import AI_ACTION, ASSISTANT, DEFAULT_AI_DAILY_LIMIT, DOMAIN
from .policy import SCRIPT_ADMIN_SERVICES, Policy, PolicyChecker
from .tools import FIND_SCHEMA, READ, WRITE, WheneverTool, find_entities

_TIMEOUT = 600
_MAX_HOURS = 240
_MAX_CHANGES = 100
# Secrets and links that mean nothing to a model.
_HIDDEN_ATTRIBUTES = frozenset({"access_token", "entity_picture"})

_JUDGE = """\
You judge one condition of a saved request that has just fired in Home Assistant.
Nobody is there: never ask anything. Look up what you need with the tools. Answer
true only if the condition holds now; if you cannot tell, answer false. Give the
reason in one sentence, in the language of the condition."""

_ACT = """\
You carry out one step of a saved request that has just fired in Home Assistant.
Nobody is there: never ask anything, nobody can answer. Look up what you need with
the tools, and act with the 'do' tool. Do only what the instructions ask. Set done
to true only if all of it was carried out, or nothing needed doing; if anything is
unclear or failed, set it to false. Report in a sentence or two what you did and
why, in the language of the instructions."""

VERDICT = probatio.Schema(
    {
        probatio.Required("answer"): selector.BooleanSelector(),
        probatio.Required("reason"): selector.TextSelector(),
    }
)
REPORT = probatio.Schema(
    {
        probatio.Required("done"): selector.BooleanSelector(),
        probatio.Required("report"): selector.TextSelector(),
    }
)


@dataclass(frozen=True, slots=True)
class AiSettings:
    """The options of the AI steps."""

    # None means the preferred AI Task entity of Home Assistant.
    entity_id: str | None = None
    reader_scripts: tuple[str, ...] = ()
    # 0 means no limit.
    daily_limit: int = DEFAULT_AI_DAILY_LIMIT

    def model(self, hass: HomeAssistant) -> str | None:
        """Return the entity to ask: the chosen, the preferred or the only one."""
        # Imported here: AI Task is only needed by requests that have an AI step.
        from homeassistant.components.ai_task.const import DATA_PREFERENCES

        if self.entity_id:
            return self.entity_id if hass.states.get(self.entity_id) else None
        preferences = hass.data.get(DATA_PREFERENCES)
        if preferences and (preferred := preferences.gen_data_entity_id):
            return str(preferred)
        entities = hass.states.async_entity_ids("ai_task")
        return entities[0] if len(entities) == 1 else None


def uses_ai_action(config: Any) -> bool:
    """Return whether actions include an AI step, at any depth."""
    if isinstance(config, Mapping):
        return config.get("action") == AI_ACTION or uses_ai_action([*config.values()])
    if isinstance(config, list):
        return any(uses_ai_action(item) for item in config)
    return False


def _calls_whenever(config: Any) -> bool:
    if isinstance(config, Mapping):
        action = config.get("action")
        if isinstance(action, str) and action.startswith(f"{DOMAIN}."):
            return True
        return _calls_whenever([*config.values()])
    if isinstance(config, list):
        return any(_calls_whenever(item) for item in config)
    return False


def _readable(hass: HomeAssistant, policy: Policy, entity_id: str) -> None:
    if not (
        policy.reaches(entity_id) and async_should_expose(hass, ASSISTANT, entity_id)
    ):
        raise HomeAssistantError(f"Entity {entity_id} is not available")


def _plain(value: Mapping[str, Any]) -> dict[str, Any]:
    return dict(json_loads_object(json_dumps(value)))


def _read_tools(hass: HomeAssistant, policy: Policy, user_id: str | None) -> list[Tool]:
    async def _find(
        hass: HomeAssistant, args: dict[str, Any], llm_context: LLMContext
    ) -> dict[str, Any]:
        return find_entities(hass, policy, args, user_id)

    async def _state(
        hass: HomeAssistant, args: dict[str, Any], llm_context: LLMContext
    ) -> dict[str, Any]:
        result = []
        for entity_id in args["entity_ids"]:
            _readable(hass, policy, entity_id)
            if (state := hass.states.get(entity_id)) is None:
                raise HomeAssistantError(f"Entity {entity_id} does not exist")
            result.append(
                {
                    "entity_id": entity_id,
                    "state": state.state,
                    "since": dt_util.as_local(state.last_changed).isoformat(
                        timespec="seconds"
                    ),
                    "attributes": _plain(
                        {
                            k: v
                            for k, v in state.attributes.items()
                            if k not in _HIDDEN_ATTRIBUTES
                        }
                    ),
                }
            )
        return {"states": result}

    async def _history(
        hass: HomeAssistant, args: dict[str, Any], llm_context: LLMContext
    ) -> dict[str, Any]:
        # Imported here: the recorder is optional.
        from homeassistant.components.recorder import get_instance, history

        entity_ids = args["entity_ids"]
        for entity_id in entity_ids:
            _readable(hass, policy, entity_id)
        hours = min(max(args.get("hours", 24), 1), _MAX_HOURS)
        states = await get_instance(hass).async_add_executor_job(
            lambda: history.get_significant_states(
                hass,
                dt_util.utcnow() - timedelta(hours=hours),
                entity_ids=entity_ids,
                significant_changes_only=False,
                no_attributes=True,
            )
        )
        result = []
        for entity_id, rows in states.items():
            changes: list[dict[str, str]] = []
            for row in rows:
                if not isinstance(row, Mapping) and (
                    not changes or changes[-1]["state"] != row.state
                ):
                    changes.append(
                        {
                            "state": row.state,
                            "since": dt_util.as_local(row.last_changed).isoformat(
                                timespec="seconds"
                            ),
                        }
                    )
            result.append({"entity_id": entity_id, "changes": changes[-_MAX_CHANGES:]})
        return {"history": result}

    tools: list[Tool] = [
        WheneverTool(
            "find_entities",
            "Find entities",
            "Get entity_id values and states, searching by name, area or domain. "
            "For scripts it also gives their fields.",
            FIND_SCHEMA,
            _find,
            READ,
        ),
        WheneverTool(
            "get_state",
            "Get state",
            "Get the state and attributes of entities, and since when.",
            probatio.Schema({probatio.Required("entity_ids"): [str]}),
            _state,
            READ,
        ),
    ]
    if "recorder" in hass.config.components:
        tools.append(
            WheneverTool(
                "get_history",
                "Get history",
                "Get how the state of entities changed over the last hours.",
                probatio.Schema(
                    {
                        probatio.Required("entity_ids"): [str],
                        probatio.Optional("hours", description="Default 24"): int,
                    }
                ),
                _history,
                READ,
            )
        )
    return tools


class _ScriptTool(ActionTool):
    """A script the user lists as a reader, offered as its own tool."""

    def __init__(self, hass: HomeAssistant, entity_id: str) -> None:
        name = entity_id.split(".", 1)[1]
        entry = er.async_get(hass).async_get(entity_id)
        super().__init__(hass, "script", entry.unique_id if entry else name)
        self.name = f"script__{name}"


def _keeping_responses(
    actions: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[str]]:
    """Ask every script called for its answer, which says what it really did."""
    steps: list[dict[str, Any]] = []
    names: list[str] = []
    for index, step in enumerate(actions):
        domain, _, service = str(step.get("action", "")).partition(".")
        if domain == "script" and service not in SCRIPT_ADMIN_SERVICES:
            step = {"response_variable": f"response_{index}"} | step
            names.append(step["response_variable"])
        steps.append(step)
    return steps, names


def _do_tool(hass: HomeAssistant, policy: Policy, user_id: str | None) -> Tool:
    async def _do(
        hass: HomeAssistant, args: dict[str, Any], llm_context: LLMContext
    ) -> dict[str, Any]:
        actions = args["actions"]
        if _calls_whenever(actions):
            raise HomeAssistantError("Requests cannot be changed from here")
        PolicyChecker(hass, policy, saving=True).check_actions(actions)
        steps, names = _keeping_responses(actions)
        config = await script_helper.async_validate_actions_config(
            hass, cv.SCRIPT_SCHEMA(steps)
        )
        script = script_helper.Script(hass, config, f"{DOMAIN} AI step", DOMAIN)
        try:
            run = await script.async_run(context=Context(user_id=user_id))
        finally:
            await script.async_unload()
        variables = run.variables if run else {}
        responses = [variables[name] for name in names if variables.get(name)]
        if not responses:
            return {"done": True}
        return {"done": True, "responses": [_plain(r) for r in responses]}

    return WheneverTool(
        "do",
        "Run actions",
        "Run actions now, in the Home Assistant automation syntax, for example "
        '[{"action":"script.example","data":{"rooms":["kitchen"]}}]. Scripts, '
        "entity services and notifications. No templates, areas or devices. The "
        "answers of the scripts are returned: read them, a script may have done "
        "nothing.",
        probatio.Schema({probatio.Required("actions"): [dict]}),
        _do,
        WRITE,
    )


@dataclass(slots=True, kw_only=True)
class _StepAPI(API):
    """The tools of one AI step, seen by nothing else."""

    tools: list[Tool]
    prompt: str

    @override
    async def async_get_api_instance(self, llm_context: LLMContext) -> APIInstance:
        return APIInstance(
            api=self,
            api_prompt=self.prompt,
            llm_context=llm_context,
            tools=self.tools,
            custom_serializer=selector_serializer,
        )


async def async_run_step(
    hass: HomeAssistant,
    policy: Policy,
    settings: AiSettings,
    *,
    summary: str,
    text: str,
    act: bool,
    user_id: str | None,
) -> dict[str, Any]:
    """Ask the model about a condition, or have it carry out an action."""
    # Imported here: AI Task is only needed by requests that have an AI step.
    from homeassistant.components import ai_task

    if (model := settings.model(hass)) is None:
        raise HomeAssistantError("There is no AI Task entity to ask")
    tools = _read_tools(hass, policy, user_id)
    # Listing a script is vouching that it only reads; excluded ones stay out.
    tools += [
        _ScriptTool(hass, entity_id)
        for entity_id in settings.reader_scripts
        if policy.reaches(entity_id) and hass.states.get(entity_id)
    ]
    if act:
        tools.append(_do_tool(hass, policy, user_id))
    now = dt_util.now().strftime("%A %Y-%m-%d %H:%M")
    what = "Instructions" if act else "Condition"
    async with asyncio.timeout(_TIMEOUT):
        result = await ai_task.async_generate_data(
            hass,
            task_name=f"{DOMAIN} {'action' if act else 'condition'}",
            entity_id=model,
            instructions=f"Now: {now}\nRequest: {summary}\n{what}: {text}",
            structure=REPORT if act else VERDICT,
            llm_api=_StepAPI(
                hass=hass,
                id=f"{DOMAIN}_step",
                name="Whenever AI step",
                tools=tools,
                prompt=_ACT if act else _JUDGE,
            ),
            context=Context(user_id=user_id),
        )
    data = result.data
    key = "done" if act else "answer"
    if not isinstance(data, Mapping) or not isinstance(data.get(key), bool):
        raise HomeAssistantError(f"The model gave no {key}")
    return dict(data)
