"""The history an AI step can read. Apart: the recorder must start first."""

from typing import Any

import pytest

from homeassistant.components import ai_task
from homeassistant.components.conversation import ChatLog
from homeassistant.components.recorder import Recorder
from homeassistant.core import HomeAssistant
from pytest_homeassistant.components.recorder.common import async_wait_recording_done

from .conftest import async_open_door
from .test_ai import Model, asking, model, setup, use

__all__ = ["model"]


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(
    recorder_mock: Recorder, enable_custom_integrations: None
) -> None:
    """The same as in conftest, with the recorder before Home Assistant."""


async def test_history(hass: HomeAssistant, model: Model) -> None:
    manager = await setup(hass)
    for state in ("on", "off", "on"):
        hass.states.async_set("light.porch", state)
        hass.states.async_set("light.porch", state, {"brightness": 1})
    await async_wait_recording_done(hass)
    seen: dict[str, Any] = {}

    async def _look(task: ai_task.GenDataTask, chat_log: ChatLog) -> Any:
        args: dict[str, Any] = {"entity_ids": ["light.porch"], "hours": 1}
        seen["history"] = (await use(chat_log, "get_history", args)).data["history"]
        args = {"entity_ids": ["switch.secret"]}
        seen["refused"] = (await use(chat_log, "get_history", args)).error
        return {"answer": False, "reason": "Looked"}

    model.step = _look
    await manager.async_create(asking(), None)
    await async_open_door(hass)
    (porch,) = seen["history"]
    assert [change["state"] for change in porch["changes"]][-3:] == ["on", "off", "on"]
    assert seen["refused"]
