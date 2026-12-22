# Changelog

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), the version numbers follow
[semantic versioning](https://semver.org/).

## [0.2.0] - 2026-12-22

Rewritten from scratch in Rust. One program of about 4 MB instead of a Python environment with Qt.

### Added

- Choose the model in the bar, the tray menu, or with `claudedive model`.
- `act`: several steps in one call, addressed by the names of real controls. `choose` picks an entry
  of a dropdown without looking at the opened list. A form with five fields takes one call.
- `wait_for`, so Claude does not have to look again and again until something has loaded.
- Spoken replies through the voice of Windows.
- `remember`: preferences in a text file you can read and edit. Always asks first.
- `claudedive history` shows what was done.
- `claudedive mcp` works without the app, for your own Claude Code sessions.
- Whisper is now an optional download through `claudedive voice install`.
- Several displays (tested with one so far).

### Changed

- The wake word is found by the recogniser of Windows. Nothing has to be downloaded to start.
- Claude Code gets a short prompt of its own instead of the one for programming, and none of your
  settings, hooks and MCP servers.
- After a step, Claude is told what changed on screen. Before, it got a new screenshot.
- Commands that are too long for the Allow card are not run. Before, the end could be cut off.

### Fixed

- **Password fields are now recognised as such** and never typed into. Version 0.1 only looked at the
  window title and asked, although its documentation said "never typed".
- The token between the parts of the app is no longer written to disk.
- The documentation of 0.1 said Claude had no way to run commands. It had one, and it still has:
  `run_command`. It can be switched off now with `allow_commands`.

### Removed

- The Python package, the control window and the shortcuts command. The old version is in the
  `python` branch.

## [0.1.0] - 2026-12-19

First version, in Python.
