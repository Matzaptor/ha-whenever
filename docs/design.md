# Design

## Pieces

| File | Role |
|---|---|
| `policy.py` | Allow lists. Pure checks on the raw JSON of a request |
| `schedule.py` | Recurrence rules |
| `engine.py` | Storage, lifecycle, triggers, running the actions |
| `llm.py` | Tools for the Assist API |
| `services.py`, `todo.py` | The same operations as actions and as a list |

Triggers, conditions and actions are run by Home Assistant's own helpers, so they behave as
in automations.

## Allow lists, not block lists

Exposure to Assist bounds entities only. Many actions have no entity (`shell_command`,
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

## Lifecycle

`active` and `paused` are open; `done`, `expired` and `cancelled` are finished, and the latest
30 are kept. A request that cannot run safely is paused and reported, never silently dropped.

## Choices

- Triggers are attached after Home Assistant has started, like automations.
- One run of a request at a time.
- A request counts a run when it starts, so a one-off is never run twice.
- Voice requests have no user: they are shared by the household.
