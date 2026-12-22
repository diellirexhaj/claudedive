# Privacy

ClaudeDive has no server, no telemetry, no analytics and no crash reports.

## What is sent to Anthropic

Through your own Claude Code and account, and only while a task runs:

| What | When |
| --- | --- |
| Your request, typed or as recognised text | Every task |
| Title and program of the window in front | Every task |
| `custom_instructions` and `memory.md`, if you use them | Every task |
| Names, text and values of the controls of a window | When Claude reads a window or checks what changed. The content of password fields is left out |
| A screenshot of **one display** | When Claude asks for one, not after every step |
| The output of a command | When Claude runs one |

How Anthropic handles this is set by the terms and privacy settings of your Claude account. Claude Code
also keeps its own session history on your PC, as in any other session.

## What stays on your PC

- **Sound.** The Windows recogniser and, if you installed it, Whisper run locally. A sentence is kept in
  memory until it has been turned into text, then it is gone. It is never written to disk.
- **What you type and click yourself.** ClaudeDive notices *that* you use the mouse or keyboard, in
  order to wait for you, and it notices Esc. It does not record which keys you press.
- **The clipboard.** It is not read.

## What is downloaded

Nothing, unless you run `claudedive voice install`: then the Whisper program (about 9 MB, from GitHub)
and a speech model (about 190 MB, from Hugging Face). Both servers see an ordinary download.

## Files

In `%USERPROFILE%\.claudedive\`:

| File | |
| --- | --- |
| `settings.json` | Your settings |
| `memory.md` | Preferences you allowed Claude to remember. Plain text: edit or delete it as you like |
| `history.jsonl` | One line per step: time, tool, a short description such as `Click button "Save"`, and the result. Commands are noted, typed text and screenshots are not. At most about 4 MB. `"keep_history": false` turns it off |
| `whisper\` | Only after `claudedive voice install` |

`claudedive startup on` adds one entry to the Windows list of programs that start when you sign in.

## Removing everything

`claudedive startup off`, quit ClaudeDive from the tray menu, then delete the `.claudedive` folder and
`claudedive.exe`.
