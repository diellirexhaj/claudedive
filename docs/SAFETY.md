# Safety

ClaudeDive lets an AI model operate your real computer. This page lists what protects you, and what
these measures cannot do.

**In short: watch it, leave the confirmations on, and do not use it for banking, payments, passwords
or anything you could not undo.**

## 1. Claude has nine tools and nothing else

ClaudeDive starts Claude Code with its built-in tools (shell, files, web), your settings, hooks and
your other MCP servers switched off. What remains:

| Tool | |
| --- | --- |
| `read_window` | Lists the controls and text of a window |
| `act` | Clicks, types, presses keys, scrolls, picks from lists |
| `open` | Opens an app, file or web address |
| `windows` | Lists windows and brings one to the front |
| `screenshot` | Takes a picture of one display |
| `show`, `say` | Points at something, or shows a sentence |
| `remember` | Notes a preference you stated. **Always asks** |
| `run_command` | Runs a PowerShell command |

`run_command` can do whatever your Windows account can do. It is there because a command is far more
reliable than twenty clicks. If you do not want it, set `"allow_commands": false`.

## 2. Risky steps need your Allow

A card appears and nothing happens until you decide. **No answer within 60 seconds means no.** The
card shows the full command or the reason. A command that is too long to be shown in full is not run
at all, so nothing can hide below the visible part. The buttons ignore clicks for the first half
second, in case you were just clicking there.

A step needs your Allow when:

- Claude itself marks it as risky. It is told to do so for everything that sends, posts, buys, pays,
  deletes, installs, signs in, changes settings or is hard to undo;
- the control it presses has a name such as Send, Delete, Pay, Install or Sign in;
- it types into a terminal, the Run box, or a window that looks like a sign-in or payment form;
- it presses Enter in a messaging window, or keys such as `Alt+F4` with unsaved work,
  `Shift+Delete` or `Win+R`;
- the command contains a word from a broad list (delete, move, write, install, download, stop, run a
  script, ...) or touches places where passwords and keys are kept;
- it opens a shell, a script, a program by path, system settings, or something on another computer.

## 3. Never, not even with your Allow

- Typing into a password field. Windows reports which fields these are.
- Typing a payment card number (13 to 19 digits with a valid checksum).

One-time codes and passwords in ordinary text fields cannot be recognised for certain. Claude is told
never to type them.

## 4. Stopping

**Esc twice** within a second, the **Stop** button, the **shortcut twice**, or **"Claude, stop"**. The
current step ends at the next key press or click, and Claude Code is ended if it does not stop within
two seconds. Every tool checks for this before it does anything.

## 5. Your hands come first

When you use the mouse or keyboard, the next step waits until you have been still for half a second.
If you go on for 30 seconds, the step is given up. ClaudeDive tells its own input and yours apart.

Most clicks do not use the mouse at all: buttons and fields are operated directly. Typing and key
presses can name the window they are meant for, and nothing is typed when another window is in front.

## 6. The model cannot see or press the Allow button

ClaudeDive's own windows are excluded from screenshots and left out of window lists, and its input is
not accepted by its own card. Turning on `visible_in_recordings` makes them visible in screenshots, so
use it only to film something.

## 7. The connection between the parts is private

Claude Code starts the tool server, which talks to the app over `127.0.0.1` with a random token. The
token is passed through the environment. It is never written to disk or put on a command line, and a
connection without it is closed.

## What this cannot do

- **Recognising risk is guesswork.** The lists above work with names and words. An oddly named button
  or a cleverly written command can get past them, and sometimes you are asked about something
  harmless.
- **Prompt injection is not solved.** Text in a window, web page, file or e-mail can be written to
  mislead Claude. It is told to treat all of that as information, and risky steps need your Allow.
  Both help. Neither is a guarantee.
- **The model makes mistakes**: the wrong button, a misread name, a misunderstood request.
- **It acts with your rights** and there is no sandbox. Other programs that already run under your
  account are not kept out by any of this.
- **With `confirm_risky` off, sections 2 and most of this page do not apply.**

Found a way around one of these measures? Please report it privately, see [SECURITY.md](../SECURITY.md).
