# Skydive and ClaudeDive, feature by feature

ClaudeDive is an independent project inspired by Skydive, a mode of OpenAI's
ChatGPT desktop app. This page compares the two so it is clear what ClaudeDive
copies, what it does differently, and what it does not do yet.

ClaudeDive is not affiliated with OpenAI or Anthropic. Skydive and ChatGPT are
trademarks of OpenAI; Claude is a trademark of Anthropic.

The Skydive column is based on OpenAI's public announcement and help material
as of December 2026. Where something is not publicly documented, it says
**not documented**, and we have not guessed.

## Overview

| | Skydive | ClaudeDive |
| --- | --- | --- |
| What it is | A mode of the ChatGPT desktop app | A separate open-source app |
| Released | macOS on 14 Dec 2026; Windows in an 18 Dec 2026 update | 0.1.0, experimental |
| Platforms | macOS, Windows | Windows 10/11 only (Windows-first) |
| Source code | Closed | Open source, MIT licence |
| Model | GPT-6.1 Terra (OpenAI models only) | Claude Code; default model `claude-opus-5-5`, configurable |
| Account / cost | Paid ChatGPT Pro and Business plans only | Your own Claude Code sign-in; no API key; ClaudeDive itself is free |
| Telemetry of its own | Not documented | None |

## Starting it

| | Skydive | ClaudeDive |
| --- | --- | --- |
| Button / icon | Button in the app, dock or taskbar icon | Tray icon, click the pill |
| Global shortcut | Control+Space (Mac), Ctrl+Shift+Space (Windows) | Ctrl+Shift+Space (configurable) |
| Wake word | None | Optional always-on **local** wake word "Claude" (on by default, can be muted or turned off) |

## The panel

| | Skydive | ClaudeDive |
| --- | --- | --- |
| Position | Small panel at the top centre of the screen | Small panel ("pill") at the top centre of the primary display |
| Input | "Talk or type" | Voice after "Claude", or type after the hotkey |
| Listening state | "Listening" | "Listening", with a microphone level indicator |
| Stop button | Yes | Yes |
| Branding | ChatGPT Skydive logo | Fan-made pixel drawing of the Claude Code figure |

## Acting on the screen

| | Skydive | ClaudeDive |
| --- | --- | --- |
| Own cursor | Moves its own cursor; the user's pointer stays free | Animated coral agent pointer; real input restores your pointer position after each click |
| Cursor speed | Adjustable | Adjustable (`pointer_speed`, 0.25 to 4.0) |
| Text replies on screen | Transparent overlay, each with an X to close | Captions on a transparent click-through overlay (closing individual captions with an X is not implemented yet; they fade after `caption_seconds`) |
| Annotations | Yes, for example circling where to click | Circles, boxes, arrows and labels |
| "Do it" vs "show me" | Both | Both ("show me ..." points and annotates without clicking) |
| How it sees the screen | Live screen video in voice mode | One screenshot of the primary display per step (no live video) |
| Multiple monitors | Not documented | Primary display only |
| Spoken replies | Not documented | Not yet (text captions only) |

## Control and safety

| | Skydive | ClaudeDive |
| --- | --- | --- |
| Steering mid-task | Yes, you can interrupt and redirect | Yes: say "Claude, ..." or type again; follow-ups continue the same session |
| Taking control back | Moving the mouse or typing gives control back | Moving the mouse or typing pauses the agent until you are idle for 1.5 s |
| Confirmation before risky actions | Pauses before certain actions, such as sending a message or permanently deleting files | Allow / Deny card for sending, posting, paying, deleting, installing, signing in, changing settings, terminal input and dangerous key chords; 60 s with no answer = denied |
| Passwords and card numbers | Not documented | Refuses to type text that looks like a password, card number or one-time code |
| Stop | Stop button; Esc twice within 1 second; the same shortcut; moving the mouse | Stop button; Esc twice within 1 second; the hotkey again; "Claude, stop". Moving the mouse pauses |
| What the agent can do besides the screen | Not documented | Nothing: Claude Code runs with its built-in tools (shell, files, web) disabled |
| Own windows in screenshots | Not documented | Excluded from capture |

## Personalisation and data

| | Skydive | ClaudeDive |
| --- | --- | --- |
| Custom instructions | Yes | Yes (`custom_instructions` in settings) |
| Memory | Yes, resettable | Not yet |
| Screen and audio storage | Not saved | Not saved. Audio never leaves the PC; screenshots go only to Claude Code during a task |
| Where processing happens | OpenAI's servers | Wake word and speech-to-text on your PC; the model runs at Anthropic through Claude Code |

## Summary of differences

ClaudeDive is Windows-first and open source, uses Claude Code with your own
sign-in instead of an API key, looks at screenshots per step instead of live
video, adds an optional local wake word that Skydive does not have, and does
not yet have memory, spoken replies, or multi-monitor support.
