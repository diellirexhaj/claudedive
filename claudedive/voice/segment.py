"""Pure voice logic: energy VAD, wake-word handling and the listening state machine.

Nothing in this module touches the microphone, the network or the disk, so it
can be tested with synthetic PCM and fake recognisers.

Audio format everywhere: 16 kHz, mono, signed 16-bit little-endian PCM,
delivered in 50 ms frames (800 samples, 1600 bytes).
"""

from __future__ import annotations

import logging
import math
import os
import re
import time
from collections import deque
from typing import Callable, Iterable, Protocol

import numpy as np

log = logging.getLogger("claudedive.voice")

SAMPLE_RATE = 16000
FRAME_SAMPLES = 800                 # 50 ms -> on_level about 20 times a second
FRAME_BYTES = FRAME_SAMPLES * 2
FRAME_SECONDS = FRAME_SAMPLES / SAMPLE_RATE

# Words the user may put in front of the wake word ("hey Claude ...").
FILLERS = frozenset({"hey", "hi", "hello", "ok", "okay", "yo", "oh", "so", "um", "uh", "a", "the"})

# Wake words that need special handling for the small English Vosk model.
#   spot:   words given to the tiny keyword grammar. Only the exact word: in
#           vosk-model-small-en-us-0.15 "claude" IS in the vocabulary, and
#           adding homophones such as "clod" or "clawed" to the grammar splits
#           the probability mass and lowers the confidence of the real word.
#   accept: words the free-form recogniser may write for the wake word. The
#           free-form model sometimes spells "Claude" as one of these. "cloud"
#           is safe here because the keyword grammar (which has no "cloud")
#           already rejected sentences that merely contain "cloud".
WAKE_TABLE: dict[str, dict[str, tuple[str, ...]]] = {
    "claude": {
        "spot": ("claude",),
        "accept": ("claude", "claud", "clawed", "clawd", "clod", "cloud", "claudia", "clyde",
                   "klaud", "klaude", "claudie"),
    },
}

# How far into an utterance the wake word may appear (after fillers) and still
# count. "Claude open ..." counts; "I asked Claude about it" does not.
WAKE_MAX_POSITION = 1


def log_words_enabled() -> bool:
    """Transcripts are only logged when CLAUDEDIVE_LOG_WORDS=1."""
    return os.environ.get("CLAUDEDIVE_LOG_WORDS", "") == "1"


def normalise(text: str) -> str:
    text = text.lower().replace("[unk]", " ")
    text = re.sub(r"[^a-z0-9' ]+", " ", text)
    return " ".join(text.split())


def wake_variants(wake_word: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return (spot_words, accept_words) for a wake word.

    A multi-word wake phrase ("hey computer") is supported: the phrase is
    spotted as a whole and accepted as a whole.
    """
    word = normalise(wake_word or "claude") or "claude"
    entry = WAKE_TABLE.get(word)
    if entry:
        return entry["spot"], entry["accept"]
    return (word,), (word,)


def strip_wake(text: str, accept: Iterable[str],
               max_position: int = WAKE_MAX_POSITION) -> tuple[bool, str]:
    """Find the wake word near the start of ``text`` and return what follows.

    Returns (found, rest). Leading fillers ("hey", "okay") are skipped. The wake
    word may be preceded by at most ``max_position`` other words.
    """
    words = normalise(text).split()
    phrases = sorted((normalise(a).split() for a in accept), key=len, reverse=True)
    i = 0
    skipped = 0
    while i < len(words):
        for p in phrases:
            if p and words[i:i + len(p)] == p:
                rest = words[i + len(p):]
                # "Claude Claude open ..." -> drop the repeat
                while rest and any(rest[:len(q)] == q for q in phrases if q):
                    q = next(q for q in phrases if q and rest[:len(q)] == q)
                    rest = rest[len(q):]
                return True, " ".join(rest)
        if words[i] in FILLERS:
            i += 1
            continue
        skipped += 1
        if skipped > max_position:
            break
        i += 1
    return False, ""


def contains_word(text: str, words: Iterable[str]) -> bool:
    t = f" {normalise(text)} "
    return any(f" {normalise(w)} " in t for w in words if normalise(w))


def rms(frame: bytes) -> float:
    if not frame:
        return 0.0
    a = np.frombuffer(frame, dtype=np.int16).astype(np.float32)
    if a.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(a * a)))


def level_from_rms(value: float) -> float:
    """Map int16 RMS to a 0..1 meter value (-60 dBFS -> 0, -10 dBFS -> 1)."""
    if value <= 0:
        return 0.0
    db = 20.0 * math.log10(value / 32768.0)
    return max(0.0, min(1.0, (db + 60.0) / 50.0))


class EnergyVAD:
    """Very small energy voice-activity detector with an adaptive noise floor.

    ``update(frame)`` returns "start", "end" or None. Start needs
    ``start_frames`` loud frames in a row; end needs ``end_silence`` seconds
    of quiet. The noise floor follows quiet levels quickly and loud levels
    slowly (about 25 s), so a steady fan or hum is absorbed instead of
    keeping the recogniser busy forever.
    """

    def __init__(self, end_silence: float = 0.8, start_frames: int = 2,
                 ratio: float = 3.0, min_rms: float = 150.0,
                 frame_seconds: float = FRAME_SECONDS):
        self.end_frames = max(1, int(round(end_silence / frame_seconds)))
        self.start_frames = start_frames
        self.ratio = ratio
        self.min_rms = min_rms
        self.floor: float | None = None
        self.in_speech = False
        self._loud = 0
        self._quiet = 0

    @property
    def threshold(self) -> float:
        floor = self.floor or 0.0
        return max(floor * self.ratio, self.min_rms)

    def _track_floor(self, value: float) -> None:
        if self.floor is None:
            self.floor = value
        elif value < self.floor:
            self.floor = 0.8 * self.floor + 0.2 * value
        else:
            self.floor = 0.998 * self.floor + 0.002 * value
        self.floor = max(self.floor, 1.0)

    def update_rms(self, value: float) -> str | None:
        on = self.threshold
        off = on * 0.6
        event = None
        if not self.in_speech:
            self._loud = self._loud + 1 if value >= on else 0
            if self._loud >= self.start_frames:
                self.in_speech = True
                self._quiet = 0
                event = "start"
        else:
            self._quiet = self._quiet + 1 if value < off else 0
            if self._quiet >= self.end_frames:
                self.in_speech = False
                self._loud = 0
                event = "end"
        self._track_floor(value)
        return event

    def update(self, frame: bytes) -> str | None:
        return self.update_rms(rms(frame))

    def force_end(self) -> None:
        self.in_speech = False
        self._loud = 0
        self._quiet = 0


class Decoder(Protocol):
    """What the state machine needs from a recogniser (Vosk or a fake)."""

    def reset(self) -> None: ...
    def feed(self, pcm: bytes) -> None: ...
    def partial(self) -> str: ...
    def final(self) -> str: ...


IDLE = "idle"
ARMED = "armed"       # wake word heard (or hotkey): next utterance is the command


class VoiceCore:
    """The listening state machine. Feed it 50 ms frames with ``process``.

    * Idle: the energy VAD gates everything. During speech only the keyword
      ``spotter`` runs.
    * When the spotter hears the wake word, the utterance audio kept in memory
      is replayed into the free-form ``decoder``, which then follows live
      audio. The wake word is confirmed when the free-form text starts with
      an accepted variant; then ``on_wake`` fires and partials are sent.
    * At the end of the utterance (``end_silence`` of quiet) the free-form
      text minus the wake word is the command. If nothing followed the wake
      word, the next utterance within ``arm_timeout`` seconds is the command.
    """

    def __init__(self, spotter: Decoder, decoder: Decoder, wake_word: str,
                 on_wake: Callable[[], None],
                 on_partial: Callable[[str], None],
                 on_command: Callable[[str], None],
                 on_level: Callable[[float], None] | None = None,
                 end_silence: float = 0.8, arm_timeout: float = 8.0,
                 preroll: float = 0.3, max_spot_seconds: float = 15.0,
                 max_command_seconds: float = 30.0,
                 clock: Callable[[], float] = time.monotonic,
                 vad: EnergyVAD | None = None):
        self.spotter = spotter
        self.decoder = decoder
        self.spot_words, self.accept_words = wake_variants(wake_word)
        self.on_wake = on_wake
        self.on_partial = on_partial
        self.on_command = on_command
        self.on_level = on_level
        self.arm_timeout = arm_timeout
        self.clock = clock
        self.vad = vad or EnergyVAD(end_silence=end_silence)
        self.preroll: deque[bytes] = deque(maxlen=max(1, int(round(preroll / FRAME_SECONDS))))
        self.max_spot_frames = int(max_spot_seconds / FRAME_SECONDS)
        self.max_command_frames = int(max_command_seconds / FRAME_SECONDS)

        self.state = IDLE
        self.deadline = 0.0
        self.in_utterance = False
        self.mode = "spot"            # "spot" or "command" for the current utterance
        self.buf: list[bytes] = []
        self.candidate = False        # spotter heard the wake word
        self.confirmed = False        # free-form text starts with the wake word
        self.last_partial = ""

    # -- public ---------------------------------------------------------
    def listen_now(self, timeout: float | None = None) -> None:
        """Skip the wake word once: the next (or current) utterance is the command.
        ``timeout`` overrides how long to wait for it (default ``arm_timeout``)."""
        self.state = ARMED
        self.deadline = self.clock() + (timeout or self.arm_timeout)
        if self.in_utterance and self.mode == "spot":
            self._switch_to_command()

    def reset(self) -> None:
        self.state = IDLE
        self.in_utterance = False
        self.buf = []
        self.preroll.clear()
        self.vad.force_end()
        self.candidate = self.confirmed = False
        self.last_partial = ""

    def process(self, frame: bytes) -> None:
        value = rms(frame)
        if self.on_level is not None:
            _safe(self.on_level, level_from_rms(value))
        event = self.vad.update_rms(value)

        if not self.in_utterance:
            if self.state == ARMED and self.clock() > self.deadline:
                self.state = IDLE
            if event == "start":
                self._begin(frame)
            else:
                self.preroll.append(frame)
            return

        self.buf.append(frame)
        self._feed(frame)
        limit = self.max_command_frames if self.mode == "command" or self.candidate else self.max_spot_frames
        if event == "end" or len(self.buf) >= limit:
            if event != "end":
                self.vad.force_end()
            self._finish()

    # -- internals -------------------------------------------------------
    def _begin(self, frame: bytes) -> None:
        self.in_utterance = True
        self.buf = list(self.preroll) + [frame]
        self.preroll.clear()
        self.candidate = self.confirmed = False
        self.last_partial = ""
        if self.state == ARMED:
            self.mode = "command"
            self.decoder.reset()
            for f in self.buf:
                self.decoder.feed(f)
            self._emit_partial()
        else:
            self.mode = "spot"
            self.spotter.reset()
            for f in self.buf:
                self.spotter.feed(f)
            self._check_spot(self.spotter.partial())

    def _switch_to_command(self) -> None:
        self.mode = "command"
        self.decoder.reset()
        for f in self.buf:
            self.decoder.feed(f)
        self._emit_partial()

    def _feed(self, frame: bytes) -> None:
        if self.mode == "command":
            self.decoder.feed(frame)
            self._emit_partial()
            return
        if not self.candidate:
            self.spotter.feed(frame)
            self._check_spot(self.spotter.partial())
            return
        self.decoder.feed(frame)
        self._emit_partial()

    def _check_spot(self, spot_text: str) -> None:
        if self.candidate or not contains_word(spot_text, self.spot_words):
            return
        # Keyword heard: replay the utterance so far into the free-form decoder.
        self.candidate = True
        self.decoder.reset()
        for f in self.buf:
            self.decoder.feed(f)
        self._emit_partial()

    def _emit_partial(self) -> None:
        text = self.decoder.partial()
        if self.mode == "command":
            found, rest = strip_wake(text, self.spot_words, max_position=0)
            shown = rest if found else normalise(text)
        else:
            found, rest = strip_wake(text, self.accept_words)
            if not found:
                return
            if not self.confirmed:
                self.confirmed = True
                _safe(self.on_wake)
            shown = rest
        if shown and shown != self.last_partial:
            self.last_partial = shown
            _safe(self.on_partial, shown)

    def _finish(self) -> None:
        self.in_utterance = False
        buf, self.buf = self.buf, []
        if self.mode == "command":
            text = self.decoder.final()
            found, rest = strip_wake(text, self.spot_words, max_position=0)
            command = rest if found else normalise(text)
            if command:
                self.state = IDLE
                self._deliver(command)
            elif found:
                # "Claude" again while armed: keep waiting, restart the timer.
                self.deadline = self.clock() + self.arm_timeout
            return

        if not self.candidate:
            # The wake word may have been the last thing said; check the final result.
            if contains_word(self.spotter.final(), self.spot_words):
                self.candidate = True
                self.decoder.reset()
                for f in buf:
                    self.decoder.feed(f)
            else:
                return
        else:
            self.spotter.reset()

        text = self.decoder.final()
        found, rest = strip_wake(text, self.accept_words)
        if not found:
            if log_words_enabled():
                log.info("wake candidate rejected: %r", normalise(text))
            return
        if not self.confirmed:
            self.confirmed = True
            _safe(self.on_wake)
        if rest:
            self.state = IDLE
            self._deliver(rest)
        else:
            self.state = ARMED
            self.deadline = self.clock() + self.arm_timeout

    def _deliver(self, command: str) -> None:
        if log_words_enabled():
            log.info("command: %r", command)
        else:
            log.info("command received (%d words)", len(command.split()))
        _safe(self.on_command, command)


def _safe(fn: Callable, *args) -> None:
    try:
        fn(*args)
    except Exception:  # a UI callback must never kill the audio thread
        log.exception("voice callback failed")
