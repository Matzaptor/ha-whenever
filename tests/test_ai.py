"""AI conditions and actions, through the real AI Task pipeline with a fake model."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any, override

from freezegun.api import FrozenDateTimeFactory
import pytest

from custom_components.whenever.const import DOMAIN
from custom_components.whenever.engine import Manager, RequestError
from custom_components.whenever.policy import PolicyError
from homeassistant.components import ai_task
from homeassistant.components.ai_task.const import DATA_COMPONENT, DATA_PREFERENCES
from homeassistant.components.conversation import ChatLog
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import llm
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import async_fire_time_changed

from .conftest import async_open_door, async_setup, async_tool, definition, expose

Step = Callable[[ai_task.GenDataTask, ChatLog], Awaitable[Any]]


class Model(ai_task.AITaskEntity):
    """Answers as each test says, and keeps what it was asked."""

    _attr_name = "Model"
    _attr_supported_features = ai_task.AITaskEntityFeature.GENERATE_DATA

    def __init__(self) -> None:
        self.asked: list[str] = []
        self.step: Step = says(True)

    @override
    async def _async_generate_data(
        self, task: ai_task.GenDataTask, chat_log: ChatLog
    ) -> ai_task.GenDataTaskResult:
        self.asked.append(task.instructions)
        return ai_task.GenDataTaskResult(
            conversation_id=chat_log.conversation_id,
            data=await self.step(task, chat_log),
        )


def says(answer: bool) -> Step:
    async def _step(task: ai_task.GenDataTask, chat_log: ChatLog) -> Any:
        return {"answer": answer, "reason": "Because"}

    return _step


async def use(chat_log: ChatLog, name: str, args: dict[str, Any]) -> Any:
    assert chat_log.llm_api
    return await chat_log.llm_api.async_call_tool(llm.ToolInput(name, args))


@pytest.fixture
async def model(hass: HomeAssistant, house: None) -> Model:
    assert await async_setup_component(hass, "ai_task", {})
    entity = Model()
    await hass.data[DATA_COMPONENT].async_add_entities([entity])
    return entity


async def setup(hass: HomeAssistant, **options: Any) -> Manager:
    options = {"ai_task_entity": "ai_task.model"} | options
    entry = await async_setup(hass, **options)
    manager: Manager = entry.runtime_data
    return manager


def asking(**changes: Any) -> dict[str, Any]:
    return definition(ai_condition="Is it dark?", max_runs=0, **changes)


def ai_action(instructions: str = "Do the right thing") -> list[dict[str, Any]]:
    return [{"action": "whenever.ai_action", "data": {"instructions": instructions}}]


def notifications(hass: HomeAssistant) -> str:
    stored = hass.data.get("persistent_notification", {})
    return " ".join(n["message"] for n in stored.values())


async def test_the_model_decides(
    hass: HomeAssistant,
    model: Model,
    light_calls: list[ServiceCall],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Yes runs the actions, no leaves the request waiting; both are recorded."""
    manager = await setup(hass)
    model.step = says(False)
    request = await manager.async_create(asking(), None)
    await async_open_door(hass)
    assert not light_calls
    assert request.status == "active"
    assert request.last_answer
    assert request.last_answer["answer"] is False
    listed = await async_tool(hass, "list", {})
    assert listed.data["requests"][0]["last_answer"]["reason"] == "Because"

    model.step = says(True)
    freezer.tick(timedelta(seconds=5))
    await async_open_door(hass)
    assert len(light_calls) == 1
    assert request.run_count == 1
    assert "Is it dark?" in model.asked[-1]
    assert "Door light" in model.asked[-1]


async def test_asked_only_when_needed(
    hass: HomeAssistant,
    model: Model,
    light_calls: list[ServiceCall],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Not when another condition is false, nor again within the cooldown."""
    manager = await setup(hass)
    model.step = says(False)
    fed = {"condition": "state", "entity_id": "input_boolean.fed", "state": "on"}
    await manager.async_create(asking(conditions=[fed], cooldown=600), None)
    await async_open_door(hass)
    assert model.asked == []
    hass.states.async_set("input_boolean.fed", "on")
    await async_open_door(hass)
    freezer.tick(timedelta(seconds=60))
    await async_open_door(hass)
    assert len(model.asked) == 1
    freezer.tick(timedelta(seconds=600))
    await async_open_door(hass)
    assert len(model.asked) == 2


async def test_skip_next(
    hass: HomeAssistant,
    model: Model,
    light_calls: list[ServiceCall],
) -> None:
    manager = await setup(hass)
    request = await manager.async_create(asking(), None)
    await manager.async_skip_next(request.id, None, True)
    await async_open_door(hass)
    assert not light_calls
    assert not request.skip_next


@pytest.mark.parametrize(("limit", "calls"), [(1, 1), (0, 3)])
async def test_daily_limit(
    hass: HomeAssistant,
    model: Model,
    light_calls: list[ServiceCall],
    freezer: FrozenDateTimeFactory,
    limit: int,
    calls: int,
) -> None:
    """Past the limit the model is not called, until the next day."""
    freezer.move_to("2026-12-10 09:00:00+00:00")
    manager = await setup(hass, ai_daily_limit=limit)
    await manager.async_create(asking(), None)
    for _ in range(3):
        freezer.tick(timedelta(seconds=5))
        await async_open_door(hass)
    assert len(model.asked) == calls
    assert ("daily limit" in notifications(hass)) == bool(limit)
    freezer.move_to("2026-12-11 09:00:00+00:00")
    await async_open_door(hass)
    assert len(model.asked) == calls + 1


async def _broken(task: ai_task.GenDataTask, chat_log: ChatLog) -> Any:
    raise HomeAssistantError("No credit left")


async def _vague(task: ai_task.GenDataTask, chat_log: ChatLog) -> Any:
    return "I think so"


@pytest.mark.parametrize(
    ("step", "error"), [(_broken, "No credit left"), (_vague, "gave no answer")]
)
async def test_the_model_fails(
    hass: HomeAssistant,
    model: Model,
    light_calls: list[ServiceCall],
    step: Step,
    error: str,
) -> None:
    """No answer means no run: the request stays and the user is told."""
    manager = await setup(hass)
    model.step = step
    request = await manager.async_create(asking(), None)
    await async_open_door(hass)
    assert not light_calls
    assert request.status == "active"
    assert error in (request.last_error or "")
    assert error in notifications(hass)


@pytest.mark.parametrize("change", [None, "pause", "update"])
async def test_while_the_model_thinks(
    hass: HomeAssistant,
    model: Model,
    light_calls: list[ServiceCall],
    change: str | None,
) -> None:
    """Other requests are served, and a changed request is left alone."""
    manager = await setup(hass)
    thinking, answer = asyncio.Event(), asyncio.Event()

    async def _slow(task: ai_task.GenDataTask, chat_log: ChatLog) -> Any:
        thinking.set()
        await answer.wait()
        return {"answer": True, "reason": "Slow"}

    model.step = _slow
    request = await manager.async_create(asking(), None)
    hass.states.async_set("binary_sensor.door", "on", {"device_class": "door"})
    await thinking.wait()
    # A second firing is ignored, and the engine is not held up.
    hass.states.async_set("binary_sensor.door", "off", {"device_class": "door"})
    hass.states.async_set("binary_sensor.door", "on", {"device_class": "door"})
    async with asyncio.timeout(5):
        await manager.async_create(definition(summary="Other"), None)
        if change == "pause":
            await manager.async_pause(request.id, None, True, None)
        elif change == "update":
            await manager.async_update(request.id, {"cooldown": 5}, None, True)
    answer.set()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(model.asked) == 1
    ran = [r.run_count for r in manager.requests.values() if r.id == request.id]
    assert ran == [1 if change is None else 0]


async def test_scheduled_request_with_a_no(
    hass: HomeAssistant,
    model: Model,
    light_calls: list[ServiceCall],
    freezer: FrozenDateTimeFactory,
) -> None:
    """A one-time request ends, as with any false condition."""
    freezer.move_to("2026-12-10 09:00:00+00:00")
    manager = await setup(hass)
    model.step = says(False)
    at = (dt_util.now() + timedelta(minutes=5)).isoformat()
    request = await manager.async_create(asking(triggers=None, at=at), None)
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(model.asked) == 1
    assert (request.status, request.run_count) == ("done", 0)


@pytest.mark.parametrize(
    "options", [{"ai_task_entity": "ai_task.gone"}, {}], ids=["gone", "none"]
)
async def test_a_model_is_required(
    hass: HomeAssistant, house: None, options: dict[str, Any]
) -> None:
    entry = await async_setup(hass, **options)
    for written in (asking(), definition(actions=ai_action())):
        with pytest.raises(RequestError, match="AI Task"):
            await entry.runtime_data.async_create(written, None)


async def test_the_model_is_gone_when_firing(
    hass: HomeAssistant, model: Model, light_calls: list[ServiceCall]
) -> None:
    manager = await setup(hass)
    request = await manager.async_create(asking(), None)
    await model.async_remove()
    await async_open_door(hass)
    assert not light_calls
    assert request.last_error
    assert "no AI Task entity" in request.last_error


async def test_what_is_written_is_checked(hass: HomeAssistant, model: Model) -> None:
    manager = await setup(hass)
    step = ai_action()[0]
    for bad in (
        step | {"target": {"entity_id": "light.hall"}},
        step | {"data": {"instructions": "{{ 1 }}"}},
        step | {"data": {"instructions": " "}},
        step | {"data": {"instructions": "x", "extra": 1}},
    ):
        with pytest.raises(PolicyError):
            await manager.async_create(definition(actions=[bad]), None)
    with pytest.raises(RequestError, match="plain words"):
        await manager.async_create(definition(ai_condition=" "), None)


async def test_the_model_acts(
    hass: HomeAssistant, model: Model, light_calls: list[ServiceCall]
) -> None:
    """It does what the agent could, and nothing more, then reports."""
    manager = await setup(hass)
    refused: list[bool] = []

    async def _act(task: ai_task.GenDataTask, chat_log: ChatLog) -> Any:
        attempts = (
            [{"action": "lock.unlock", "target": {"entity_id": "lock.front"}}],
            [{"action": "switch.turn_on", "target": {"entity_id": "switch.secret"}}],
            [{"action": "shell_command.backup"}],
            [{"action": "whenever.create", "data": definition()}],
            ai_action(),
        )
        refused.extend(
            [(await use(chat_log, "do", {"actions": a})).error for a in attempts]
        )
        turn_on = {"action": "light.turn_on", "target": {"entity_id": "light.hall"}}
        assert not (await use(chat_log, "do", {"actions": [turn_on]})).error
        return {"done": True, "report": "Hall light on"}

    model.step = _act
    # Even written by a user: at run time it is the model that writes.
    request = await manager.async_create(
        definition(actions=ai_action()), None, author="user"
    )
    await async_open_door(hass)
    assert refused == [True] * 5
    assert len(light_calls) == 1
    assert (request.last_report, request.last_error) == ("Hall light on", None)


async def test_the_model_cannot_do_it(hass: HomeAssistant, model: Model) -> None:
    """A step not done fails the request: the next actions do not run."""
    calls: list[ServiceCall] = []
    hass.services.async_register("light", "turn_on", calls.append)
    manager = await setup(hass)

    async def _give_up(task: ai_task.GenDataTask, chat_log: ChatLog) -> Any:
        return {"done": False, "report": "Which room?"}

    model.step = _give_up
    then = {"action": "light.turn_on", "target": {"entity_id": "light.hall"}}
    request = await manager.async_create(definition(actions=[*ai_action(), then]), None)
    await async_open_door(hass)
    assert not calls
    assert request.last_error
    assert "Which room?" in request.last_error
    assert "Which room?" in notifications(hass)


async def test_limit_reached_by_an_action(hass: HomeAssistant, model: Model) -> None:
    manager = await setup(hass, ai_daily_limit=1)
    request = await manager.async_create(
        definition(ai_condition="Sure?", actions=ai_action()), None
    )
    await async_open_door(hass)
    assert len(model.asked) == 1
    assert request.last_error
    assert "daily limit" in request.last_error


async def test_only_inside_a_request(hass: HomeAssistant, model: Model) -> None:
    await setup(hass)
    with pytest.raises(ServiceValidationError, match="inside a Whenever request"):
        await hass.services.async_call(
            DOMAIN, "ai_action", {"instructions": "x"}, blocking=True
        )
    assert model.asked == []


async def test_what_the_model_reads(hass: HomeAssistant, model: Model) -> None:
    """Exposed and allowed entities, and the scripts listed as readers."""

    async def _washed(call: ServiceCall) -> dict[str, Any]:
        return {"rooms": ["kitchen"]}

    assert await async_setup_component(
        hass,
        "script",
        {
            "script": {
                "washed": {
                    "description": "What was washed",
                    "fields": {"day": {"description": "Which day", "required": True}},
                    "sequence": [
                        {"action": "test.washed", "response_variable": "out"},
                        {"stop": "", "response_variable": "out"},
                    ],
                },
                "hidden": {"sequence": []},
                "bare": {"sequence": []},
            }
        },
    )
    hass.services.async_register(
        "test", "washed", _washed, supports_response=SupportsResponse.ONLY
    )
    expose(hass, "script.washed")
    expose(hass, "script.bare")
    hass.states.async_set("light.porch", "on", {"access_token": "secret", "x": 1})
    manager = await setup(
        hass,
        ai_reader_scripts=["script.washed", "script.hidden", "script.gone"],
        excluded_entities=["script.hidden", "light.hall"],
    )
    seen: dict[str, Any] = {}

    async def _look(task: ai_task.GenDataTask, chat_log: ChatLog) -> Any:
        assert chat_log.llm_api
        seen["tools"] = sorted(tool.name for tool in chat_log.llm_api.tools)
        seen["washed"] = (await use(chat_log, "script__washed", {"day": "today"})).data
        found = await use(chat_log, "find_entities", {"query": "washed light"})
        seen["found"] = {e["entity_id"]: e for e in found.data["entities"]}
        bare = await use(chat_log, "find_entities", {"query": "bare"})
        seen["bare"] = bare.data["entities"][0]
        state = await use(chat_log, "get_state", {"entity_ids": ["light.porch"]})
        seen["porch"] = state.data["states"][0]
        seen["refused"] = [
            (await use(chat_log, "get_state", {"entity_ids": [entity_id]})).error
            for entity_id in ("light.hall", "switch.secret")
        ]
        expose(hass, "sensor.gone")
        gone = await use(chat_log, "get_state", {"entity_ids": ["sensor.gone"]})
        seen["gone"] = gone.error
        return {"answer": False, "reason": "Looked"}

    model.step = _look
    say = {"action": "persistent_notification.create", "data": {"message": "x"}}
    await manager.async_create(asking(actions=[say]), None)
    await async_open_door(hass)
    assert seen["tools"] == ["find_entities", "get_state", "script__washed"]
    assert seen["washed"] == {"result": {"rooms": ["kitchen"]}}
    assert seen["found"]["script.washed"]["fields"] == {
        "day": {"description": "Which day", "required": True}
    }
    assert "state" not in seen["found"]["light.hall"]
    assert "fields" not in seen["bare"]
    assert seen["porch"]["attributes"] == {"x": 1}
    assert seen["refused"] == [True, True]
    assert seen["gone"]


async def test_which_model(hass: HomeAssistant, model: Model) -> None:
    """The chosen entity, else the preferred one, else the only one."""
    second = Model()
    second._attr_name = "Second"
    entry = await async_setup(hass)
    manager: Manager = entry.runtime_data
    await manager.async_create(asking(), None)
    await hass.data[DATA_COMPONENT].async_add_entities([second])
    with pytest.raises(RequestError, match="AI Task"):
        await manager.async_create(asking(summary="Which"), None)
    hass.data[DATA_PREFERENCES].async_set_preferences(
        gen_data_entity_id="ai_task.second"
    )
    request = await manager.async_create(asking(summary="This"), None)
    await async_open_door(hass)
    assert second.asked
    assert request.last_answer


async def test_a_new_question_is_asked_at_once(
    hass: HomeAssistant,
    model: Model,
    light_calls: list[ServiceCall],
    freezer: FrozenDateTimeFactory,
) -> None:
    """The cooldown spaces the same question, not another one."""
    manager = await setup(hass)
    model.step = says(False)
    request = await manager.async_create(asking(cooldown=600), None)
    await async_open_door(hass)
    await manager.async_update(request.id, {"ai_condition": "Is it late?"}, None, True)
    freezer.tick(timedelta(seconds=5))
    await async_open_door(hass)
    assert len(model.asked) == 2
    assert "Is it late?" in model.asked[-1]


async def test_the_model_reads_what_a_script_answers(
    hass: HomeAssistant, model: Model
) -> None:
    """A script may say it did nothing: the model has to know."""
    assert await async_setup_component(
        hass,
        "script",
        {
            "script": {
                "busy": {
                    "sequence": [
                        {"variables": {"result": {"started": False}}},
                        {"stop": "Busy", "response_variable": "result"},
                    ]
                },
                "quiet": {"sequence": []},
            }
        },
    )
    expose(hass, "script.busy")
    expose(hass, "script.quiet")
    manager = await setup(hass)
    seen: list[dict[str, Any]] = []

    async def _act(task: ai_task.GenDataTask, chat_log: ChatLog) -> Any:
        for name in ("script.busy", "script.quiet"):
            result = await use(chat_log, "do", {"actions": [{"action": name}]})
            assert not result.error, result.data
            seen.append(result.data)
        return {"done": False, "report": "Busy"}

    model.step = _act
    await manager.async_create(definition(actions=ai_action()), None)
    await async_open_door(hass)
    assert seen == [{"done": True, "responses": [{"started": False}]}, {"done": True}]
