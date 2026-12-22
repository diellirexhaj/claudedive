# ClaudeDive

A desktop agent for Windows, driven by [Claude Code](https://claude.com/claude-code). Say
"Claude, ..." or press a shortcut and type. Claude then works in your real apps while you watch, and
you can change your mind or stop it at any moment.

<p align="center">
  <img src="docs/img/bar-working.png" alt="The ClaudeDive bar while a task runs, with the current step and a Stop button" width="560">
</p>

One program of about 4 MB. No API key: it uses the Claude Code you are already signed in to.

> Not affiliated with Anthropic or OpenAI. Claude is a trademark of Anthropic, ChatGPT and Skydive are
> trademarks of OpenAI. ClaudeDive is an independent take on the idea behind Skydive, see the
> [comparison](docs/SKYDIVE.md).

**Status: experimental.** Read [what can go wrong](#before-you-use-it) first.

## What it does

- **Does it for you.** "Rename the screenshots on my desktop by date." "Fill in this form with the
  data from the PDF."
- **Or shows you.** "Show me where I change the display resolution" points, circles and labels things
  instead of clicking.
- **Listens while it works.** Say "no, the other folder" and the running task changes. No need to stop
  and start again.
- **Uses the real controls of a window**, not only a picture of it. Claude gets a list of the fields,
  buttons and lists, and fills in a whole form in one step. Screenshots are for things that have no
  text.
- **Asks first** when a step sends, deletes, pays, installs or changes settings, and never types into
  password fields.
- **Lets you pick the model** from the bar, the tray menu or the command line.

| Type | Listen | Work | Ask |
| --- | --- | --- | --- |
| ![Input](docs/img/bar-input.png) | ![Listening](docs/img/bar-listening.png) | ![Done](docs/img/bar-done.png) | ![Allow card](docs/img/card.png) |

## Install

You need Windows 10 or 11 and [Claude Code](https://claude.com/claude-code), signed in (running
`claude` in a terminal works without a login prompt).

Download `claudedive.exe` from the [latest release](https://github.com/diellirexhaj/claudedive/releases/latest),
or build it with a [Rust toolchain](https://rustup.rs):

```powershell
cargo install --git https://github.com/diellirexhaj/claudedive
```

Then:

```powershell
claudedive doctor    # checks Claude Code, microphone, screen and hotkey
claudedive           # starts it; the icon is next to the clock
```

The released program is not signed, so Windows SmartScreen will warn about it.

## Use

| You want to | Do this |
| --- | --- |
| Type a request | **Ctrl+Shift+Space**, type, Enter |
| Speak a request | "Claude, open my downloads" |
| Change a running task | Just say it. Or press the shortcut, type, Enter: Claude waits while you type |
| Take over | Move the mouse or type. Claude waits until your hands are off |
| Stop | **Esc twice**, the Stop button, the shortcut twice, or "Claude, stop" |
| Pick another model | Click the model name in the bar, the tray menu, or `claudedive model sonnet` |

A follow-up within 10 minutes continues the same conversation.

From a terminal:

```console
$ claudedive run "Which fruit is listed most in list.txt in my Documents?"
Pears are listed most, with 11, ahead of plums with 7 and apples with 3.
```

| Command | |
| --- | --- |
| `claudedive run "..."` | One task, prints the result. `--model opus`, `-q` for the result only |
| `claudedive model [name]` | Shows or sets the model: `opus`, `sonnet`, `haiku`, `fable` or a full id |
| `claudedive history` | What Claude did on this PC |
| `claudedive settings` | Opens the settings file |
| `claudedive startup on` | Starts ClaudeDive when you sign in (`off` undoes it) |
| `claudedive voice install` | Better speech recognition, see below |
| `claudedive mcp` | The tools alone, for your own Claude Code |

### In your own Claude Code sessions

The desktop tools also work without the app:

```powershell
claude mcp add claudedive -- claudedive mcp
```

Claude Code can then read and operate windows, for example to try out the program it has just
changed. Risky steps still show the Allow card.

## Which model?

Click the model name in the bar, or use the tray menu. Sonnet 5.6 and Opus 5.6 are equally good for
everyday tasks, and nearly equally fast. Seconds from the request to the finished answer, median of 3 runs
each (model time in brackets):

| Task | Sonnet 5.6 | Opus 5.6 |
|---|---|---|
| Fill in a form with four fields and save it | 8.0 (3.3) | 10.5 (3.9) |
| Sort files into a new folder by size | 7.0 (3.3) | 5.7 (3.3) |
| Answer a question about a text file | 4.4 (2.0) | 5.0 (2.5) |

Both solved all of their 9 runs. This was `claudedive run` on one Windows 11 PC on 22 December 2026, with
effort `low`, and each run started Claude Code anew. The app keeps it running between tasks, so the start
falls away there. These are short tasks, and three runs are few: for long or tricky work, try Opus.

## Voice

The wake word is found by the speech recogniser that is part of Windows. It runs on your PC and is
English only.

`claudedive voice install` adds [Whisper](https://github.com/ggml-org/whisper.cpp) for the text after
the wake word. It downloads about 200 MB once (the program from GitHub, the model from Hugging Face,
both checked against fixed checksums) and also runs on your PC. `claudedive voice remove` deletes it.
**This add-on is new and has not been tried with the real download yet.**

Tested so far only with synthetic speech, not with a person at a microphone: at normal speed, 10 of 10
requests were understood word for word with the Windows recogniser alone, and none of 9 other
sentences started a task. Very fast speech was poor. If it does not understand you well, type, or
[open an issue](https://github.com/diellirexhaj/claudedive/issues).

Sound is never saved and never leaves your PC. Turn listening off in the tray menu.

## Before you use it

ClaudeDive operates your real computer with your rights.

- **Watch it.** Do not leave it running alone.
- **Text on the screen can try to mislead it.** A web page or e-mail can contain instructions meant for
  an AI (prompt injection). Claude is told to ignore them and risky steps need your Allow, but nothing
  prevents this completely. Deny whatever you did not ask for.
- **What it looks at goes to Anthropic**, through your Claude Code: the controls and text of windows,
  screenshots, and the output of commands. Close private windows first.
- **Do not use it for banking, payments or passwords.**

The details, with their limits: [docs/SAFETY.md](docs/SAFETY.md) and [docs/PRIVACY.md](docs/PRIVACY.md).

## Settings

`%USERPROFILE%\.claudedive\settings.json`, opened by `claudedive settings`. Every field is optional.

| Field | Default | |
| --- | --- | --- |
| `model` | `claude-opus-5-6` | Any model id your Claude Code can use |
| `effort` | `low` | `low` is fastest. `medium`, `high`, or empty for Claude Code's own default |
| `hotkey` | `ctrl+shift+space` | |
| `wake_word` | `claude` | |
| `always_listen` | `true` | Listen for the wake word |
| `listen_during_tasks` | `true` | Hear changes while a task runs |
| `conversation_seconds` | `20` | Listen for a follow-up after a task, 0 for never |
| `speak_replies` | `auto` | `auto` speaks when you spoke, `always`, `never` |
| `confirm_risky` | `true` | Ask before risky steps. **Leave this on** |
| `allow_commands` | `true` | Let Claude run PowerShell commands |
| `command_timeout` | `30` | Seconds |
| `pointer_speed` | `2.5` | 0.25 to 4 |
| `caption_seconds`, `annotation_seconds` | `6`, `12` | How long text and marks stay |
| `max_screenshot_width` | `1280` | Pixels |
| `keep_history` | `true` | Keep the list for `claudedive history` |
| `visible_in_recordings` | `false` | Show ClaudeDive in screen recordings, for a demo |
| `claude_path` | | Where `claude` is, if it is not on the PATH |
| `custom_instructions` | | Added to every task, for example "I use Firefox" |

## Known limits

- Windows only, English voice only.
- Programs that draw everything themselves (games, some editors) have no readable controls. Claude then
  works from screenshots, which is slower and less exact.
- Windows does not let normal programs operate windows that run as administrator.
- Several displays are supported in the code but were only tested with one.

## The Python version

ClaudeDive 0.1 was written in Python. It is still there in the
[`python` branch](https://github.com/diellirexhaj/claudedive/tree/python). The
[changelog](CHANGELOG.md) says what is different and why.

## More

[How it works](docs/ARCHITECTURE.md) · [Contributing](CONTRIBUTING.md) ·
[Report a security problem](SECURITY.md) · [Third-party software](NOTICE.md) · [MIT licence](LICENSE)
