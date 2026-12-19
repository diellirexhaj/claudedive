# ClaudeDive

<p align="center">
  <img src="docs/img/pill-idle.png" alt="The ClaudeDive panel at the top of the screen, with the coral mascot" width="520">
</p>

ClaudeDive is an open-source desktop agent for Windows that is driven by
[Claude Code](https://claude.com/claude-code). You say "Claude, ..." or press a
shortcut, and Claude Code looks at your screen and then clicks, types, scrolls,
or points things out for you, while you watch and can stop it at any moment.

It is an independent, Windows-first take on the idea behind OpenAI's Skydive
(see [docs/SKYDIVE.md](docs/SKYDIVE.md) for a feature-by-feature comparison).

> **Not affiliated with Anthropic or OpenAI.** Claude is a trademark of
> Anthropic. Skydive and ChatGPT are trademarks of OpenAI. ClaudeDive is a
> community project; the mascot is a fan-made drawing of the Claude Code
> terminal figure, which belongs to Anthropic.

**Status: early and experimental (0.1.0).** Expect rough edges. Read the
[warning](#read-this-before-you-use-it) below before you use it.

## What it does

- Shows a small panel ("the pill") at the top centre of your screen. Click it
  or press **Ctrl+Shift+Space** and type, or just say **"Claude, ..."**.
- Sends your request and a screenshot of your primary display to Claude Code,
  which you are already signed in to. No API key is needed or used.
- Shows its own coral pointer moving across the screen as it works, plus short
  text captions. Your own mouse pointer stays where you left it.
- Can **do it** ("Claude, open my Downloads folder") or **show you**
  ("Claude, show me where the Wi-Fi settings are"), in which case it points,
  circles or labels things instead of clicking.
- Asks before risky steps such as sending, deleting, paying or installing, with
  an Allow / Deny card.
- Pauses the moment you move the mouse or type, and stops on Esc Esc.

| Idle | Listening | Agent pointer | Confirmation |
| --- | --- | --- | --- |
| ![Pill, idle](docs/img/pill-idle.png) | ![Pill, listening](docs/img/pill-listening.png) | ![Agent pointer](docs/img/pointer.png) | ![Confirmation card](docs/img/confirm.png) |

## Read this before you use it

ClaudeDive **controls your real computer**: it moves a mouse, clicks and types
in whatever is on screen, with your user account's permissions.

- **Watch it while it works. Do not leave it running unattended.**
- **On-screen content can try to mislead the agent.** A web page, e-mail,
  document or chat message can contain text written to trick an AI into doing
  something you did not ask for (this is called *prompt injection*). There is
  no complete defence against this today. Stay in control and deny any
  confirmation you did not expect.
- **Do not use it for banking, payments, passwords or other sensitive
  accounts.** It refuses to type things that look like passwords, card numbers
  or one-time codes, but that check is a heuristic, not a guarantee.
- The model can simply make mistakes: click the wrong thing, misread the
  screen, or misunderstand you.

The full safety model and its limits are in [docs/SAFETY.md](docs/SAFETY.md).

## Requirements

- Windows 10 or 11 (64-bit)
- Python 3.11 or newer
- [Claude Code](https://claude.com/claude-code) CLI installed and signed in
  (running `claude` in a terminal should work without asking you to log in)
- A microphone, if you want to use your voice (optional; typing works without one)

## Install (from source)

```powershell
git clone https://github.com/diellirexhaj/claudedive.git
cd claudedive
python -m venv .venv
.venv\Scripts\activate
pip install -e .
claudedive doctor
claudedive
```

`claudedive doctor` checks that Claude Code is found and signed in, that a
microphone and the offline speech model are available, and that the screen can
be captured. The first start downloads the small offline speech model
(about 40 MB) into `~/.claudedive`.

## How to use it

- **Voice:** say "Claude, open my downloads". The pill shows *Listening* while
  it hears you; when you pause, it starts working.
- **Keyboard:** press **Ctrl+Shift+Space**, type your request, press Enter.
- **Show me instead of do it:** start with "show me", for example
  "Claude, show me where to change the display resolution". It points and
  annotates but does not click.
- **Follow-ups:** while it works or just after, say "Claude, ..." again (or
  type) to steer it. Follow-ups within 10 minutes continue the same Claude Code
  session.
- **Confirmations:** when the Allow / Deny card appears, read the summary.
  If you do nothing for 60 seconds the step is denied.

## Starting it, and starting with Windows

```powershell
claudedive shortcuts install   # Desktop and Start-menu shortcuts
claudedive startup on          # start when you sign in (off to undo)
claudedive control             # small window: Start, Restart, Stop
claudedive start | stop | restart | status
```

<p align="center">
  <img src="docs/img/control.png" alt="The ClaudeDive Control window with Start, Restart and Stop" width="340">
</p>

The shortcuts point at this checkout's Python environment, so re-run
`claudedive shortcuts install` if you move the folder.

## How to stop it

Any of these stop the current task immediately and end the Claude Code process:

- press **Esc twice** within one second
- click **Stop** on the pill
- press the hotkey (**Ctrl+Shift+Space**) again
- say **"Claude, stop"**

**Just moving your mouse or typing pauses it.** It waits until you have been
idle for about 1.5 seconds before it carries on, so you can take over at any time.

## The always-on microphone

By default ClaudeDive listens for the word **"Claude"** all the time. This is
what that means:

- Speech is recognised **on your PC** by a small offline model
  ([Vosk](https://alphacephei.com/vosk/)). While idle it only checks for the
  wake word.
- **Audio is never recorded, saved, or sent anywhere.** Only the text of the
  command you speak *after* "Claude" becomes the request that is sent to
  Claude Code, the same as if you had typed it.
- You can **mute the microphone from the tray icon** (or the mic button on the
  pill), or turn always-listen off in the settings (`"always_listen": false`).
  With it off, the hotkey still works and you can type.

Measured CPU and memory cost: see [docs/VOICE.md](docs/VOICE.md).

Measured on a Windows 11 desktop: about 0.4% of one CPU core while waiting for the wake word, about 6% of one core while a spoken command is being decoded, and about 120 MB of memory. Details and method: [docs/VOICE.md](docs/VOICE.md).

## What leaves your computer

| What | Where it goes |
| --- | --- |
| Your request text (typed or the recognised words after "Claude") | Anthropic, through Claude Code, under your own Claude account |
| Screenshots of your **primary display**, one per step, while a task runs | Anthropic, through Claude Code, under your own Claude account |
| Active window title and program name, sent with each screenshot | Anthropic, through Claude Code |
| Microphone audio | **Nowhere.** Processed in memory on your PC, never saved |
| Anything else | Nothing. ClaudeDive has no telemetry, no analytics and no server of its own |

ClaudeDive's own windows (the pill, pointer, captions and confirmation card)
are excluded from screen capture, so they never appear in screenshots.
How Anthropic handles data you send through Claude Code is covered by your
Claude account's terms and privacy settings. Details: [docs/PRIVACY.md](docs/PRIVACY.md).

## Safety model in short

- Claude Code runs in a **tools-only session**: its built-in tools (shell,
  file editing, web access) are disabled, so it can only use the ClaudeDive
  desktop tools.
- Risky steps (send, post, buy, pay, delete, install, sign in, change settings,
  typing into a terminal, dangerous key combinations) need your **Allow**.
- Passwords, card numbers and one-time codes are **never typed**.
- Several ways to stop it, and it **pauses when you touch the mouse or keyboard**.
- The control channel between the app and its tool server listens on
  **127.0.0.1 only** and needs a random per-session token.

See [docs/SAFETY.md](docs/SAFETY.md), including what these measures do **not** protect against.

## Configuration

Settings live in `%USERPROFILE%\.claudedive\settings.json` and can also be
changed from the tray menu. Defaults:

```json
{
  "model": "claude-opus-5-5",
  "wake_word": "claude",
  "always_listen": true,
  "hotkey": "ctrl+shift+space",
  "pointer_speed": 1.0,
  "confirm_risky": true,
  "caption_seconds": 6.0,
  "annotation_seconds": 12.0,
  "stt_model": "vosk-model-small-en-us-0.15",
  "whisper_model": "small.en",
  "command_timeout": 30.0,
  "max_screenshot_width": 1280,
  "effort": "low",
  "keep_session": true,
  "listen_during_tasks": true,
  "conversation_seconds": 20.0,
  "claude_path": "",
  "custom_instructions": ""
}
```

| Field | Meaning |
| --- | --- |
| `model` | Model Claude Code uses for tasks |
| `wake_word` | Word that starts a voice command |
| `always_listen` | Listen for the wake word from start-up (local only) |
| `hotkey` | Global shortcut to open the pill / stop a task |
| `pointer_speed` | Agent pointer speed, `0.25` (slow) to `4.0` (instant) |
| `confirm_risky` | Ask before risky steps. **Leave this on.** |
| `caption_seconds` | How long text captions stay on screen |
| `annotation_seconds` | How long circles, boxes, arrows and labels stay before they remove themselves |
| `stt_model` | Offline speech model that spots the wake word |
| `whisper_model` | Whisper model that writes the command text (`base.en` is faster, `small.en` more accurate, empty turns Whisper off) |
| `command_timeout` | Seconds a command run by the agent may take |
| `keep_session` | Keep one Claude Code process open between tasks, so each task starts in about a second and a spoken change reaches the running task |
| `effort` | Claude Code effort level (`low` is fastest; `medium`, `high`, or empty for its default) |
| `listen_during_tasks` | Keep the microphone open while a task runs, so you can say a change or "stop" without the wake word |
| `conversation_seconds` | How long to keep listening for a follow-up after a task ends (0 turns it off) |
| `max_screenshot_width` | Screenshots are scaled down to this width before sending |
| `claude_path` | Full path to `claude` if it is not on your PATH (empty = search PATH) |
| `custom_instructions` | Extra instructions added to every task, for example "I use Firefox" |

## Command line

| Command | What it does |
| --- | --- |
| `claudedive` | Start the app (pill, tray icon, voice) |
| `claudedive run "open notepad and type hello"` | Run a single task without the voice listener |
| `claudedive doctor` | Check Claude Code, microphone, speech model and screen capture |
| `claudedive mcp` | Run the MCP tool server on stdio (Claude Code starts this itself; you normally never run it) |

## How it works

ClaudeDive is one PySide6 app (pill, overlay, confirmation card, tray, voice
listener) plus a small MCP server. For each task it starts
`claude -p` with a temporary MCP configuration that only allows the
ClaudeDive tools (`run_command`, `open_app`, `read_window`, `list_windows`,
`focus_window`, `screenshot`, `click`, `type_text`, `press_keys`, `scroll`,
`point_at`, `annotate`, `say`, ...). The agent is told to use commands first,
then the real controls of the window, and screenshots last. Claude Code plans the steps
and calls those tools; each tool asks the app to animate the pointer, checks
for stop/pause and confirmation, performs the input, and returns a fresh
screenshot. Details: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Roadmap

Planned, not promised:

- Spoken replies (local text-to-speech)
- Multiple monitors
- An optional, user-controlled memory of preferences
- Better risk detection, with per-app rules
- Signed installer instead of install-from-source
- Other wake words and languages

## Contributing and security

- [CONTRIBUTING.md](CONTRIBUTING.md): development setup, tests and the
  "never commit" rules.
- [SECURITY.md](SECURITY.md): report vulnerabilities privately through GitHub.
- [NOTICE.md](NOTICE.md): third-party components and their licences.

## Licence

[MIT](LICENSE). Copyright (c) 2026 ClaudeDive contributors.
