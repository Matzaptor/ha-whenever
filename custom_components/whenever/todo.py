"""The open requests as a to-do list: ticking or deleting an item cancels it."""

from __future__ import annotations

from typing import override

from homeassistant.components.todo import (
    TodoItem,
    TodoItemStatus,
    TodoListEntity,
    TodoListEntityFeature,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import WheneverConfigEntry
from .const import SIGNAL_UPDATED
from .engine import OPEN_STATES, PAUSED, Manager
from .helpers import async_is_admin, describe


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WheneverConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the list."""
    async_add_entities([WheneverList(entry.entry_id, entry.runtime_data)])


class WheneverList(TodoListEntity):
    """The open requests."""

    _attr_name = "Whenever"
    _attr_should_poll = False
    _attr_supported_features = (
        TodoListEntityFeature.DELETE_TODO_ITEM | TodoListEntityFeature.UPDATE_TODO_ITEM
    )

    def __init__(self, entry_id: str, manager: Manager) -> None:
        """Initialize the list."""
        self._attr_unique_id = entry_id
        self._manager = manager

    @override
    async def async_added_to_hass(self) -> None:
        """Follow the changes of the requests."""
        self.async_on_remove(
            async_dispatcher_connect(self.hass, SIGNAL_UPDATED, self._async_refresh)
        )

    @callback
    def _async_refresh(self) -> None:
        self.async_write_ha_state()

    @property
    @override
    def todo_items(self) -> list[TodoItem]:
        """Return one item for each open request."""
        return [
            TodoItem(
                uid=request.id,
                summary=request.summary + (" ⏸" if request.status == PAUSED else ""),
                status=TodoItemStatus.NEEDS_ACTION,
                description=describe(request),
            )
            for request in self._manager.requests.values()
            if request.status in OPEN_STATES
        ]

    async def _async_caller(self) -> tuple[str | None, bool]:
        user_id = self._context.user_id if self._context else None
        return user_id, await async_is_admin(self.hass, user_id)

    @override
    async def async_update_todo_item(self, item: TodoItem) -> None:
        """Cancel a ticked request, or rename it."""
        if item.uid is None:
            return
        user_id, is_admin = await self._async_caller()
        if item.status == TodoItemStatus.COMPLETED:
            await self._manager.async_cancel(item.uid, user_id, is_admin)
        elif item.summary:
            await self._manager.async_rename(
                item.uid, item.summary.removesuffix(" ⏸"), user_id, is_admin
            )

    @override
    async def async_delete_todo_items(self, uids: list[str]) -> None:
        """Cancel the deleted requests."""
        user_id, is_admin = await self._async_caller()
        for uid in uids:
            await self._manager.async_cancel(uid, user_id, is_admin)
