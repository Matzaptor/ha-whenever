"""Find requests that would act on the same thing at the same moment."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
import json
from typing import Any

from .engine import OPEN_STATES, Request

# Two messages do not get in each other's way.
_MESSAGE_DOMAINS = frozenset(
    {"assist_satellite", "notify", "persistent_notification", "tts"}
)
# They change how an event is described, not which event it is.
_IGNORED_TRIGGER_KEYS = frozenset(
    {"alias", "enabled", "entity_id", "for", "from", "id"}
)
_NESTED = ("choose", "default", "else", "parallel", "repeat", "sequence", "then")
_SCRIPT_SERVICES = frozenset({"reload", "toggle", "turn_off", "turn_on"})


def _values(value: Any) -> list[Any]:
    return value if isinstance(value, list) else [value]


def _moments(request: Request) -> set[str]:
    """Return what makes a request run, in a form that can be compared."""
    if request.at:
        return {request.at}
    if not request.triggers:
        return {json.dumps(request.recurrence, sort_keys=True)}
    moments = set()
    for trigger in request.triggers:
        kind = {k: v for k, v in trigger.items() if k not in _IGNORED_TRIGGER_KEYS}
        for entity_id in _values(trigger.get("entity_id")):
            moments.add(json.dumps([kind, entity_id], sort_keys=True, default=str))
    return moments


def targets(actions: Any) -> set[str]:
    """Return the entities and scripts the actions act on."""
    if isinstance(actions, list):
        return set().union(*map(targets, actions))
    if not isinstance(actions, Mapping):
        return set()
    if isinstance(action := actions.get("action"), str):
        domain, _, name = action.partition(".")
        if domain in _MESSAGE_DOMAINS:
            return set()
        found = (
            {action} if domain == "script" and name not in _SCRIPT_SERVICES else set()
        )
        for holder in (actions, actions.get("target"), actions.get("data")):
            if isinstance(holder, Mapping) and (value := holder.get("entity_id")):
                found.update(map(str, _values(value)))
        return found
    found = {str(actions["scene"])} if "scene" in actions else set()
    return found.union(*(targets(actions.get(key)) for key in _NESTED))


def overlapping(new: Request, others: Iterable[Request]) -> list[Request]:
    """Return the open requests sharing both a moment and a target with a new one."""
    moments, acted_on = _moments(new), targets(new.actions)
    return [
        other
        for other in others
        if other.status in OPEN_STATES
        and moments & _moments(other)
        and acted_on & targets(other.actions)
    ]
