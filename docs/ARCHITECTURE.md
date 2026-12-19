# ClaudeDive architecture

ClaudeDive is an independent, open-source desktop agent for Windows in the
spirit of OpenAI's Skydive, driven by **Claude Code**. You say "Claude, ..." or
press a shortcut, and Claude Code (signed in with your own account, model
`claude-opus-5-5` by default) sees your screen and clicks, types, scrolls, or
points things out, while you watch and can stop it at any moment.

It is not affiliated with Anthropic or OpenAI.

## Processes

```
┌────────────── claudedive app (PySide6, one process) ──────────────┐
│ ui/pill      top-centre panel with the mascot, status, text input │
│ ui/overlay   click-through full-screen layer: agent pointer,      │
│              captions, circles/boxes/arrows/labels                │
│ ui/confirm   Allow / Deny card for risky steps                    │
│ ui/tray      tray icon and menu                                   │
│ voice        always-on local wake word "claude" + speech-to-text  │
│ brain        starts `claude -p` (Claude Code) per task            │
│ ipc server   127.0.0.1:<random port>, bearer token                │
└───────────────▲──────────────────────────────┬────────────────────┘
                │ HTTP (pointer, caption,      │ spawns
                │ confirm, stop flag)          ▼
┌───────────────┴──────────────┐      ┌──────────────────────┐
│ claudedive mcp (stdio server)│◄─────│ Claude Code (claude) │
│ screenshot / click / type …  │ MCP  │ plans and calls tools│
└──────────────────────────────┘      └──────────────────────┘
```

No API key is used. The model call is made by the `claude` CLI with the
user's existing Claude Code sign-in.

## Package layout and owners

| Path | What |
| --- | --- |
| `claudedive/config.py` | Settings dataclass, load/save |
| `claudedive/ipc.py` | App-side control server and `AppClient` |
| `claudedive/safety.py` | Risk rules, stop flag |
| `claudedive/desktop/screen.py` | Screen capture |
| `claudedive/desktop/input.py` | Mouse and keyboard through `SendInput` |
| `claudedive/desktop/windows.py` | Active window, open app/URL |
| `claudedive/mcp_server.py` | MCP tools Claude Code calls |
| `claudedive/brain.py` | Runs Claude Code for a task |
| `claudedive/prompts.py` | System prompt for the agent |
| `claudedive/cli.py`, `__main__.py` | `claudedive`, `claudedive run`, `claudedive doctor`, `claudedive mcp` |
| `claudedive/voice/` | Microphone, wake word, speech-to-text |
| `claudedive/ui/` | Pill, overlay, pointer, confirm card, tray, settings, assets |
| `claudedive/app.py` | Wires UI, voice, brain and ipc together |

## Contract (exact names; every module must follow it)

Data folder: `Path.home() / ".claudedive"` (never `%APPDATA%`).

### `claudedive.config`

```python
DATA_DIR: Path                      # ~/.claudedive
@dataclass
class Settings:
    model: str = "claude-opus-5-5"
    wake_word: str = "claude"
    always_listen: bool = True      # microphone on from start, local only
    hotkey: str = "ctrl+shift+space"
    pointer_speed: float = 1.0      # 0.25 slow .. 4.0 instant
    confirm_risky: bool = True
    caption_seconds: float = 6.0
    annotation_seconds: float = 12.0  # marks on screen remove themselves
    stt_model: str = "vosk-model-small-en-us-0.15"
    max_screenshot_width: int = 1568
    claude_path: str = ""           # empty = find `claude` on PATH
    custom_instructions: str = ""
def load_settings() -> Settings
def save_settings(s: Settings) -> None
```

### `claudedive.ipc`

Runtime file `DATA_DIR / "runtime.json"`: `{"port": int, "token": str, "pid": int}`,
written by the app at start, removed at exit. All requests are
`POST http://127.0.0.1:<port>/<name>` with JSON and `Authorization: Bearer <token>`.
The server binds to 127.0.0.1 only and rejects a missing or wrong token (401).

| Endpoint | Request | Reply |
| --- | --- | --- |
| `/pointer` | `{"x": int, "y": int, "action": "move"\|"click"\|"double"\|"right"\|"drag"\|"scroll"\|"type"}` (real screen pixels) | `{"ok": true}` after the pointer animation has arrived |
| `/caption` | `{"text": str}` | `{"ok": true}` |
| `/annotate` | `{"shape": "circle"\|"box"\|"arrow"\|"label", "x": int, "y": int, "w": int, "h": int, "x2": int, "y2": int, "text": str}` | `{"ok": true, "id": int}` |
| `/clear` | `{}` | `{"ok": true}` |
| `/confirm` | `{"summary": str, "x": int\|null, "y": int\|null}` | `{"allowed": bool}` (blocks until the user answers; 60 s timeout = denied) |
| `/status` | `{}` | `{"stop": bool, "user_active": bool}` |
| `/state` | `{"state": "idle"\|"listening"\|"thinking"\|"acting"\|"paused"\|"waiting"}` | `{"ok": true}` |

```python
class ControlServer:                 # app side; handlers are plain callables
    def __init__(self, handlers: dict[str, Callable[[dict], dict]]): ...
    def start(self) -> None          # background thread, writes runtime.json
    def stop(self) -> None
class AppClient:                     # MCP-server side
    @classmethod
    def connect(cls) -> "AppClient"  # reads runtime.json; .connected False if no app
    connected: bool
    def call(self, name: str, payload: dict, timeout: float = 5.0) -> dict
    # when not connected: pointer/caption/annotate/clear/state are no-ops,
    # status returns {"stop": False, "user_active": False}, confirm returns {"allowed": False}
```

### `claudedive.safety`

```python
def classify(action: str, text: str = "", target: str = "") -> tuple[bool, str]
    # (needs_confirmation, reason). action is the MCP tool name.
```

Needs confirmation: typing or pressing Enter right after text that looks like
sending/posting/paying/deleting, key chords such as `alt+f4`, `shift+delete`,
`ctrl+w` on unsaved work, `win+r`, anything typed into a terminal or Run box,
`open_app` of a shell, and any step the model itself marks `risky=True`.
The model is told to set `risky=True` for send, post, buy, pay, delete,
install, uninstall, sign in, change settings and anything irreversible.
Passwords, card numbers and one-time codes are never typed: the tool refuses.

### `claudedive.desktop`

```python
# screen.py
@dataclass
class Shot: jpeg: bytes; width: int; height: int; scale: float; left: int; top: int
def capture(max_width: int = 1568) -> Shot       # primary display; scale = real/shot
def to_real(shot_x: float, shot_y: float, shot: Shot) -> tuple[int, int]
# input.py  (all coordinates are real screen pixels; process is per-monitor DPI aware)
def move(x: int, y: int) -> None
def click(x: int, y: int, button: str = "left", count: int = 1) -> None
def drag(x1: int, y1: int, x2: int, y2: int) -> None
def scroll(x: int, y: int, dx: int = 0, dy: int = 0) -> None   # dy>0 = down, in notches
def type_text(text: str) -> None                 # unicode, paced
def press(chord: str) -> None                    # "ctrl+s", "enter", "alt+tab"
# windows.py
def active_window() -> dict                      # {"title": str, "exe": str}
def open_target(target: str) -> str              # app name, path or URL via the shell
```

Real input restores the user's own pointer position after a click so the user
keeps their mouse (Skydive moves "its own cursor").

### `claudedive.mcp_server`  (`claudedive mcp`, server name `claudedive`)

Tools (coordinates are in the pixels of the **latest screenshot**):

| Tool | Arguments | Result |
| --- | --- | --- |
| `screenshot` | – | image + `{"width","height","active_window"}` |
| `click` | `x, y, button="left", double=False, risky=False, why=""` | text + fresh screenshot |
| `drag` | `x1, y1, x2, y2, risky=False, why=""` | text + fresh screenshot |
| `type_text` | `text, submit=False, risky=False, why=""` | text + fresh screenshot |
| `press_keys` | `keys, risky=False, why=""` | text + fresh screenshot |
| `scroll` | `x, y, direction, amount=3` | text + fresh screenshot |
| `open_app` | `target, risky=False` | text + fresh screenshot |
| `wait` | `seconds` (max 10) | fresh screenshot |
| `point_at` | `x, y, label=""` | text ("show me" mode: moves the pointer, no click) |
| `annotate` | `shape, x, y, w=0, h=0, x2=0, y2=0, text=""` | text |
| `clear_annotations` | – | text |
| `say` | `text` | text (shown as an on-screen caption) |

Every acting tool, in order: (1) `AppClient.call("status")`; if `stop` return
"Stopped by the user" and do nothing; if `user_active` wait until the user
is idle (max 30 s). (2) `safety.classify`; if confirmation is needed call
`/confirm` and return "The user declined" on no. (3) `/pointer` to animate the
on-screen pointer. (4) do the input. (5) wait for the screen to settle (two
equal small captures, max 1.5 s) and return a fresh screenshot.

### `claudedive.brain`

```python
@dataclass
class Event: kind: str; text: str = ""; data: dict | None = None
    # kind: "start" | "text" | "tool" | "done" | "error" | "stopped"
class Brain:
    def __init__(self, settings: Settings): ...
    def run(self, task: str, on_event: Callable[[Event], None], context: dict | None = None) -> None
        # blocking; call from a worker thread. Continues the same Claude Code
        # session for follow-ups within 10 minutes (--resume).
    def stop(self) -> None            # kills the claude process tree
    @property
    def busy(self) -> bool
def find_claude(settings: Settings) -> str | None
```

Runs: `claude -p <task> --model <model> --output-format stream-json --verbose
--mcp-config <temp json> --strict-mcp-config --allowedTools mcp__claudedive__*
--append-system-prompt <prompts.SYSTEM>` with built-in tools disabled, so the
agent can only use the ClaudeDive tools. The MCP config launches
`<this python> -m claudedive mcp`.

### `claudedive.voice`

```python
class Listener:
    def __init__(self, settings: Settings,
                 on_wake: Callable[[], None],
                 on_partial: Callable[[str], None],
                 on_command: Callable[[str], None],
                 on_level: Callable[[float], None] | None = None): ...
    def start(self) -> None           # background thread; never raises if no mic
    def stop(self) -> None
    def set_muted(self, muted: bool) -> None
    def listen_now(self) -> None      # hotkey: skip the wake word once
    @property
    def available(self) -> bool       # False when no microphone or model
def ensure_model(name: str, progress: Callable[[float], None] | None = None) -> Path
```

Audio never leaves the computer and is never written to disk. While idle only
a tiny keyword grammar runs (wake word); after the wake word the words that
follow, up to a pause, are the command. Saying the wake word while a task is
running sends the new words as a follow-up; "Claude, stop" stops.

### `claudedive.ui`

```python
class Pill(QWidget)          # top centre. set_state(str), set_text(str), set_level(float); signal submitted(str), stop_clicked(), mic_toggled(bool)
class Overlay(QWidget)       # click-through. move_pointer(x, y, action, done_cb), caption(text), annotate(...)->int, clear(), hide_pointer()
class ConfirmCard(QWidget)   # ask(summary, x, y, cb: Callable[[bool], None])
class Tray(QSystemTrayIcon)
```

All ClaudeDive windows are excluded from screen capture
(`SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)`), so the model never
sees them.

Look: warm Claude palette. Coral `#D97757`, cream `#F5F0E8`, ink `#1F1E1D`.
The agent pointer is a coral arrow with a small rotating spark and a soft
trail; it pulses on click. The mascot is a fan-made pixel drawing of the
Claude Code terminal figure, in coral.

## Stop and safety rules

- Esc twice within 1 second, the Stop button, the hotkey again, or saying
  "Claude, stop" stops the task and kills the Claude Code process.
- Moving the mouse or typing pauses the agent until the user is idle for 1.5 s.
- Risky steps wait for Allow/Deny.
- Screenshots and audio are never saved. Screenshots go only to Claude Code.
