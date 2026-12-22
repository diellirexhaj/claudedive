# How ClaudeDive works

One program with several roles:

```
claudedive (app)                                      Claude Code
┌──────────────────────────────┐   stream-json   ┌───────────────────┐
│ app     what is going on     │ ◄─────────────► │ claude -p         │
│ ui      bar, pointer, card   │                 │ no built-in tools │
│ voice   wake word, speech    │                 └─────────┬─────────┘
│ hooks   Esc Esc, your hands  │                           │ MCP over stdio
│ host    tools, one at a time │ ◄───────────────── claudedive mcp
└──────────────────────────────┘  127.0.0.1 + token   (passes lines on)
```

- **One Claude Code process stays open** (`claude.rs`). The next task starts without waiting for it to
  load, and a message that you say during a task goes into the running conversation.
- **`claudedive mcp` is only a pipe** when the app started it. The tools run inside the app, because
  only the app knows whether you pressed Stop or are using the mouse. Started on its own
  (`claude mcp add claudedive -- claudedive mcp`), it does the work itself.

## Reading and operating windows

`win/uia.rs` uses UI Automation, the interface that screen readers use. All controls of a window are
fetched in one request with the properties that are needed, instead of walking the tree one
element at a time. Each control gets a short name such as `e12`.

`act` takes a list of steps. For a control it uses, in this order:

1. what the control offers: press, toggle, select, set the text;
2. the real mouse and keyboard, for programs that offer nothing. The window has to be in front then.

Old dropdowns are a good example. Some of them cannot be opened through UI Automation, and their list
belongs to the window rather than to the control. `choose` therefore compares what is visible before
and after opening, and picks only from what appeared.

Classic Windows lists have another trap. Selecting an entry through UI Automation changes what the list
shows, but the program is not told: the form shows "Prizren" and saves "Oslo". ClaudeDive sends the message
that a click would have caused (`tell_about_pick`), and clicks on tabs, where that is not possible.

At the end, `act` compares the window with the state before and reports what is new or different.

## Deciding what needs your Allow

`safety.rs` has no access to the screen or the user. It gets the facts (window, control, text, keys,
command) and answers `Ok`, `Ask` or `Refuse`, so its tests can be plain lists of cases. `tools.rs` asks
it before every step.

## Files

| File | |
| --- | --- |
| `app.rs` | State: idle, typing, busy, stopping. Follow-ups, stop, change of model |
| `claude.rs` | Finds, starts and talks to Claude Code |
| `prompt.rs` | What Claude is told |
| `tools.rs` | The nine tools |
| `safety.rs` | What needs permission, what is refused |
| `mcp.rs`, `host.rs` | The protocol, and the connection between the two processes |
| `voice.rs`, `whisper.rs` | Listening and speaking |
| `hooks.rs` | Esc twice, and whether you are using mouse or keyboard |
| `memory.rs`, `config.rs` | Preferences, history, settings |
| `ui/` | Windows without a toolkit: drawn with tiny-skia, text by GDI |
| `win/` | Everything that talks to Windows: input, windows, displays, processes |

## Tests

`cargo test` moves no mouse and calls no model. Speech tests use the voice of Windows as speaker and
feed its sound to the recogniser through a file; they are skipped where no recogniser is installed.

`tests/form.ps1` opens a harmless window to try things on, and writes what was saved to a file.
