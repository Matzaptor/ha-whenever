# Changelog

Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.1.1] - 2026-12-26

### Security

- A script was not followed into the scripts it calls as `action: script.name`, so a request
  could run a script that reached a lock, an alarm panel or an excluded entity. Lock and alarm
  actions and `scene.apply` inside scripts are now found too. Update from 0.1.0.

## [0.1.0] - 2026-12-26

### Added

- First release: requests with triggers, conditions, dates and recurrences, tools for the
  conversation agent, actions and a to-do list, bounded by allow lists.
