"""Store the requests, arm their triggers and run their actions."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timedelta
import logging
from typing import Any, cast
from uuid import uuid4

from homeassistant.components import persistent_notification
from homeassistant.core import CALLBACK_TYPE, Context, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    condition as condition_helper,
    config_validation as cv,
    script as script_helper,
    trigger as trigger_helper,
)
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_point_in_time
from homeassistant.helpers.storage import Store
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import dt as dt_util

from .ai import AiSettings, async_run_step, uses_ai_action
from .const import (
    DEFAULT_GRACE_MINUTES,
    DEFAULT_MAX_REQUESTS,
    DOMAIN,
    KEEP_FINISHED,
    MAX_RUNS_PER_HOUR,
    MIN_COOLDOWN_SECONDS,
    SIGNAL_UPDATED,
    STORAGE_KEY,
    STORAGE_VERSION,
)
from .policy import Policy, PolicyChecker, async_is_admin
from .schedule import Recurrence, local_datetime

_LOGGER = logging.getLogger(__name__)

ACTIVE = "active"
PAUSED = "paused"
DONE = "done"
EXPIRED = "expired"
CANCELLED = "cancelled"
OPEN_STATES = (ACTIVE, PAUSED)

# The fields that describe a request, as given by whoever creates it.
DEFINITION_KEYS = (
    "summary",
    "triggers",
    "conditions",
    "actions",
    "ai_condition",
    "at",
    "recurrence",
    "max_runs",
    "not_before",
    "expires",
    "cooldown",
)
_SCHEDULE_KEYS = frozenset({"triggers", "at", "recurrence", "not_before"})

_MESSAGES = {
    "en": {
        "expired": "The request expired without ever running.",
        "missed": "A scheduled run was missed while Home Assistant was not running.",
        "failed": "The request failed: {error}",
        "stopped": "The request was paused: {error}",
        "ai_limit": "The daily limit of AI calls is reached: AI steps wait for tomorrow.",
    },
    "it": {
        "expired": "La richiesta è scaduta senza essere mai scattata.",
        "missed": "Un'esecuzione programmata è stata persa mentre Home Assistant non era attivo.",
        "failed": "La richiesta non è riuscita: {error}",
        "stopped": "La richiesta è stata sospesa: {error}",
        "ai_limit": "Raggiunto il limite giornaliero di chiamate AI: i passi AI aspettano domani.",
    },
}


class RequestError(HomeAssistantError):
    """A request is invalid or cannot be changed."""


@dataclass(slots=True)
class Request:
    """One request, as stored. Dates and times are ISO 8601 strings."""

    id: str
    summary: str
    actions: list[dict[str, Any]]
    created: str
    requested_by: str | None = None
    # Who last wrote what it does: "agent" or "user". It decides what it reaches.
    author: str = "agent"
    status: str = ACTIVE
    triggers: list[dict[str, Any]] = field(default_factory=list)
    conditions: list[dict[str, Any]] = field(default_factory=list)
    at: str | None = None
    recurrence: dict[str, Any] | None = None
    max_runs: int | None = 1
    not_before: str | None = None
    expires: str | None = None
    cooldown: float = 0
    paused_until: str | None = None
    skip_next: bool = False
    run_count: int = 0
    last_run: str | None = None
    last_error: str | None = None
    next_fire: str | None = None
    finished: str | None = None
    ai_condition: str | None = None
    # What the model last said, for whoever wonders why it did or did not run.
    last_answer: dict[str, Any] | None = None
    last_report: str | None = None

    @property
    def scheduled(self) -> bool:
        """Return whether time itself is what fires the request."""
        return not self.triggers

    def as_dict(self) -> dict[str, Any]:
        """Return a JSON-compatible copy."""
        return asdict(self)


_FIELDS = frozenset(f.name for f in fields(Request))


def _parsed_recurrence(request: Request) -> Recurrence | None:
    if not request.recurrence:
        return None
    created = local_datetime(request.created).date()
    return Recurrence.parse(request.recurrence, created)


class Manager:
    """Own every request of the integration."""

    def __init__(
        self,
        hass: HomeAssistant,
        policy: Policy,
        *,
        max_requests: int = DEFAULT_MAX_REQUESTS,
        grace_minutes: float = DEFAULT_GRACE_MINUTES,
        ai: AiSettings | None = None,
    ) -> None:
        """Initialize the manager."""
        self.hass = hass
        self.policy = policy
        self.ai = ai or AiSettings()
        self._ai_usage: dict[str, Any] = {"day": "", "calls": 0}
        # Requests whose AI condition is being judged, outside the lock.
        self._judging: set[str] = set()
        # The request behind each running script, by the id of its context.
        self._run_contexts: dict[str, Request] = {}
        self.requests: dict[str, Request] = {}
        self._max_requests = max_requests
        self._grace = timedelta(minutes=grace_minutes)
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self._lock = asyncio.Lock()
        self._unsubs: dict[str, list[CALLBACK_TYPE]] = {}
        self._checkers: dict[str, Any] = {}
        self._scripts: dict[str, script_helper.Script] = {}
        self._recent_runs: dict[str, list[datetime]] = {}
        self._stopped = False

    # Loading and unloading

    async def async_load(self) -> None:
        """Load the stored requests."""
        data = await self._store.async_load() or {}
        self._ai_usage = data.get("ai_usage", self._ai_usage)
        for item in data.get("requests", []):
            request = Request(**{k: v for k, v in item.items() if k in _FIELDS})
            self.requests[request.id] = request

    async def async_start(self) -> None:
        """Arm every open request, once Home Assistant has started."""
        async with self._lock:
            if self._stopped:
                return
            for request in list(self.requests.values()):
                if request.status not in OPEN_STATES:
                    continue
                try:
                    await self._async_arm(request, startup=True)
                except Exception as err:
                    _LOGGER.exception("Cannot arm request %s", request.id)
                    self._stop_with_error(request, str(err))
            await self._async_save()

    async def async_stop(self) -> None:
        """Release every listener and stop the running actions."""
        async with self._lock:
            self._stopped = True
            for request_id in list(self._unsubs):
                self._disarm(request_id)
            for request_id in list(self._scripts):
                await self._async_stop_script(request_id)
            await self._async_save()

    async def _async_save(self) -> None:
        await self._store.async_save(
            {
                "requests": [request.as_dict() for request in self.requests.values()],
                "ai_usage": self._ai_usage,
            }
        )
        async_dispatcher_send(self.hass, SIGNAL_UPDATED)

    # Queries

    def visible(self, user_id: str | None, is_admin: bool) -> list[Request]:
        """Return the requests a caller may see and change.

        Requests made without a user, such as by voice, belong to the household.
        """
        return [
            request
            for request in self.requests.values()
            if is_admin or request.requested_by in (None, user_id)
        ]

    def get(self, request_id: str, user_id: str | None, is_admin: bool) -> Request:
        """Return one visible request."""
        for request in self.visible(user_id, is_admin):
            if request.id == request_id:
                return request
        raise RequestError(f"There is no request with id {request_id}")

    # Validation

    async def _async_prepare(
        self, request: Request, *, saving: bool = False
    ) -> tuple[list[Any], list[Any], list[Any]]:
        """Check a request and return its triggers, conditions and actions."""
        by_user = request.author == "user"
        checker = PolicyChecker(
            self.hass,
            self.policy,
            saving=saving,
            by_user=by_user,
            # Without a user the call comes from Home Assistant itself.
            is_admin=by_user
            and (
                request.requested_by is None
                or await async_is_admin(self.hass, request.requested_by)
            ),
        )
        if request.triggers:
            checker.check_triggers(request.triggers)
        if request.conditions:
            checker.check_conditions(request.conditions)
        checker.check_actions(request.actions)
        if request.ai_condition is not None and not (
            isinstance(request.ai_condition, str) and request.ai_condition.strip()
        ):
            raise RequestError("'ai_condition' is a question in plain words")

        triggers: list[Any] = []
        conditions: list[Any] = []
        if request.triggers:
            triggers = await trigger_helper.async_validate_trigger_config(
                self.hass, cv.TRIGGER_SCHEMA(deepcopy(request.triggers))
            )
        if request.conditions:
            conditions = await condition_helper.async_validate_conditions_config(
                self.hass, cv.CONDITIONS_SCHEMA(deepcopy(request.conditions))
            )
        actions = await script_helper.async_validate_actions_config(
            self.hass, cv.SCRIPT_SCHEMA(deepcopy(request.actions))
        )
        return triggers, conditions, actions

    async def _async_validate_definition(self, request: Request) -> None:
        now = dt_util.now()
        if not request.summary.strip():
            raise RequestError("A summary is required")
        if not request.actions:
            raise RequestError("At least one action is required")
        if request.at:
            if request.triggers or request.recurrence:
                raise RequestError("Use 'at' alone, without triggers or recurrence")
        elif not request.triggers and not (request.recurrence or {}).get("time"):
            raise RequestError("Give triggers, 'at', or a recurrence with a time")
        recurrence = _parsed_recurrence(request)
        if recurrence and request.triggers and recurrence.times:
            raise RequestError(
                "With triggers the recurrence has no time: use after and before"
            )
        for name in ("at", "not_before", "expires"):
            if value := getattr(request, name):
                setattr(request, name, local_datetime(value).isoformat())
        if request.expires and local_datetime(request.expires) <= now:
            raise RequestError("'expires' is in the past")
        if (
            request.at
            and request.not_before
            and local_datetime(request.at) < local_datetime(request.not_before)
        ):
            raise RequestError("'at' is before 'not_before'")
        if request.max_runs is not None and request.max_runs < 1:
            raise RequestError("max_runs must be 1 or more")
        if request.cooldown < 0:
            raise RequestError("cooldown cannot be negative")
        await self._async_prepare(request, saving=True)
        if (request.ai_condition or uses_ai_action(request.actions)) and self.ai.model(
            self.hass
        ) is None:
            raise RequestError(
                "AI steps need an AI Task entity: add one in Home Assistant, "
                "or choose it in the Whenever options"
            )

    # Changes

    async def async_create(
        self,
        definition: Mapping[str, Any],
        user_id: str | None,
        *,
        author: str = "agent",
        review: Callable[[Request], None] | None = None,
    ) -> Request:
        """Validate, store and arm a new request.

        'review' sees the valid request before it is stored, and raises to refuse it.
        """
        data = {
            key: value
            for key, value in definition.items()
            if key in DEFINITION_KEYS and value not in (None, "", [], {})
        }
        if "max_runs" not in data:
            data["max_runs"] = None if "recurrence" in data else 1
        elif data["max_runs"] == 0:
            data["max_runs"] = None
        data.setdefault("actions", [])
        data.setdefault("summary", "")
        async with self._lock:
            open_count = sum(r.status in OPEN_STATES for r in self.requests.values())
            if open_count >= self._max_requests:
                raise RequestError(
                    f"There are already {open_count} open requests: cancel one first"
                )
            request = Request(
                id=uuid4().hex[:8],
                created=dt_util.now().isoformat(),
                requested_by=user_id,
                author=author,
                **data,
            )
            await self._async_validate_definition(request)
            if request.at and local_datetime(request.at) <= dt_util.now():
                raise RequestError("'at' is in the past")
            if review:
                review(request)
            self.requests[request.id] = request
            try:
                await self._async_arm(request)
                if request.scheduled and request.next_fire is None:
                    raise RequestError("This schedule never occurs")
            except Exception:
                self._disarm(request.id)
                del self.requests[request.id]
                raise
            await self._async_save()
            return request

    async def async_update(
        self,
        request_id: str,
        changes: Mapping[str, Any],
        user_id: str | None,
        is_admin: bool,
        *,
        author: str = "agent",
    ) -> Request:
        """Change the definition of an open request."""
        async with self._lock:
            old = self._open(request_id, user_id, is_admin)
            data = old.as_dict()
            empty = Request(id="", summary="", actions=[], created="")
            for key, value in changes.items():
                if key not in DEFINITION_KEYS:
                    continue
                if value in (None, "", [], {}):
                    value = getattr(empty, key)
                elif key == "max_runs" and value == 0:
                    value = None
                data[key] = value
            if _SCHEDULE_KEYS & set(changes):
                data["next_fire"] = None
            # An answer to another question must not hold back the new one.
            if data["ai_condition"] != old.ai_condition:
                data["last_answer"] = None
            # Actions written by a known user must not run with fewer checks.
            data["requested_by"] = old.requested_by or user_id
            # Any change by the agent brings the request within its reach, or it
            # could reshape what it cannot write. A user takes it over only by
            # writing the actions.
            reshaped = set(changes) & set(DEFINITION_KEYS) - {"summary"}
            if (author == "agent" and reshaped) or "actions" in changes:
                data["author"] = author
            request = Request(**data)
            await self._async_validate_definition(request)
            new_at = request.at if "at" in changes else None
            if new_at and local_datetime(new_at) <= dt_util.now():
                raise RequestError("'at' is in the past")
            if request.max_runs and request.run_count >= request.max_runs:
                raise RequestError(f"It already ran {request.run_count} times")
            await self._async_stop_script(request_id)
            self.requests[request_id] = request
            try:
                await self._async_arm(request)
                if request.status not in OPEN_STATES:
                    raise RequestError("This schedule never occurs")
            except Exception:
                self.requests[request_id] = old
                await self._async_arm(old)
                raise
            await self._async_save()
            return request

    async def async_rename(
        self, request_id: str, summary: str, user_id: str | None, is_admin: bool
    ) -> None:
        """Change the summary only, leaving the request armed."""
        async with self._lock:
            request = self._open(request_id, user_id, is_admin)
            if summary.strip():
                request.summary = summary
                await self._async_save()

    async def async_pause(
        self, request_id: str, user_id: str | None, is_admin: bool, until: str | None
    ) -> Request:
        """Pause a request, for ever or until a date and time."""
        async with self._lock:
            request = self._open(request_id, user_id, is_admin)
            if until:
                moment = local_datetime(until)
                if moment <= dt_util.now():
                    raise RequestError("'until' is in the past")
                until = moment.isoformat()
            request.status = PAUSED
            request.paused_until = until or None
            request.next_fire = None
            await self._async_stop_script(request_id)
            await self._async_arm(request)
            await self._async_save()
            return request

    async def async_resume(
        self, request_id: str, user_id: str | None, is_admin: bool
    ) -> Request:
        """Resume a paused request."""
        async with self._lock:
            request = self._open(request_id, user_id, is_admin)
            await self._async_resume(request)
            await self._async_save()
            return request

    async def async_skip_next(
        self, request_id: str, user_id: str | None, is_admin: bool
    ) -> Request:
        """Skip the next run of a request."""
        async with self._lock:
            request = self._open(request_id, user_id, is_admin)
            request.skip_next = True
            await self._async_save()
            return request

    async def async_cancel(
        self, request_id: str, user_id: str | None, is_admin: bool
    ) -> Request:
        """Cancel a request and stop its actions."""
        async with self._lock:
            request = self._open(request_id, user_id, is_admin, running_ok=True)
            await self._async_stop_script(request_id)
            self._finish(request, CANCELLED)
            await self._async_save()
            return request

    def _open(
        self,
        request_id: str,
        user_id: str | None,
        is_admin: bool,
        *,
        running_ok: bool = False,
    ) -> Request:
        request = self.get(request_id, user_id, is_admin)
        running = running_ok and request_id in self._scripts
        if request.status not in OPEN_STATES and not running:
            raise RequestError(f"Request {request_id} is already {request.status}")
        return request

    async def _async_resume(self, request: Request) -> None:
        # A stored recurrence that is no longer accepted leaves the request paused.
        _parsed_recurrence(request)
        request.status = ACTIVE
        request.paused_until = None
        request.next_fire = None
        self._recent_runs.pop(request.id, None)
        if request.at and local_datetime(request.at) <= dt_util.now():
            self._expire(request)
            return
        await self._async_arm(request)

    # Arming

    def _disarm(self, request_id: str) -> None:
        for unsub in self._unsubs.pop(request_id, []):
            unsub()
        if checker := self._checkers.pop(request_id, None):
            checker.async_unload()

    async def _async_arm(self, request: Request, *, startup: bool = False) -> None:
        """Listen for whatever changes the state of an open request next."""
        self._disarm(request.id)
        unsubs = self._unsubs.setdefault(request.id, [])
        now = dt_util.now()

        if request.expires:
            expires = local_datetime(request.expires)
            if expires <= now:
                self._expire(request)
                return
            unsubs.append(self._at(expires, request.id, self._async_expire_due))

        if request.status == PAUSED:
            if request.paused_until:
                until = local_datetime(request.paused_until)
                if until <= now:
                    await self._async_resume(request)
                    return
                unsubs.append(self._at(until, request.id, self._async_resume_due))
            return

        # Stored by an older version, it may not be accepted any more: found now,
        # the request is paused and reported instead of failing when it fires.
        _parsed_recurrence(request)

        # An armed request is checked in full only when it fires: at startup
        # some entities may not be there yet.
        if request.conditions:
            conditions = await condition_helper.async_validate_conditions_config(
                self.hass, cv.CONDITIONS_SCHEMA(deepcopy(request.conditions))
            )
            self._checkers[
                request.id
            ] = await condition_helper.async_conditions_from_config(
                self.hass,
                cast(list[ConfigType], conditions),
                _LOGGER,
                f"{DOMAIN} {request.id}",
            )

        if request.triggers:
            await self._async_attach(request, unsubs)
        else:
            self._arm_schedule(request, unsubs, startup)

    async def _async_attach(
        self, request: Request, unsubs: list[CALLBACK_TYPE]
    ) -> None:
        triggers = await trigger_helper.async_validate_trigger_config(
            self.hass, cv.TRIGGER_SCHEMA(deepcopy(request.triggers))
        )

        async def _triggered(
            run_variables: dict[str, Any], context: Context | None = None
        ) -> None:
            await self._async_fire(request.id, run_variables)

        unsub = await trigger_helper.async_initialize_triggers(
            self.hass,
            triggers,
            _triggered,
            DOMAIN,
            f"request {request.id}",
            _LOGGER.log,
        )
        if unsub is None:
            raise RequestError("The triggers could not be set up")
        unsubs.append(unsub)

    def _arm_schedule(
        self, request: Request, unsubs: list[CALLBACK_TYPE], startup: bool
    ) -> None:
        now = dt_util.now()
        if startup and request.next_fire:
            due = local_datetime(request.next_fire)
            if due <= now:
                if now - due <= self._grace:
                    unsubs.append(
                        self._at(
                            now + timedelta(seconds=1),
                            request.id,
                            self._async_schedule_due,
                        )
                    )
                    return
                request.last_error = "missed"
                self._notify(request, "missed")
                request.next_fire = None
                if request.at:
                    self._finish(request, EXPIRED)
                    return
        if request.next_fire is None or local_datetime(request.next_fire) <= now:
            request.next_fire = self._next_fire(request, now)
        if request.next_fire is None:
            self._finish(request, DONE if request.run_count else EXPIRED)
            return
        unsubs.append(
            self._at(
                local_datetime(request.next_fire),
                request.id,
                self._async_schedule_due,
            )
        )

    def _next_fire(self, request: Request, now: datetime) -> str | None:
        if request.at:
            at = local_datetime(request.at)
            return request.at if at > now else None
        recurrence = _parsed_recurrence(request)
        after = now
        if request.not_before:
            after = max(now, local_datetime(request.not_before) - timedelta(seconds=1))
        moment = recurrence.next_time(after) if recurrence else None
        return moment.isoformat() if moment else None

    def _at(
        self, moment: datetime, request_id: str, action: Callable[[str], Any]
    ) -> CALLBACK_TYPE:
        async def _due(now: datetime) -> None:
            await action(request_id)

        return async_track_point_in_time(self.hass, _due, moment)

    async def _async_expire_due(self, request_id: str) -> None:
        async with self._lock:
            request = self.requests.get(request_id)
            if request and request.status in OPEN_STATES:
                self._expire(request)
                await self._async_save()

    async def _async_resume_due(self, request_id: str) -> None:
        async with self._lock:
            request = self.requests.get(request_id)
            if request and request.status == PAUSED:
                try:
                    await self._async_resume(request)
                except Exception as err:
                    _LOGGER.exception("Cannot resume request %s", request.id)
                    self._stop_with_error(request, str(err))
                await self._async_save()

    async def _async_schedule_due(self, request_id: str) -> None:
        await self._async_fire(request_id, {"trigger": {"platform": "schedule"}})

    # Running

    async def _async_fire(self, request_id: str, run_variables: dict[str, Any]) -> None:
        async with self._lock:
            request = self.requests.get(request_id)
            if self._stopped or request is None or request.status != ACTIVE:
                return
            if request_id in self._judging:
                return
            due = request.next_fire
            before = request.as_dict()
            actions = await self._async_should_run(request, run_variables)
            if actions is None or not request.ai_condition:
                await self._async_commit(request, actions, due, before, run_variables)
                return
            self._judging.add(request_id)
        try:
            holds = await self._async_judge(request)
            async with self._lock:
                # Changed, paused or gone while the model was thinking.
                if (
                    self._stopped
                    or self.requests.get(request_id) is not request
                    or request.status != ACTIVE
                ):
                    await self._async_save()
                    return
                # The world may have moved on too: check again.
                actions = (
                    await self._async_should_run(request, run_variables)
                    if holds
                    else None
                )
                await self._async_commit(request, actions, due, before, run_variables)
        finally:
            self._judging.discard(request_id)

    async def _async_commit(
        self,
        request: Request,
        actions: list[Any] | None,
        due: str | None,
        before: dict[str, Any],
        run_variables: dict[str, Any],
    ) -> None:
        """Record a firing and start its actions, if there are any to run."""
        if actions is not None and request.skip_next:
            request.skip_next = False
            actions = None
        if request.status == ACTIVE:
            if actions is not None:
                now = dt_util.now()
                self._recent_runs.setdefault(request.id, []).append(now)
                request.run_count += 1
                request.last_run = now.isoformat()
                request.last_error = None
                if request.max_runs and request.run_count >= request.max_runs:
                    self._finish(request, DONE)
            if request.status == ACTIVE and request.scheduled:
                self._advance(request, due)
        # Most ignored firings change nothing: spare the storage.
        if request.as_dict() != before:
            await self._async_save()
        if actions is not None:
            script = script_helper.Script(
                self.hass,
                actions,
                f"{DOMAIN} {request.id}",
                DOMAIN,
                logger=_LOGGER,
            )
            self._scripts[request.id] = script
            self.hass.async_create_background_task(
                self._async_run(request, script, run_variables),
                f"{DOMAIN} run {request.id}",
            )

    async def _async_should_run(
        self, request: Request, run_variables: dict[str, Any]
    ) -> list[Any] | None:
        """Return the actions to run now, or None if this firing is ignored."""
        now = dt_util.now()
        if request.not_before and now < local_datetime(request.not_before):
            return None
        recurrence = _parsed_recurrence(request)
        if (
            recurrence
            and not request.scheduled
            and not recurrence.in_window(dt_util.as_local(now))
        ):
            return None
        wait = timedelta(seconds=max(request.cooldown, MIN_COOLDOWN_SECONDS))
        if request.last_run and now - local_datetime(request.last_run) < wait:
            return None
        if request.id in self._scripts:
            _LOGGER.info("Request %s is still running, not started again", request.id)
            return None
        if (checker := self._checkers.get(request.id)) and not checker.async_check(
            variables=run_variables
        ):
            return None
        recent = [
            moment
            for moment in self._recent_runs.get(request.id, [])
            if now - moment < timedelta(hours=1)
        ]
        self._recent_runs[request.id] = recent
        if len(recent) >= MAX_RUNS_PER_HOUR:
            self._stop_with_error(
                request, f"it ran {MAX_RUNS_PER_HOUR} times in an hour"
            )
            return None
        try:
            _, _, actions = await self._async_prepare(request)
        except Exception as err:  # noqa: BLE001 - any failure stops the request
            self._stop_with_error(request, str(err))
            return None
        return actions

    # AI steps

    def _take_ai_call(self, request: Request) -> bool:
        """Count one call to a model, or refuse it past the daily limit."""
        today = dt_util.now().date().isoformat()
        if self._ai_usage["day"] != today:
            self._ai_usage = {"day": today, "calls": 0}
        if self.ai.daily_limit and self._ai_usage["calls"] >= self.ai.daily_limit:
            self._notify(request, "ai_limit")
            return False
        self._ai_usage["calls"] += 1
        return True

    async def _async_ask(self, request: Request, text: str, *, act: bool) -> Any:
        if not self._take_ai_call(request):
            raise RequestError("The daily limit of AI calls is reached")
        return await async_run_step(
            self.hass,
            self.policy,
            self.ai,
            summary=request.summary,
            text=text,
            act=act,
            user_id=request.requested_by,
        )

    async def _async_judge(self, request: Request) -> bool:
        """Ask the model whether the AI condition holds; a failure means no."""
        now = dt_util.now()
        # The cooldown also spaces the questions, to spare calls.
        if (
            request.cooldown
            and request.last_answer
            and now - local_datetime(request.last_answer["at"])
            < timedelta(seconds=request.cooldown)
        ):
            return False
        try:
            verdict = await self._async_ask(
                request, cast(str, request.ai_condition), act=False
            )
        except Exception as err:  # noqa: BLE001 - recorded on the request
            _LOGGER.warning("Cannot judge request %s: %s", request.id, err)
            request.last_error = str(err) or type(err).__name__
            if not isinstance(err, RequestError):
                self._notify(request, "failed", error=request.last_error)
            return False
        request.last_answer = {
            "at": now.isoformat(),
            "answer": verdict["answer"],
            "reason": str(verdict.get("reason", "")),
        }
        return bool(verdict["answer"])

    async def async_ai_action(self, context: Context, instructions: str) -> str:
        """Carry out the AI action of the running request that calls it."""
        if (request := self._run_contexts.get(context.id)) is None:
            raise RequestError("This action only works inside a Whenever request")
        result = await self._async_ask(request, instructions, act=True)
        report = str(result.get("report", ""))
        request.last_report = report
        await self._async_save()
        if not result["done"]:
            raise RequestError(report or "The AI action was not carried out")
        return report

    def _advance(self, request: Request, due: str | None) -> None:
        """Arm the next occurrence of a scheduled request."""
        now = dt_util.now()
        if due:
            now = max(now, local_datetime(due))
        request.next_fire = None if request.at else self._next_fire(request, now)
        if request.next_fire is None:
            self._finish(request, DONE)
            return
        unsubs = self._unsubs.setdefault(request.id, [])
        unsubs.append(
            self._at(
                local_datetime(request.next_fire),
                request.id,
                self._async_schedule_due,
            )
        )

    async def _async_run(
        self,
        request: Request,
        script: script_helper.Script,
        run_variables: dict[str, Any],
    ) -> None:
        context = Context(user_id=request.requested_by)
        self._run_contexts[context.id] = request
        try:
            await script.async_run(run_variables, context=context)
        except Exception as err:  # noqa: BLE001 - recorded on the request
            _LOGGER.warning("Request %s failed: %s", request.id, err)
            current = self.requests.get(request.id)
            if current:
                current.last_error = str(err) or type(err).__name__
                self._notify(current, "failed", error=current.last_error)
                await self._async_save()
        finally:
            del self._run_contexts[context.id]
            if self._scripts.get(request.id) is script:
                del self._scripts[request.id]
            await script.async_unload()

    async def _async_stop_script(self, request_id: str) -> None:
        if script := self._scripts.pop(request_id, None):
            await script.async_stop()

    # Ending

    def _expire(self, request: Request) -> None:
        if not request.run_count:
            self._notify(request, "expired")
        self._finish(request, EXPIRED)

    def _stop_with_error(self, request: Request, error: str) -> None:
        request.status = PAUSED
        request.paused_until = None
        request.next_fire = None
        request.last_error = error
        self._disarm(request.id)
        self._notify(request, "stopped", error=error)

    def _finish(self, request: Request, status: str) -> None:
        request.status = status
        request.finished = dt_util.now().isoformat()
        request.next_fire = None
        request.paused_until = None
        self._disarm(request.id)
        self._recent_runs.pop(request.id, None)
        finished = sorted(
            (r for r in self.requests.values() if r.status not in OPEN_STATES),
            key=lambda r: r.finished or "",
        )
        for old in finished[:-KEEP_FINISHED]:
            del self.requests[old.id]

    @callback
    def _notify(self, request: Request, key: str, **values: str) -> None:
        language = self.hass.config.language.split("-")[0]
        messages = _MESSAGES.get(language, _MESSAGES["en"])
        persistent_notification.async_create(
            self.hass,
            f"**{request.summary}**\n\n{messages[key].format(**values)}",
            title="Whenever",
            notification_id=f"{DOMAIN}_{request.id}",
        )
