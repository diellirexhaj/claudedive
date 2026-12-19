# Voice: always-on wake word and local speech-to-text

ClaudeDive listens for the wake word **"Claude"**. Everything happens on your
computer with [Vosk](https://alphacephei.com/vosk/), an offline speech
recogniser. No audio and no transcript is sent to any server, and audio is
never written to disk.

Code: `claudedive/voice/` (`listener.py` runs the microphone, `segment.py` holds
the logic, `model.py` downloads the model). Tests: `tests/test_voice.py`.

## What you can say

| You say | What happens |
| --- | --- |
| "Claude, open my downloads" | `open my downloads` is the command |
| "Hey Claude, what's on my screen?" | `what's on my screen` is the command ("hey", "okay", "hi" in front are fine) |
| "Claude" … pause … "open my downloads" | the pill shows *listening*; the next thing you say within 8 s is the command |
| "Claude, stop" | the command `stop` (the app stops the running task) |
| "I asked Claude about it" | nothing: the wake word has to start what you say |
| the hotkey, then "open my downloads" | no wake word needed (once) |

A command ends after about 0.8 s of silence.

## How it works

```
mic 16 kHz mono, 50 ms frames
   │
   ├─ level meter (on_level, ~20×/s)
   ▼
energy VAD ── silence ──► nothing runs (keeps the last 0.3 s in memory)
   │ speech
   ▼
keyword grammar recogniser ["claude", "[unk]"]       (cheap)
   │ hears "claude"
   ▼
replay the utterance so far into the free-form recogniser, then follow live
audio; partial text (without the wake word) goes to on_partial
   │ free-form text starts with an accepted wake variant → on_wake()
   ▼
0.8 s of silence → on_command(text after the wake word)
   (nothing after it → wait up to 8 s for the next utterance)
```

1. **Energy VAD.** Each 50 ms frame's loudness is compared with an adaptive
   noise floor (it follows quiet levels quickly and steady noise slowly, so a
   fan or hum is absorbed after a while). While it is quiet no recogniser
   runs at all.
2. **Keyword spotting.** During speech only a Vosk recogniser restricted to
   the grammar `["claude", "[unk]"]` runs. It is a few percent of the cost of
   full recognition.
3. **Confirmation and command.** When the keyword recogniser hears "claude",
   the audio of the current utterance (kept in memory only) is replayed into a
   free-form recogniser. This is why "Claude open my downloads" said in one
   breath keeps the word "open". The wake word counts only if the free-form
   text starts with an accepted variant (after fillers like "hey"); otherwise
   the utterance is dropped. The two stages check each other: "I saved it to
   the cloud" doesn't get past the keyword stage, and a keyword false alarm
   doesn't get past the free-form stage.
4. The text after the wake word is delivered to `on_command`. If there is
   none, `on_wake` has already fired and the next utterance (8 s window) is
   the command. `on_wake` fires as soon as the wake word is confirmed, also
   when the command follows in the same breath, so the UI can switch to
   *listening* straight away.

### Is "claude" in the model's vocabulary?

Yes. With `vosk-model-small-en-us-0.15`, "claude" is in the vocabulary (Vosk
prints *"Ignoring word missing in vocabulary"* for words that are not; it does
not for "claude", "claud", "clawed", "clod", "cloud"). Tests with
synthesised speech showed:

- The keyword grammar works best with **only** `"claude"`. Adding homophones
  such as "clod" or "clawed" to the grammar split the score between words that
  sound the same, and confidence dropped from 1.0 to about 0.4.
- The free-form recogniser usually writes "claude", but it may write a
  sound-alike. So the free-form check accepts `claude, claud, clawed, clod,
  cloud, claudia, clyde`. Accepting "cloud" here is safe because the keyword
  stage (which has no "cloud") has already filtered out ordinary "cloud"
  sentences.

These lists live in `WAKE_TABLE` in `claudedive/voice/segment.py`.

## Changing the wake word

Set `wake_word` in the settings and restart.
For a word that is not in `WAKE_TABLE`, the keyword grammar and the accepted
variants are just that word (a two-word phrase such as "hey computer" also
works). The word must be in the model's vocabulary: run the app with logging
at DEBUG and Vosk's own logging on to check, or pick a common English word.
Short words (one syllable) trigger by mistake more often; two or three
syllables work best. To add sound-alikes, add an entry to `WAKE_TABLE`:

```python
WAKE_TABLE["jarvis"] = {"spot": ("jarvis",), "accept": ("jarvis", "service")}
```

## Is listening all the time too demanding for my PC?

No. Measured on the development PC (Windows 11, Python 3.14, one process
running the real `Listener` with the real microphone in a normal room):

| What | Measured |
| --- | --- |
| Idle, listening for the wake word (25 s window, room noise included) | **0.44 % of one CPU core** |
| Muted (microphone closed) | 0.31 % of one core (Python's own background wake-ups) |
| Keyword recogniser while someone talks | 1.8 % of one core |
| Free-form recogniser while a command is decoded | 6.1 % of one core |
| RAM for the model and both recognisers | about **120 MB** working set (Windows reserves about 385 MB of commit, most of it never touched) |
| Model load and microphone open | 0.7 s |
| Model download (once) | 40 MB to `~/.claudedive/models/` |

The CPU numbers are `time.process_time()` over the window divided by the
wall time. The speech numbers come from 38 s of continuous synthesised speech
fed through the recognisers. In other words, listening all the time costs
less than a browser tab that is doing nothing. If you still want it off, mute
the microphone from the pill or the tray: the audio stream is then closed
and the Windows microphone indicator goes off.

## Privacy

- Audio is processed in memory, in 50 ms frames. The current utterance is
  kept in memory until it ends (at most 15 s while waiting for the wake word,
  30 s for a command), then dropped. Nothing is written to disk.
- Nothing is sent over the network. The only network access is the one-time
  model download from `https://alphacephei.com/vosk/models/`.
- Transcripts are not written to the log. To debug recognition set
  `CLAUDEDIVE_LOG_WORDS=1`; only then are commands and rejected wake words
  logged.
- Only the command text after the wake word is passed on to the app (and
  then to Claude Code as your task).
- Muting closes the audio device entirely; it is not a software "ignore".

## The speech model

`ensure_model(name, progress)` (in `claudedive/voice/model.py`):

- downloads `https://alphacephei.com/vosk/models/<name>.zip` over HTTPS only
  (a redirect to plain HTTP is refused),
- checks the SHA-256 of `vosk-model-small-en-us-0.15` against the pinned value
  `30f26242c4eb449f948e42cb302dd7a686cb29a3423a8367f99ff41780942498` and
  refuses a mismatch (other models have no pin and log a warning),
- extracts member by member, refusing absolute paths, drive letters, `..`,
  symlinks and archives that unpack to more than 8 GB,
- unpacks into a temporary folder next to the target and renames it into
  `~/.claudedive/models/<name>` in one step, so a half-finished download is
  never mistaken for a model.

The listener calls `ensure_model` itself when the model is missing. A UI with
a progress bar can call it first.

To use a bigger, more accurate model (for example
`vosk-model-en-us-0.22-lgraph`), set `stt_model` in the settings. It downloads
on first start without a pinned checksum. Expect more RAM and CPU.

## Robustness

- `Listener.start()` never raises. With no microphone or no model,
  `available` is `False` and the listener keeps trying in the background:
  the microphone every 3 s, the model every 60 s.
- If the stream stops delivering audio for 3 s (device unplugged, PC woke from
  sleep) it is closed and reopened.
- If the device refuses 16 kHz, it is opened at its own rate and resampled.
- Callbacks run on the listener thread; exceptions in them are logged and
  ignored. `stop()` is thread-safe and may be called from a callback.

## Troubleshooting

| Problem | Try |
| --- | --- |
| Pill says the microphone is unavailable | Windows Settings → Privacy & security → Microphone → allow desktop apps. Check the default input device in Sound settings. |
| Wake word not heard | Say "Claude" clearly at the start of the sentence. Check the level meter moves when you talk; if it barely moves, raise the input volume in Sound settings. |
| It wakes up by mistake | Usually TV or video in the room. Mute the mic, or pick a longer wake word. |
| Commands are misheard | The command text comes from Whisper (`whisper_model`, default `small.en`). Check that `faster-whisper` is installed; try `medium.en` for more accuracy at the cost of speed. Or use the text box. |
| Model download fails | Needs a connection to alphacephei.com once. A checksum error means the download was damaged or changed; delete any leftover `.part` files in `~/.claudedive/models/` and retry. |
| See what was recognised | Set `CLAUDEDIVE_LOG_WORDS=1` before starting. |
