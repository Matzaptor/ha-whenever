# Whenever

Ask your Home Assistant conversation agent for things to happen later, by voice or text:

> When I get home, remind me to feed the fish, unless I already did.
> Every weekday at 8, raise the living room blind.
> If the front door stays open for 10 minutes, tell me on my phone.

Then list, pause, change and cancel those requests by talking. Each one is a set of
Home Assistant triggers, conditions and actions, kept across restarts.

When a sentence cannot be turned into those, a model can be asked at the moment the request
fires:

> At noon, mop the bathrooms only if this morning's vacuuming there went well.

## Requirements

- Home Assistant 2026.11.0 or later.
- A conversation agent based on a language model with **Control Home Assistant** enabled
  (the Assist API).

## Installation

[![Open your Home Assistant instance and open this repository.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=Matzaptor&repository=ha-whenever&category=integration)

Use the button above, or:
1. Go to **Settings > Marketplace** (HACS), search for **Whenever** and open it.
2. Select **Install** and restart Home Assistant.
3. **Settings > Devices & services > Add integration > Whenever**.

Expose to Assist the entities that requests may use. That is all: the agent now has the
tools.

## What a request can do

| Part | What it accepts |
|---|---|
| Triggers | State, numeric state, zone, time, sun, calendar, event, tag, Home Assistant start |
| Conditions | State, numeric state, time, sun, zone, `and`, `or`, `not` |
| One date | `at`: a local date and time |
| Recurrence | An `rrule` (daily to yearly, with `INTERVAL`, `WKST`, `BYMONTH`, `BYMONTHDAY`, `BYYEARDAY`, `BYDAY`, `BYSETPOS`) with a time, or limiting the days on which triggers count; excluded dates; time windows |
| Limits | Number of runs, cooldown, start and expiry dates |
| Actions | Actions on exposed entities, notifications, announcements, delays, `if`, `choose`, `repeat`, `parallel`, waits |

Something that happens once is the default; a recurrence repeats until cancelled.

## AI steps

They need an [AI Task](https://www.home-assistant.io/integrations/ai_task/) entity, from
the integration of your model provider or a local one.

| Step | Written as | What the model does |
|---|---|---|
| AI condition | `ai_condition: "Did the washing finish well?"` | Answers yes or no, asked only when the other conditions are true. It can only read |
| AI action | `whenever.ai_action` with `instructions` | Decides and acts, then reports done or not done |

- The model sees neither your conversation nor the system prompt of your assistant: the
  request must say everything. The agent is told so.
- It reads what is exposed to Assist and within the settings: states and history. To read
  more, such as a report that a script builds, list that script under *Scripts AI steps may
  read with*.
- It acts with the reach of the agent, whoever wrote the request, because at that moment the
  model is the writer. It cannot create or change requests.
- Nobody can answer it. If it cannot do something, it says so: the request fails and you are
  notified. What it already did stays done.
- The last answer, or report, is kept on the request.

**Cost.** Each AI step calls the model, usually more than once while it looks things up. The
agent warns you when a trigger may fire often; with a local model, tell it in its system
prompt that the model is free. *Maximum AI calls per day* bounds the total, and the cooldown
of a request also spaces its questions. A normal condition, or a script that answers, costs
nothing.

## Safety

Two things decide what a request reaches.

**The settings bound everybody.** Whenever reaches everything, or only *Allowed entities* when
you list some, and never *Excluded entities*.

**Who wrote the request only narrows that.**

| Written by | Reaches |
|---|---|
| The conversation agent | Entities exposed to Assist, through allow lists of actions |
| An administrator, or an automation, with `whenever.create` | Any action, trigger and condition, as in an automation |
| Another user, with `whenever.create` | Any action, checked by Home Assistant when it runs; the triggers and conditions of the agent |

The rights of whoever last wrote the actions apply: when the agent changes anything but the
summary, the request drops to the agent's reach, or the change is refused.

In every request entities are named one by one, without areas, devices or labels, there are no
templates, and the limits on loops and frequency apply.

A request written by a language model is checked against **allow lists**:

- Actions reach only entities exposed to Assist.
- Actions without a target entity, such as `shell_command`, `mqtt.publish`, `homeassistant.stop`
  or firing events, are refused.
- Notifications carry only a title and a message; phone app commands are refused.
- No webhook or conversation triggers.

And, while *Protections for unattended runs* is on:

- Locks and alarm panels can never be acted on, not even through a group, script or scene,
  unless you mark that script as trusted.
- Doors, gates, garages and windows can be closed but not opened, unless you allow it.

Switch it off to let the agent schedule whatever it can do now. A request runs with nobody
watching: what is exposed can then happen while you are away or asleep.

Everything is checked again before each run: hiding or excluding an entity stops the requests
that use it. A request running more than 20 times in an hour is paused. Actions run as the user
who asked, so Home Assistant permissions apply.

A script you expose that calls `whenever.create` passes your rights on: whatever it forwards is
written as if by you. That is a way to hand the agent more, if you want to.

**What these checks do not cover.** Read this before exposing entities:

- Scripts are followed through the entities they name and the scripts they call. What a script
  does through templates, areas, labels, devices or actions without entities is not checked,
  nor is what it sets off in your automations.
- A switch or button that opens a door is just a switch: list it under *Excluded entities*.
- *Allowed* and *Excluded entities* bound what a request names. An action without a target, or
  a template where they are allowed, can still reach anything.
- A cover without a device class is not recognized as a door or a gate.
- An entity that your own automations react to can set off anything they do.
- Voice satellites do not say who is speaking. Requests made by voice belong to the
  household: anyone can list and cancel them, and they run without user permissions.
- People, zones and the sun can be watched even if not exposed, so whoever talks to the
  agent can ask to be told when someone arrives or leaves.

More in [docs/design.md](docs/design.md).

## Options

**Settings > Devices & services > Whenever > Configure**

| Option | Default | Effect |
|---|---|---|
| Allowed entities | none: everything | Requests may name only these, plus people, zones and the sun |
| Excluded entities | none | Never watched or acted on, also not through groups, scripts and scenes. Always wins |
| Protections for unattended runs | on | Keeps the agent from locks, alarm panels and openings |
| AI Task entity for AI steps | the preferred one | The model of AI conditions and actions |
| Scripts AI steps may read with | none | Scripts the model may run to get information. You vouch that they change nothing |
| Maximum AI calls per day | 50 | 0 means no limit |
| Trusted scripts | none | Scripts that may run although their content is not allowed. Their content is not checked: you vouch for it |
| Allow opening doors, gates, garages and windows | off | Lets requests open those covers |
| Watch any entity and use templates | off | Frees triggers and conditions. Whoever talks to the agent can then learn any state, excluded ones too through templates |
| Additional allowed actions | none | Extra `domain.name` actions. Their data is not checked. Never locks or alarms |
| Maximum open requests | 50 | |
| Minutes of delay accepted | 15 | How late a scheduled run missed while off may still happen |

## Managing requests

- **By talking:** "What have you got scheduled?", "Cancel the fish reminder", "Pause it until Monday".
- **Overlaps:** a request that would run at the same moment as a saved one, on the same entity
  or script, is not saved by the agent until you decide: combine them or keep both.
- **To-do list** `todo.whenever`: one item per open request, with its definition. Ticking or
  deleting it cancels the request. You can rename the list.
- **Actions:** `whenever.create`, `list`, `update`, `pause`, `resume`, `skip_next`, `cancel`.

```yaml
action: whenever.create
data:
  summary: Remind me to feed the fish
  triggers:
    - trigger: zone
      entity_id: person.example
      zone: zone.home
      event: enter
  conditions:
    - condition: state
      entity_id: input_boolean.fish_fed
      state: "off"
  actions:
    - action: notify.mobile_app_example
      data:
        message: Feed the fish
```

## Known limits

- What happens while Home Assistant is off is not seen. A missed time runs if it is within
  the accepted delay, otherwise you get a notification.
- A restart interrupts actions that are waiting in a delay.
- The language model composes the request. Read what it saved, especially with small models.
- A model can judge wrongly. Do not leave to an AI step what must not go wrong.

## Removing

Delete the integration in **Settings > Devices & services**: its requests are deleted with it.

## License

[Apache 2.0](LICENSE)
