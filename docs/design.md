# Design

## Pieces

| File | Role |
|---|---|
| `policy.py` | Allow lists. Pure checks on the raw JSON of a request |
| `schedule.py` | Recurrences: times, windows, excluded dates |
| `rrule.py` | Whether a day is part of an `rrule` |
| `engine.py` | Storage, lifecycle, triggers, running the actions |
| `llm.py` | Tools for the Assist API |
| `ai.py` | AI conditions and actions: the tools a model gets when a request fires |
| `tools.py` | The tool class and entity search of the two above |
| `services.py`, `todo.py` | The same operations as actions and as a list |

Triggers, conditions and actions are run by Home Assistant's own helpers, so they behave as
in automations.

## Permissions

The settings give what Whenever reaches: everything, or an allow list, less the excluded
entities. The author of a request only narrows it. `Request.author` is `agent` for the LLM
tools and `user` for the actions, and it follows whoever last wrote: any change by the agent
except the summary makes it `agent`, a change by a user only when it replaces the actions. A
stored request without it counts as `agent`.

A user is not held to the allow lists, as in an automation. The agent is: it writes raw
actions, so without them it could do what it has no tool for. The protections for unattended
runs (openings, locks, alarm panels) are a separate switch: they are stricter than what the
agent can do live, because nobody is there when a request runs.

## Allow lists, not block lists

For the agent, exposure to Assist bounds entities only. Many actions have no entity (`shell_command`,
`mqtt.publish`, events), and `Script.referenced_entities` does not see areas, labels or
templates. So the policy lists what is accepted and refuses everything else:

- the check runs on the stored JSON, before Home Assistant turns strings into templates;
- every action step has exactly one known kind and only its known keys;
- targets are explicit entity ids, and groups, scripts and scenes are followed;
- it runs when a request is saved and again before every run.

A script that must do something otherwise refused, such as a vacuum routine that switches an
alarm to perimeter mode, can be marked as trusted by an administrator: the request may call
it, and its content is not followed. The data passed to it is still checked.

A new action or trigger type is added to the lists only with a test of what it can reach.

## AI steps

They go through AI Task with an API built for the step, not through the conversation agent:
the model gets only those tools, so the permissions are enforced by code and there is no
tool that needs a person. It reads with the reach of the agent and acts through one `do`
tool that runs the same checks as a request written by the agent. The price is that the
model does not have the system prompt of the assistant: whoever writes the request puts in
it what matters.

The condition is a field of the request, not a Home Assistant condition, so that it is asked
last. It is judged outside the lock, and the other checks are repeated afterwards. The action
is a step among the others, so it has an order; it works only from the context of a running
request. Both answer in a structure, so a model that would rather ask a question has to say
it is not done. Calls are counted per day and stored.

## Bounded work

Recurrences are computed in the event loop, so no input may make them run without limit. A rule
only answers whether one day is part of it, and a search walks at most five years of days. A
library that looks for the next occurrence by itself cannot be stopped on a rule that never
matches, so it is used in the tests only, as the reference. A rule with no date in that range is
refused.

## Lifecycle

`active` and `paused` are open; `done`, `expired` and `cancelled` are finished, and the latest
30 are kept. A request that cannot run safely is paused and reported, never silently dropped.

## Choices

- Triggers are attached after Home Assistant has started, like automations.
- One run of a request at a time.
- A request counts a run when it starts, so a one-off is never run twice.
- Voice requests have no user: they are shared by the household.
