# Changelog

Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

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
