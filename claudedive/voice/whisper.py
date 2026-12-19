"""Whisper transcription of the spoken command (optional, local, offline).

Vosk's small model is good at spotting one wake word but poor at whole
sentences. When ``faster-whisper`` is installed, the command is transcribed
with a Whisper model instead: Vosk still spots the wake word and supplies the
live partial text, and Whisper produces the final text when the user stops
talking. Audio stays in memory and never leaves the computer; the model files
are downloaded once into ``~/.claudedive/models/whisper``.
"""

from __future__ import annotations

import logging
import threading
from typing import Any, Iterable

import numpy as np

from .. import config
from .segment import Decoder, strip_wake

log = logging.getLogger("claudedive.voice")

DEFAULT_WHISPER = "small.en"
# Biases Whisper towards the wake word and the kind of thing people say.
_PROMPT = "Claude, open Chrome and go to YouTube. Claude, show me the Downloads folder."


def whisper_dir():
    return config.DATA_DIR / "models" / "whisper"


def available() -> bool:
    try:
        import faster_whisper  # noqa: F401
    except Exception:
        return False
    return True


class WhisperEngine:
    """Loads the model once (in the background) and transcribes PCM buffers."""

    def __init__(self, name: str = DEFAULT_WHISPER):
        self.name = name or DEFAULT_WHISPER
        self._model: Any = None
        self._failed = False
        self._lock = threading.Lock()

    @property
    def ready(self) -> bool:
        return self._model is not None

    def load_async(self) -> None:
        threading.Thread(target=self.load, name="claudedive-whisper-load", daemon=True).start()

    def load(self) -> bool:
        with self._lock:
            if self._model is not None:
                return True
            if self._failed:
                return False
            try:
                from faster_whisper import WhisperModel
                folder = whisper_dir()
                folder.mkdir(parents=True, exist_ok=True)
                self._model = WhisperModel(self.name, device="cpu", compute_type="int8",
                                           download_root=str(folder))
                log.info("whisper model %s loaded", self.name)
                return True
            except Exception as exc:
                self._failed = True
                log.warning("whisper unavailable (%s); using the small speech model", exc)
                return False

    def transcribe(self, pcm: bytes) -> str:
        """Text for 16 kHz mono int16 PCM, or "" when the model is not ready."""
        if self._model is None or not pcm:
            return ""
        audio = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
        try:
            segments, _info = self._model.transcribe(
                audio, language="en" if self.name.endswith(".en") else None, beam_size=1,
                initial_prompt=_PROMPT, condition_on_previous_text=False,
                without_timestamps=True, vad_filter=False)
            # Drop segments Whisper itself thinks are not speech (noise, music).
            return " ".join(s.text.strip() for s in segments
                            if getattr(s, "no_speech_prob", 0.0) < 0.6).strip()
        except Exception:
            log.exception("whisper transcription failed")
            return ""


class HybridDecoder:
    """Vosk for live partials, Whisper for the final text.

    Implements the ``Decoder`` protocol used by ``VoiceCore``. If Whisper is
    not ready, or returns nothing, the Vosk text is used, so voice never stops
    working because of Whisper.
    """

    def __init__(self, fast: Decoder, engine: WhisperEngine, accept: Iterable[str]):
        self.fast = fast
        self.engine = engine
        self.accept = tuple(accept)
        self._pcm: list[bytes] = []

    def reset(self) -> None:
        self.fast.reset()
        self._pcm = []

    def feed(self, pcm: bytes) -> None:
        self.fast.feed(pcm)
        self._pcm.append(pcm)

    def partial(self) -> str:
        return self.fast.partial()

    def final(self) -> str:
        pcm, self._pcm = b"".join(self._pcm), []
        quick = self.fast.final()
        if not self.engine.ready:
            return quick
        text = self.engine.transcribe(pcm)
        if not text:
            return quick
        # Vosk heard the wake word but Whisper spelled it some other way:
        # keep the wake word so the command is not thrown away.
        if strip_wake(quick, self.accept)[0] and not strip_wake(text, self.accept)[0]:
            text = self.accept[0] + " " + text
        return text
