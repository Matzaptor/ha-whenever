# Changelog

Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [1.3.1] - 2026-12-31

### Fixed

- An AI action could not read what a script it ran answered, such as that it had not started.

## [1.3.0] - 2026-12-31

### Added

- AI condition (`ai_condition`): a question in plain words that a model answers when the
  request fires, after the other conditions.
- AI action (`whenever.ai_action`): a step carried out by a model, which reports whether it
  could.
- Options for them: the AI Task entity, scripts the model may read with and a maximum number
  of calls per day.

### Changed

- The entity search no longer shows the state of excluded entities.

## [1.2.0] - 2026-12-31

### Added

- *Allowed entities*: an optional allow list of what requests may name.
- *Protections for unattended runs*: switch it off to let the agent schedule whatever it can do
  now, locks, alarm panels and openings included.

### Changed

- A request written with `whenever.create` is no longer held to the rules of the agent: it
  reaches what the user can, as an automation does. Requests already stored keep those rules.
- *Excluded entities* are hidden from triggers and conditions too, not only from actions. A
  stored request that watches one is paused when it next fires.

## [1.1.0] - 2026-12-31

### Added

- When the conversation agent creates a request that would run at the same moment as a saved
  one, on the same entity or script, nothing is saved until the user decides what to do.

### Fixed

- The model is told that a trigger fires only on a change and that conditions are checked only
  at that moment, so "once X is so, after 12:00" also gets a time trigger.
- The to-do list shows `not_before`, `cooldown` and `skip_next`: without them a request looked
  valid from the start, and a run about to be skipped looked due.
- A change that would end a request at once (a past `at`, a schedule that never occurs, a
  `max_runs` already reached) is refused instead of ending it without a word.
- A request with `at` before `not_before` is refused: it ended without ever running.
- A trigger that leads to nothing no longer writes the storage.
- `stop` with `error: true` is refused in a new or changed request: Home Assistant swallows it,
  so the run counted as a success.

## [1.0.0] - 2026-12-29

First stable release. It works as 0.2.2 does.

### Changed

- Whenever is in the default list of the Marketplace (HACS): install it by searching for it,
  without adding a custom repository.

## [0.2.2] - 2026-12-29

### Security

- A recurrence could freeze the whole of Home Assistant: with `INTERVAL=0` the search for
  the next date never ended, also after every restart, and a rule that never occurs, such as
  30 February, stopped it for seconds. Both are now refused, and every search looks at a
  fixed number of days. Update from any earlier version.

### Changed

- `BYWEEKNO` and `BYEASTER` are no longer accepted, nor a number before a day in daily and
  weekly rules (`BYDAY=1MO`). A saved request that is no longer accepted is paused and
  reported: create it again.
- `BYDAY=MO,1FR` means every Monday and the first Friday, as the standard says.

## [0.2.1] - 2026-12-26

### Fixed

- A conversation agent could save a request that never fired, asking a state to change
  directly when devices pass through others (a robot goes cleaning, returning, docked). The
  tool now explains it.

## [0.2.0] - 2026-12-26

### Added

- Trusted scripts option: scripts that requests may run although what they contain is not
  allowed. Off by default.

## [0.1.1] - 2026-12-26

### Security

- A script was not followed into the scripts it calls as `action: script.name`, so a request
  could run a script that reached a lock, an alarm panel or an excluded entity. Lock and alarm
  actions and `scene.apply` inside scripts are now found too. Update from 0.1.0.

## [0.1.0] - 2026-12-26

### Added

- First release: requests with triggers, conditions, dates and recurrences, tools for the
  conversation agent, actions and a to-do list, bounded by allow lists.
