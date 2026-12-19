# Privacy

This page lists exactly what ClaudeDive captures, where it goes, and what it
keeps on your computer. ClaudeDive has **no telemetry, no analytics, no crash
reporting and no server of its own**.

## What is captured

| Data | When | Where it goes | Stored? |
| --- | --- | --- | --- |
| Microphone audio | Continuously while always-listen is on and not muted; otherwise only after the hotkey | Processed in memory on your PC by the offline Vosk model | **Never.** Not written to disk, not sent anywhere |
| Recognised words | While idle, only the wake word is checked. After "Claude", the words up to your pause | The command text becomes the task request (see next row) | No |
| Task request text | Each task or follow-up, typed or spoken | Anthropic, through Claude Code, under your account | Not by ClaudeDive (see "Claude Code" below) |
| Screenshots of the **primary display** | One per step while a task runs, scaled to at most `max_screenshot_width` pixels wide, JPEG | Anthropic, through Claude Code | **Never saved** by ClaudeDive; kept in memory only |
| Active window title and program name | With each screenshot | Anthropic, through Claude Code | No |
| Your custom instructions | Added to every task | Anthropic, through Claude Code | In `settings.json` |

Not captured: other monitors, the clipboard, files, browser history, keystrokes
you type yourself (ClaudeDive only notices *that* you are typing or moving the
mouse, to pause the agent, not *what* you type).

ClaudeDive's own windows (pill, pointer, captions, confirmation card) are
excluded from screenshots.

## Where it goes

The only network traffic ClaudeDive causes is:

1. **Claude Code.** ClaudeDive starts the `claude` CLI you installed. Claude
   Code sends your request and the screenshots to Anthropic using your own
   sign-in. How Anthropic processes and retains that data is set by your Claude
   account's terms and privacy settings, the same as for any other Claude Code
   session. Claude Code may keep its own local session history on your PC as it
   does for any session; ClaudeDive uses that only to continue follow-ups.
2. **The speech model download.** On first run (or when you change
   `stt_model`), the offline model `vosk-model-small-en-us-0.15` is downloaded
   from the Vosk project's public model server. Only the model file is fetched;
   nothing about you is sent beyond a normal web request.
3. **The Whisper model download.** On first run with `whisper_model` set
   (default `small.en`, about 480 MB), the model is downloaded from Hugging
   Face into `~/.claudedive/models/whisper`. Transcription itself runs on your
   PC; audio is never uploaded.
4. **Command output.** When the agent runs a command, the text the command
   prints is sent to Anthropic as part of the task, like the screenshots.

## What is stored on your computer

Everything lives in `%USERPROFILE%\.claudedive\`:

| File / folder | Contents |
| --- | --- |
| `settings.json` | Your settings, including `custom_instructions` |
| `runtime.json` | Port, random token and process id of the running app; deleted when the app exits |
| the speech model folder | The downloaded offline Vosk model (about 40 MB zipped) |

By default **no screenshots, no audio and no transcripts are stored.**

ClaudeDive also writes a temporary MCP configuration file for each task so
Claude Code can start the tool server; it contains no personal data and is
removed afterwards.

## Removing everything

1. Quit ClaudeDive from the tray.
2. Delete the `%USERPROFILE%\.claudedive` folder.
3. `pip uninstall claudedive` (or delete the cloned folder and its `.venv`).

Your Claude Code installation and its history are separate and are managed
by Claude Code.
