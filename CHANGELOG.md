# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[semantic versioning](https://semver.org/).

## [Unreleased]

### Added

- Whisper (`faster-whisper`, local) writes the spoken command; Vosk only spots
  the wake word and shows the live text.
- `run_command` (PowerShell, with confirmation for risky commands),
  `list_windows`, `focus_window` and `read_window` (real controls of the
  focused window through UI Automation).
- `window` argument on `type_text` and `press_keys`: nothing is typed when
  another window has the focus.
- On-screen marks remove themselves after `annotation_seconds`.
- `claudedive control` window (Start, Restart, Stop), `start`/`stop`/`restart`/
  `status` commands, `shortcuts install` and `startup on`.

### Changed

- One Claude Code process stays open between tasks (`keep_session`): tasks
  start in about a second, and a change spoken mid-task is handed to the
  running task instead of restarting it.
- Faster: low effort by default, smaller screenshots, shorter settle and
  pointer times, no screenshot after steps that do not need one, and only
  mouse and keyboard steps wait for the user's hands to be still (0.5 s).
- The microphone stays open while a task runs and for a short time after it,
  so changes and follow-ups need no wake word. A question from Claude waits
  for the answer.

- The agent's instructions now prefer commands, then window controls, then
  screenshots, and no longer assume a standard Windows desktop.
- The mascot is a fan drawing of the Claude Code terminal figure.

## [0.1.0] - 2026-12-19

First public, experimental release.

### Added

- Top-centre pill with the ClaudeDive mascot, status (idle, listening,
  thinking, acting, paused, waiting), text input, microphone toggle and Stop.
- Always-on local wake word "Claude" and offline speech-to-text (Vosk,
  `vosk-model-small-en-us-0.15`, downloaded on first run). Audio is never
  saved or sent.
- Global hotkey Ctrl+Shift+Space to type a request (or stop a running task).
- Claude Code integration: each task runs `claude -p` with the user's own
  sign-in (default model `claude-opus-5-5`), in a tools-only session limited to
  the ClaudeDive MCP tools. Follow-ups within 10 minutes continue the session.
- MCP tools: `screenshot`, `click`, `drag`, `type_text`, `press_keys`,
  `scroll`, `open_app`, `wait`, `point_at`, `annotate`, `clear_annotations`, `say`.
- Click-through overlay with the animated coral agent pointer, captions, and
  circle / box / arrow / label annotations ("show me" mode).
- Allow / Deny confirmation card for risky steps; 60-second timeout denies.
- Refusal to type passwords, card numbers and one-time codes.
- Stop with Esc twice, the Stop button, the hotkey or "Claude, stop";
  automatic pause while the user moves the mouse or types.
- Loopback-only, token-protected control channel between the app and the
  MCP server.
- ClaudeDive windows excluded from screen capture.
- Tray icon with mute and settings; settings in `~/.claudedive/settings.json`.
- `claudedive`, `claudedive run`, `claudedive doctor` and `claudedive mcp`
  commands.
- Repository safety check (`scripts/check_repo_safety.py`) and Windows CI.

### Known limitations

- Windows only; primary display only.
- Screenshots per step, not live video.
- No spoken replies and no memory yet.
