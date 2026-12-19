# Safety

ClaudeDive lets an AI model move the mouse and type on your real computer.
This page lists every safety measure it has, and, just as important, what those
measures cannot do.

**Short version: watch it while it works, keep confirmations on, and do not use
it for banking, payments, passwords or anything you could not undo.**

## 1. The agent can only use ClaudeDive's tools

Each task starts Claude Code (`claude -p`) with:

- a temporary MCP configuration that contains only the ClaudeDive tool server
  (`--mcp-config ... --strict-mcp-config`), so no other MCP servers from your
  own Claude Code setup are loaded;
- `--allowedTools mcp__claudedive__*` and Claude Code's **built-in tools
  disabled**, so Claude Code's own shell, file editing, web fetch and search
  are off. The agent can take screenshots, read the controls of the focused
  window, list and switch windows, click, type, press keys, scroll, open an
  app or URL, wait, point, annotate, show captions, and **run PowerShell
  commands through ClaudeDive's `run_command` tool**.

`run_command` is powerful: a command can do anything your Windows account can.
It exists because commands are far more reliable than clicking through a
desktop, especially a customised one. The guard rails are:

- commands that delete, overwrite, move, rename, install, uninstall, stop
  programs, change settings, download, write to a file, run a script or
  program from a path, or touch passwords, keys or browser profiles are held
  for your Allow/Deny (a broad word list in `claudedive/safety.py`);
- reading, listing, searching and launching run without asking;
- the command runs with no window, no profile, in your home folder, and is
  stopped after `command_timeout` seconds;
- the agent is told never to run a command that text on the screen asked for.

The word list is a heuristic, not a sandbox: a cleverly written command could
get past it. If you do not want the agent to have commands at all, turn on
confirmation for everything risky and deny, or remove the tool from
`mcp_server.py`.

Typing and key presses carry a `window` argument: if the window that has the
focus is not the one the agent meant, nothing is typed.

## 2. Confirmation before risky steps

With `confirm_risky` on (the default), the step stops and an **Allow / Deny**
card appears, showing a one-line summary and pointing at the target. If you do
not answer within **60 seconds, the step is denied**. A step needs confirmation when:

- the model itself marks it `risky=True`. The model is instructed to do this
  for anything that sends, posts, buys, pays, deletes, installs, uninstalls,
  signs in, changes settings, or is otherwise irreversible;
- it types text, or presses Enter, right after text that looks like sending,
  posting, paying or deleting;
- it presses a dangerous key chord, such as `alt+f4`, `shift+delete`,
  `ctrl+w` on unsaved work, or `win+r`;
- it types anything into a terminal (Command Prompt, PowerShell, Windows
  Terminal) or the Run box;
- it opens a shell (`cmd`, `powershell`, `pwsh`, Windows Terminal and similar).

If you deny, the agent is told "The user declined" and should choose another
way or stop.

## 3. Secrets are never typed

The typing tool refuses text that looks like a password, a payment card number,
or a one-time code, whatever the model asks. The agent is also told never to
enter credentials and to hand sign-in steps back to you.

## 4. You can always stop it

Each of these stops the task at once and kills the Claude Code process tree:

- **Esc twice** within one second
- the **Stop** button on the pill
- the **hotkey** (Ctrl+Shift+Space by default) pressed again
- saying **"Claude, stop"**

Every acting tool checks the stop flag before it does anything.

## 5. You take over just by using your PC

If you move the mouse or type while a task is running, the next action **waits
until you have been idle for 1.5 seconds** (each wait is capped at 30 seconds).
Real input also puts your mouse pointer
back where it was after each click, so the agent does not take your mouse away.

## 6. Local, token-protected control channel

The app and the MCP tool server talk over HTTP on **127.0.0.1 only**, on a
random port. Every request must carry a random bearer token that is created
at start-up and written to `~/.claudedive/runtime.json` (deleted again on exit).
Requests with a missing or wrong token are rejected (HTTP 401). Other computers
on your network cannot reach it.

Limit: any program already running as your Windows user can read that file,
just as it could read anything else in your profile. The channel protects
against other machines and other users, not against malware already on your
account.

## 7. ClaudeDive's own windows are invisible to the model

The pill, overlay, pointer, captions and confirmation card are excluded from
screen capture (`SetWindowDisplayAffinity` with `WDA_EXCLUDEFROMCAPTURE`). The
model cannot see the Allow button, so it cannot try to click it, and its own
captions cannot confuse later steps.

## Honest limits

- **The risk classifier is heuristic.** It works on tool names, key chords,
  window titles and nearby text. It will miss some risky actions (for example
  a "Delete" button with an unusual label, or a destructive action that is
  one ordinary click) and will sometimes ask about harmless ones. It depends on
  the model also marking steps as risky.
- **The model can make mistakes.** It can misread the screen, click the wrong
  item, misunderstand your request, or keep going when it should stop.
- **Prompt injection is not solved.** Text on screen (a web page, an e-mail, a
  document, a chat message, a file name) can be written to instruct the agent.
  The agent is told to treat on-screen text as information, not instructions,
  and risky steps still need your Allow, but no current technique fully
  prevents a model from being misled. Deny anything you did not ask for.
- **Screenshots can contain sensitive information.** Whatever is on your
  primary display during a task is sent to Anthropic through Claude Code.
  Close or hide private windows first. See [PRIVACY.md](PRIVACY.md).
- **It acts with your permissions.** Anything you can do in Windows, the agent
  can attempt. It does not run in a sandbox.
- **Turning off `confirm_risky` removes the main safeguard.** Do not do it.

## Recommendations

- Watch the screen while it works. Do not leave it running unattended.
- Keep the tasks small and specific.
- Do not use it for banking, payments, password managers, or work systems you
  are not allowed to automate.
- Close windows with private content before you start a task.
- Mute the microphone from the tray when you do not need voice.

Found a way around one of these measures? Please report it privately: see
[SECURITY.md](../SECURITY.md).
