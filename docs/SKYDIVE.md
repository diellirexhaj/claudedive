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
| Released | macOS on 14 Dec 2026; Windows in an 18 Dec 2026 update | 0.2.0, experimental |
| Platforms | macOS, Windows | Windows 10/11 only (Windows-first) |
| Source code | Closed | Open source, MIT licence |
| Model | GPT-6.1 Terra (OpenAI models only) | The models of your Claude Code: Opus 5.6, Sonnet 5.6, Haiku 5.5, Fable 5.2 or any other id. You choose |
| Account / cost | Paid ChatGPT Pro and Business plans only | Your own Claude Code sign-in; no API key; ClaudeDive itself is free |
| Telemetry of its own | Not documented | None |

## Starting it

| | Skydive | ClaudeDive |
| --- | --- | --- |
| Button / icon | Button in the app, dock or taskbar icon | Icon next to the clock, or click the bar |
| Global shortcut | Control+Space (Mac), Ctrl+Shift+Space (Windows) | Ctrl+Shift+Space (configurable) |
| Wake word | None | Optional always-on **local** wake word "Claude" (on by default, can be muted or turned off) |

## The panel

| | Skydive | ClaudeDive |
| --- | --- | --- |
| Position | Small panel at the top centre of the screen | Small bar at the bottom centre of the display you are working on |
| Input | "Talk or type" | Type after the shortcut, or speak after "Claude" |
| Listening state | "Listening" | "Listening", with a microphone level indicator |
| Stop button | Yes | Yes |
| Branding | ChatGPT Skydive logo | Its own sign, a parachute |

## Acting on the screen

| | Skydive | ClaudeDive |
| --- | --- | --- |
| Own cursor | Moves its own cursor; the user's pointer stays free | Its own pointer shows where it works. Most clicks go directly to the control; when the real mouse is needed, it is put back afterwards |
| Cursor speed | Adjustable | Adjustable (`pointer_speed`, 0.25 to 4.0) |
| Text replies on screen | Transparent overlay, each with an X to close | In the bar; marks and captions fade by themselves |
| Annotations | Yes, for example circling where to click | Circles, boxes, arrows and labels |
| "Do it" vs "show me" | Both | Both ("show me ..." points and annotates without clicking) |
| How it sees the screen | Live screen video in voice mode | Reads the controls and text of windows, and takes a screenshot when that is not enough. No live video |
| Multiple monitors | Not documented | Yes in the code, tested with one display so far |
| Spoken replies | Not documented | Yes, with the voice of Windows, when you spoke |

## Control and safety

| | Skydive | ClaudeDive |
| --- | --- | --- |
| Steering mid-task | Yes, you can interrupt and redirect | Yes: just say it, or press the hotkey and type. Claude waits while you type |
| Taking control back | Moving the mouse or typing gives control back | Moving the mouse or typing makes it wait until you have been still for half a second |
| Confirmation before risky actions | Pauses before certain actions, such as sending a message or permanently deleting files | Allow / Deny card for sending, posting, paying, deleting, installing, signing in, changing settings, terminal input and dangerous key chords; 60 s with no answer = denied |
| Passwords and card numbers | Not documented | Password fields and card numbers are refused |
| Stop | Stop button; Esc twice within 1 second; the same shortcut; moving the mouse | Stop button; Esc twice within 1 second; the hotkey twice; "Claude, stop". Moving the mouse pauses |
| What the agent can do besides the screen | Not documented | PowerShell commands, which need your Allow when they change something. Can be switched off |
| Own windows in screenshots | Not documented | Excluded from capture |

## Personalisation and data

| | Skydive | ClaudeDive |
| --- | --- | --- |
| Custom instructions | Yes | Yes (`custom_instructions` in settings) |
| Memory | Yes, resettable | Yes: a text file. Every entry needs your Allow |
| Screen and audio storage | Not saved | Not saved. Audio never leaves the PC; screenshots go only to Claude Code during a task |
| Where processing happens | OpenAI's servers | Speech on your PC; the model runs at Anthropic through Claude Code |

## Summary of differences

ClaudeDive is for Windows only and open source, uses your own Claude Code, reads the controls of a window
instead of watching live video, and adds a wake word that is recognised on your PC. Skydive runs on macOS,
too, and is part of a finished product.
