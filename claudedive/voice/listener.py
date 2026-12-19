"""Always-on microphone listener: sounddevice + Vosk, all on this computer.

Audio is kept only in memory for the utterance being decoded. It is never
written to disk and never sent anywhere. Callbacks run on the listener thread;
the UI must marshal them to its own thread.
"""

from __future__ import annotations

import json
import logging
import queue
import threading
import time
from typing import Any, Callable

import numpy as np

from .model import DEFAULT_MODEL, ensure_model, is_model_dir, model_path
from .segment import (FRAME_BYTES, FRAME_SAMPLES, SAMPLE_RATE, VoiceCore,
                      log_words_enabled, wake_variants)

log = logging.getLogger("claudedive.voice")

DEVICE_RETRY_SECONDS = 3.0      # reopen the microphone after an error/unplug
MODEL_RETRY_SECONDS = 60.0      # retry a failed model download/load
STALL_SECONDS = 3.0             # no audio for this long = dead stream (sleep, unplug)


class VoskDecoder:
    """Adapter from vosk.KaldiRecognizer to the small Decoder protocol."""

    def __init__(self, model: Any, grammar: list[str] | None = None):
        import vosk
        if grammar is None:
            self.rec = vosk.KaldiRecognizer(model, SAMPLE_RATE)
        else:
            self.rec = vosk.KaldiRecognizer(model, SAMPLE_RATE, json.dumps(grammar))
        self.segments: list[str] = []

    def reset(self) -> None:
        self.rec.Reset()
        self.segments = []

    def feed(self, pcm: bytes) -> None:
        if self.rec.AcceptWaveform(pcm):
            text = json.loads(self.rec.Result()).get("text", "")
            if text:
                self.segments.append(text)

    def partial(self) -> str:
        p = json.loads(self.rec.PartialResult()).get("partial", "")
        return " ".join(self.segments + ([p] if p else []))

    def final(self) -> str:
        t = json.loads(self.rec.FinalResult()).get("text", "")
        out = " ".join(self.segments + ([t] if t else []))
        self.reset()
        return out


def _resample(block: np.ndarray, rate: int) -> np.ndarray:
    """Linear resample of an int16 block to 16 kHz (only used if the device
    refuses 16 kHz)."""
    if rate == SAMPLE_RATE or block.size == 0:
        return block
    n = max(1, int(round(block.size * SAMPLE_RATE / rate)))
    x = np.linspace(0, block.size - 1, n)
    return np.interp(x, np.arange(block.size), block.astype(np.float32)).astype(np.int16)


class Listener:
    def __init__(self, settings: Any,
                 on_wake: Callable[[], None],
                 on_partial: Callable[[str], None],
                 on_command: Callable[[str], None],
                 on_level: Callable[[float], None] | None = None):
        self.settings = settings
        self.on_wake = on_wake
        self.on_partial = on_partial
        self.on_command = on_command
        self.on_level = on_level
        self._muted = not bool(getattr(settings, "always_listen", True))
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._wakeup = threading.Event()
        self._thread: threading.Thread | None = None
        self._queue: queue.Queue[bytes] = queue.Queue(maxsize=200)   # ~10 s
        self._listen_now = False
        self._listen_timeout: float | None = None
        self._model: Any = None
        self._core: VoiceCore | None = None
        self._stream: Any = None
        self._stream_ok = False
        self._last_audio = 0.0
        self._device_seen = False

    # -- public API (contract) ---------------------------------------------
    @property
    def available(self) -> bool:
        """True when the model is loaded and a microphone is usable (it may be
        muted: muting closes the stream but the microphone is still there)."""
        if self._model is None:
            return False
        return self._stream_ok or (self._muted and self._device_seen)

    def start(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="claudedive-voice", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        with self._lock:
            self._stop.set()
            self._wakeup.set()
            t = self._thread
        if t and t is not threading.current_thread():
            t.join(timeout=3.0)
            self._close_stream()
        # Called from a callback on the listener thread: the loop sees the
        # stop flag right after the callback returns and closes the stream.

    def set_muted(self, muted: bool) -> None:
        self._muted = bool(muted)
        self._wakeup.set()

    def listen_now(self, timeout: float | None = None) -> None:
        self._listen_timeout = timeout
        self._listen_now = True
        self._wakeup.set()

    # -- thread ----------------------------------------------------------------
    def _run(self) -> None:
        next_model_try = 0.0
        next_device_try = 0.0
        while not self._stop.is_set():
            try:
                if self._model is None:
                    if time.monotonic() < next_model_try:
                        self._idle_wait(1.0)
                        continue
                    if not self._load_model():
                        next_model_try = time.monotonic() + MODEL_RETRY_SECONDS
                        continue

                if self._muted:
                    self._close_stream()
                    self._idle_wait(1.0)
                    continue

                if self._stream is None:
                    if time.monotonic() < next_device_try:
                        self._idle_wait(0.5)
                        continue
                    if not self._open_stream():
                        next_device_try = time.monotonic() + DEVICE_RETRY_SECONDS
                        continue

                self._pump()
            except Exception:
                log.exception("voice loop error; restarting the microphone")
                self._close_stream()
                next_device_try = time.monotonic() + DEVICE_RETRY_SECONDS
        self._close_stream()

    def _idle_wait(self, seconds: float) -> None:
        self._wakeup.wait(seconds)
        self._wakeup.clear()

    def _load_model(self) -> bool:
        name = getattr(self.settings, "stt_model", "") or DEFAULT_MODEL
        try:
            import vosk
            vosk.SetLogLevel(-1)
            path = model_path(name)
            if not is_model_dir(path):
                path = ensure_model(name)
            model = vosk.Model(str(path))
            wake = getattr(self.settings, "wake_word", "claude") or "claude"
            spot, _accept = wake_variants(wake)
            spotter = VoskDecoder(model, list(spot) + ["[unk]"])
            decoder = VoskDecoder(model)
            for d in (spotter, decoder):
                d.rec.SetWords(False)
            decoder = self._with_whisper(decoder, _accept)
            self._core = VoiceCore(spotter, decoder, wake, self.on_wake,
                                   self.on_partial, self.on_command, self.on_level)
            self._model = model
            log.info("speech model %s loaded", name)
            return True
        except Exception as exc:
            log.warning("speech model unavailable (%s); voice is off for now", exc)
            return False

    def _with_whisper(self, decoder: Any, accept: Any) -> Any:
        """Wrap the free-form decoder so Whisper writes the final command text."""
        name = getattr(self.settings, "whisper_model", "small.en")
        if not name:
            return decoder
        try:
            from . import whisper
            if not whisper.available():
                log.info("faster-whisper is not installed; using the small speech model")
                return decoder
            engine = whisper.WhisperEngine(name)
            engine.load_async()
            return whisper.HybridDecoder(decoder, engine, accept)
        except Exception as exc:
            log.warning("whisper setup failed (%s)", exc)
            return decoder

    def _open_stream(self) -> bool:
        try:
            import sounddevice as sd
        except Exception as exc:
            log.warning("sounddevice unavailable: %s", exc)
            return False
        self._drain()
        for rate in self._candidate_rates(sd):
            block = int(rate * FRAME_SAMPLES / SAMPLE_RATE)

            def callback(indata, frames, time_info, status, _rate=rate):
                data = bytes(indata)
                if _rate != SAMPLE_RATE:
                    data = _resample(np.frombuffer(data, dtype=np.int16), _rate).tobytes()
                try:
                    self._queue.put_nowait(data)
                except queue.Full:
                    try:
                        self._queue.get_nowait()
                        self._queue.put_nowait(data)
                    except queue.Empty:
                        pass
            try:
                stream = sd.RawInputStream(samplerate=rate, channels=1, dtype="int16",
                                           blocksize=block, callback=callback)
                stream.start()
            except Exception as exc:
                log.debug("microphone open at %s Hz failed: %s", rate, exc)
                continue
            self._stream = stream
            self._stream_ok = True
            self._device_seen = True
            self._last_audio = time.monotonic()
            log.info("microphone open (%s Hz)", rate)
            return True
        self._stream_ok = False
        self._device_seen = False
        log.info("no microphone available; retrying in %.0f s", DEVICE_RETRY_SECONDS)
        return False

    @staticmethod
    def _candidate_rates(sd: Any) -> list[int]:
        rates = [SAMPLE_RATE]
        try:
            info = sd.query_devices(kind="input")
            native = int(info.get("default_samplerate") or 0)
            if native and native != SAMPLE_RATE:
                rates.append(native)
        except Exception:
            return []          # no input device at all
        return rates

    def _close_stream(self) -> None:
        stream, self._stream = self._stream, None
        self._stream_ok = False
        if stream is not None:
            try:
                stream.stop()
            except Exception:
                pass
            try:
                stream.close()
            except Exception:
                pass
            log.info("microphone closed")
        if self._core is not None:
            self._core.reset()
        self._drain()

    def _drain(self) -> None:
        try:
            while True:
                self._queue.get_nowait()
        except queue.Empty:
            pass

    def _pump(self) -> None:
        """Process audio until muted, stopped or the stream dies."""
        core = self._core
        assert core is not None
        pending = b""
        while not self._stop.is_set() and not self._muted:
            if self._listen_now:
                self._listen_now = False
                core.listen_now(self._listen_timeout)
            try:
                data = self._queue.get(timeout=0.25)
            except queue.Empty:
                stream = self._stream
                dead = stream is None or not getattr(stream, "active", True)
                if dead or time.monotonic() - self._last_audio > STALL_SECONDS:
                    log.info("microphone stopped delivering audio; reopening")
                    self._close_stream()
                    return
                continue
            self._last_audio = time.monotonic()
            pending += data
            while len(pending) >= FRAME_BYTES:
                frame, pending = pending[:FRAME_BYTES], pending[FRAME_BYTES:]
                core.process(frame)
        if self._muted:
            self._close_stream()


__all__ = ["Listener", "VoskDecoder", "log_words_enabled"]
