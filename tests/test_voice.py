"""Tests for claudedive.voice that need no microphone, no network and no model."""

from __future__ import annotations

import io
import sys
import threading
import time
import types
import zipfile
from pathlib import Path

import numpy as np
import pytest

from claudedive.voice import model as vmodel
from claudedive.voice import segment as seg
from claudedive.voice.segment import (FRAME_BYTES, FRAME_SAMPLES, EnergyVAD, VoiceCore,
                                      level_from_rms, strip_wake, wake_variants)

# ---------------------------------------------------------------------------
# Synthetic audio: each word is a run of frames with a constant sample value.
# The fake recognisers map that value back to the word.
VOCAB = ["claude", "open", "my", "downloads", "stop", "hey", "i", "asked", "about", "it",
         "cloud", "what", "time"]


def word_frames(word: str, n: int = 6) -> list[bytes]:
    value = 2000 + 100 * VOCAB.index(word)
    return [np.full(FRAME_SAMPLES, value, dtype=np.int16).tobytes()] * n


def silence(seconds: float) -> list[bytes]:
    return [bytes(FRAME_BYTES)] * int(round(seconds / seg.FRAME_SECONDS))


def say(*words: str) -> list[bytes]:
    frames: list[bytes] = []
    for w in words:
        frames += word_frames(w)
    return frames


class FakeDecoder:
    """Decodes the synthetic audio above. ``spot`` limits output like a grammar.
    ``rename`` lets a test make the free-form model mishear a word."""

    def __init__(self, spot: list[str] | None = None, rename: dict[str, str] | None = None):
        self.spot = spot
        self.rename = rename or {}
        self.fed = 0
        self.words: list[str] = []
        self._last = None

    def reset(self) -> None:
        self.words = []
        self._last = None

    def feed(self, pcm: bytes) -> None:
        self.fed += 1
        v = int(np.frombuffer(pcm, dtype=np.int16)[0])
        if v == 0:
            self._last = None
            return
        if v == self._last:
            return
        self._last = v
        w = VOCAB[(v - 2000) // 100]
        w = self.rename.get(w, w)
        if self.spot is not None and w not in self.spot:
            w = "[unk]"
        self.words.append(w)

    def partial(self) -> str:
        return " ".join(self.words)

    def final(self) -> str:
        out = " ".join(self.words)
        self.reset()
        return out


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def make_core(**kw):
    ev: list[tuple] = []
    clock = kw.pop("clock", Clock())
    spotter = kw.pop("spotter", FakeDecoder(spot=["claude"]))
    decoder = kw.pop("decoder", FakeDecoder())
    core = VoiceCore(spotter, decoder, kw.pop("wake_word", "claude"),
                     on_wake=lambda: ev.append(("wake",)),
                     on_partial=lambda t: ev.append(("partial", t)),
                     on_command=lambda t: ev.append(("command", t)),
                     on_level=lambda v: ev.append(("level", v)),
                     clock=clock, **kw)
    return core, ev, clock, spotter, decoder


def run(core, frames, clock=None):
    for f in frames:
        core.process(f)
        if clock is not None:
            clock.t += seg.FRAME_SECONDS


def kinds(ev, *names):
    return [e for e in ev if e[0] in names]


# ---------------------------------------------------------------------------
# Pure helpers

def test_level_range():
    assert level_from_rms(0) == 0.0
    assert level_from_rms(32768 * 10 ** (-60 / 20)) == pytest.approx(0.0, abs=1e-6)
    assert level_from_rms(32767) == 1.0
    assert 0.0 < level_from_rms(1000) < 1.0


def test_wake_variants_table_and_custom():
    spot, accept = wake_variants("Claude")
    assert spot == ("claude",)
    assert "claude" in accept and "clawed" in accept and "cloud" in accept
    assert wake_variants("Jarvis") == (("jarvis",), ("jarvis",))
    assert wake_variants("") == wake_variants("claude")


@pytest.mark.parametrize("text,expected", [
    ("claude open my downloads", (True, "open my downloads")),
    ("hey claude what time", (True, "what time")),
    ("okay clawed stop", (True, "stop")),
    ("[unk] claude stop", (True, "stop")),
    ("claude", (True, "")),
    ("claude claude open", (True, "open")),
    ("i asked claude about it", (False, "")),
    ("open my downloads", (False, "")),
    ("", (False, "")),
])
def test_strip_wake(text, expected):
    _, accept = wake_variants("claude")
    assert strip_wake(text, accept) == expected


def test_strip_wake_multiword_phrase():
    assert strip_wake("hey computer open mail", ["hey computer"]) == (True, "open mail")


def test_vad_start_end_and_hysteresis():
    vad = EnergyVAD(end_silence=0.8)
    events = [vad.update(f) for f in silence(1.0)]
    assert set(events) == {None}
    events = [vad.update(f) for f in say("open")]
    assert events[1] == "start" and events.count("start") == 1
    events = [vad.update(f) for f in silence(0.75)]
    assert "end" not in events                      # a short pause is not the end
    events = [vad.update(f) for f in silence(0.1)]
    assert "end" in events


def test_vad_absorbs_steady_hum():
    vad = EnergyVAD()
    for f in silence(1):
        vad.update(f)
    hum =np.full(FRAME_SAMPLES, 400, dtype=np.int16).tobytes()
    events = [vad.update(hum) for _ in range(20 * 90)]   # 90 s of constant hum
    assert events.count("start") >= 1
    assert not vad.in_speech                               # floor rose; hum is now quiet
    assert vad.threshold > 400


# ---------------------------------------------------------------------------
# State machine

def test_idle_noise_runs_no_recogniser():
    core, ev, clock, spotter, decoder = make_core()
    run(core, silence(5), clock)
    assert spotter.fed == 0 and decoder.fed == 0
    assert len(kinds(ev, "level")) == 100              # 20 per second


def test_wake_and_command_in_one_utterance():
    core, ev, clock, spotter, decoder = make_core()
    run(core, silence(1) + say("claude", "open", "my", "downloads") + silence(1), clock)
    assert kinds(ev, "wake") == [("wake",)]
    assert kinds(ev, "command") == [("command", "open my downloads")]
    partials = [t for _, t in kinds(ev, "partial")]
    assert partials[-1] == "open my downloads"
    assert all(not p.startswith("claude") for p in partials)
    assert core.state == seg.IDLE


def test_first_command_word_not_lost_without_pause():
    # Spotter only reports the keyword late; the replayed buffer still has "open".
    class LateSpotter(FakeDecoder):
        def partial(self):
            return "claude" if len(self.words) >= 3 else ""
    core, ev, clock, *_ = make_core(spotter=LateSpotter(spot=["claude"]))
    run(core, silence(1) + say("claude", "open", "my", "downloads") + silence(1), clock)
    assert kinds(ev, "command") == [("command", "open my downloads")]


def test_bare_wake_then_command():
    core, ev, clock, *_ = make_core()
    run(core, silence(1) + say("claude") + silence(1.5), clock)
    assert kinds(ev, "wake") == [("wake",)]
    assert core.state == seg.ARMED
    run(core, silence(2) + say("open", "my", "downloads") + silence(1), clock)
    assert kinds(ev, "command") == [("command", "open my downloads")]
    assert core.state == seg.IDLE


def test_bare_wake_times_out():
    core, ev, clock, *_ = make_core()
    run(core, silence(1) + say("claude") + silence(1), clock)
    run(core, silence(9), clock)
    assert core.state == seg.IDLE
    run(core, say("open", "my", "downloads") + silence(1), clock)
    assert kinds(ev, "command") == []


def test_wake_in_middle_of_sentence_ignored():
    core, ev, clock, *_ = make_core()
    run(core, silence(1) + say("i", "asked", "claude", "about", "it") + silence(1), clock)
    assert kinds(ev, "command") == [] and kinds(ev, "wake") == []


def test_freeform_disagrees_rejects_wake():
    # The keyword grammar thinks it heard "claude"; the free-form model hears "cloud
    # open..." as something else entirely -> nothing happens.
    core, ev, clock, *_ = make_core(decoder=FakeDecoder(rename={"claude": "what"}))
    run(core, silence(1) + say("claude", "open", "my", "downloads") + silence(1), clock)
    assert ev and kinds(ev, "command") == [] and kinds(ev, "wake") == []


def test_freeform_variant_accepted():
    core, ev, clock, *_ = make_core(decoder=FakeDecoder(rename={"claude": "clawed"}))
    run(core, silence(1) + say("claude", "stop") + silence(1), clock)
    assert kinds(ev, "command") == [("command", "stop")]


def test_cloud_sentence_does_not_wake():
    core, ev, clock, spotter, decoder = make_core()
    run(core, silence(1) + say("i", "asked", "cloud", "about", "it") + silence(1), clock)
    assert kinds(ev, "command") == [] and decoder.fed == 0


def test_wake_detected_only_in_final_result():
    class FinalOnly(FakeDecoder):
        def partial(self):
            return ""
    core, ev, clock, *_ = make_core(spotter=FinalOnly(spot=["claude"]))
    run(core, silence(1) + say("claude", "stop") + silence(1), clock)
    assert kinds(ev, "command") == [("command", "stop")]


def test_listen_now_skips_wake_word():
    core, ev, clock, *_ = make_core()
    run(core, silence(1), clock)
    core.listen_now()
    run(core, say("what", "time") + silence(1), clock)
    assert kinds(ev, "command") == [("command", "what time")]
    run(core, say("open", "my", "downloads") + silence(1), clock)   # only once
    assert len(kinds(ev, "command")) == 1


def test_listen_now_during_utterance():
    core, ev, clock, *_ = make_core()
    run(core, silence(1) + say("open", "my"), clock)
    core.listen_now()
    run(core, say("downloads") + silence(1), clock)
    assert kinds(ev, "command") == [("command", "open my downloads")]


def test_callback_errors_do_not_break_the_loop():
    def boom(*_a):
        raise RuntimeError("ui bug")
    core = VoiceCore(FakeDecoder(spot=["claude"]), FakeDecoder(), "claude",
                     boom, boom, boom, boom)
    run(core, silence(1) + say("claude", "stop") + silence(1))
    run(core, say("claude", "stop") + silence(1))


def test_custom_wake_word():
    VOCAB.append("jarvis")
    try:
        core, ev, clock, *_ = make_core(wake_word="Jarvis", spotter=FakeDecoder(spot=["jarvis"]))
        run(core, silence(1) + say("jarvis", "stop") + silence(1), clock)
        run(core, say("claude", "open") + silence(1), clock)
        assert kinds(ev, "command") == [("command", "stop")]
    finally:
        VOCAB.remove("jarvis")


def test_long_noise_is_capped():
    core, ev, clock, spotter, decoder = make_core(max_spot_seconds=2.0)
    run(core, say("open") * 20, clock)             # 6 s of "speech" with no wake word
    assert not core.in_utterance or len(core.buf) < 40


def test_no_transcripts_in_logs_by_default(caplog, monkeypatch):
    monkeypatch.delenv("CLAUDEDIVE_LOG_WORDS", raising=False)
    caplog.set_level("DEBUG", logger="claudedive.voice")
    core, ev, clock, *_ = make_core()
    run(core, silence(1) + say("claude", "open", "my", "downloads") + silence(1), clock)
    assert "downloads" not in caplog.text
    monkeypatch.setenv("CLAUDEDIVE_LOG_WORDS", "1")
    run(core, say("claude", "open", "my", "downloads") + silence(1), clock)
    assert "downloads" in caplog.text


# ---------------------------------------------------------------------------
# Model download / install safety

@pytest.fixture
def data_home(tmp_path, monkeypatch):
    monkeypatch.setattr(vmodel, "data_dir", lambda: tmp_path)
    return tmp_path


def make_zip(path: Path, members: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return path


GOOD = {"m/am/final.mdl": b"am", "m/conf/model.conf": b"conf", "m/README": b"hi"}


def test_install_zip_ok(data_home, tmp_path):
    z = make_zip(tmp_path / "a.zip", GOOD)
    out = vmodel.install_zip(z, "test-model", vmodel.sha256_file(z))
    assert out == data_home / "models" / "test-model"
    assert (out / "am" / "final.mdl").read_bytes() == b"am"
    assert [p.name for p in (data_home / "models").iterdir()] == ["test-model"]   # temp cleaned


def test_install_zip_checksum_mismatch(data_home, tmp_path):
    z = make_zip(tmp_path / "a.zip", GOOD)
    with pytest.raises(vmodel.ModelError, match="checksum"):
        vmodel.install_zip(z, "test-model", "0" * 64)
    assert not (data_home / "models" / "test-model").exists()


def test_default_model_is_pinned(data_home, tmp_path):
    assert len(vmodel.PINNED_SHA256[vmodel.DEFAULT_MODEL]) == 64
    z = make_zip(tmp_path / "a.zip", GOOD)
    with pytest.raises(vmodel.ModelError, match="checksum"):
        vmodel.install_zip(z, vmodel.DEFAULT_MODEL)     # tampered zip refused


@pytest.mark.parametrize("bad", ["/abs/file", "../escape", "m/../../escape",
                                 "C:/windows/x", "m\\..\\..\\x"])
def test_unsafe_zip_members_rejected(data_home, tmp_path, bad):
    members = dict(GOOD)
    members[bad] = b"x"
    z = make_zip(tmp_path / "a.zip", members)
    with pytest.raises(vmodel.ModelError, match="unsafe"):
        vmodel.install_zip(z, "test-model", vmodel.sha256_file(z))
    assert not (data_home / "models" / "test-model").exists()


def test_symlink_member_rejected(data_home, tmp_path):
    z = tmp_path / "a.zip"
    with zipfile.ZipFile(z, "w") as zf:
        for k, v in GOOD.items():
            zf.writestr(k, v)
        info = zipfile.ZipInfo("m/link")
        info.external_attr = (0o120777 << 16)
        zf.writestr(info, "/etc/passwd")
    with pytest.raises(vmodel.ModelError, match="link"):
        vmodel.install_zip(z, "test-model", vmodel.sha256_file(z))


def test_zip_without_model_rejected(data_home, tmp_path):
    z = make_zip(tmp_path / "a.zip", {"x/readme.txt": b"no model"})
    with pytest.raises(vmodel.ModelError, match="does not contain"):
        vmodel.install_zip(z, "test-model", vmodel.sha256_file(z))


@pytest.mark.parametrize("name", ["../evil", "a/b", "", "..", "a\\b", "C:x"])
def test_bad_model_names(name):
    with pytest.raises(vmodel.ModelError):
        vmodel.model_path(name)


def test_download_requires_https(tmp_path):
    with pytest.raises(vmodel.ModelError, match="HTTPS"):
        vmodel.download("http://alphacephei.com/x.zip", tmp_path / "x")


def test_redirect_to_http_refused():
    h = vmodel._HttpsOnlyRedirect()
    with pytest.raises(vmodel.ModelError):
        h.redirect_request(None, None, 302, "Found", {}, "http://evil.example/x.zip")


def test_ensure_model_existing_does_not_download(data_home, monkeypatch):
    d = data_home / "models" / "test-model"
    (d / "am").mkdir(parents=True)
    (d / "am" / "final.mdl").write_bytes(b"x")
    (d / "conf").mkdir()
    monkeypatch.setattr(vmodel, "download", lambda *a, **k: pytest.fail("downloaded"))
    seen = []
    assert vmodel.ensure_model("test-model", seen.append) == d
    assert seen == [1.0]


def test_ensure_model_downloads_and_installs(data_home, monkeypatch, tmp_path):
    src = make_zip(tmp_path / "src.zip", GOOD)
    monkeypatch.setitem(vmodel.PINNED_SHA256, "test-model", vmodel.sha256_file(src))
    calls = []

    def fake_download(url, dest, progress=None, timeout=30.0):
        calls.append(url)
        Path(dest).write_bytes(src.read_bytes())
        progress and progress(0.5)
    monkeypatch.setattr(vmodel, "download", fake_download)
    out = vmodel.ensure_model("test-model")
    assert calls == ["https://alphacephei.com/vosk/models/test-model.zip"]
    assert vmodel.is_model_dir(out)
    assert not list((data_home / "models").glob("*.part"))


# ---------------------------------------------------------------------------
# Listener (threads, device handling) with fakes

class Settings:
    wake_word = "claude"
    always_listen = True
    stt_model = "test-model"


def test_listener_start_without_model_or_mic(monkeypatch, data_home):
    from claudedive.voice import listener as vl
    monkeypatch.setattr(vl, "ensure_model", lambda name: (_ for _ in ()).throw(OSError("offline")))
    li = vl.Listener(Settings(), lambda: None, lambda t: None, lambda t: None)
    li.start()                      # must not raise
    time.sleep(0.3)
    assert li.available is False
    li.stop()
    assert not li._thread.is_alive()


class FakeStream:
    instances: list["FakeStream"] = []

    def __init__(self, samplerate, channels, dtype, blocksize, callback):
        self.callback = callback
        self.active = False
        self.closed = False
        FakeStream.instances.append(self)

    def start(self):
        self.active = True
        def feed():
            while self.active:
                self.callback(bytes(FRAME_BYTES), FRAME_SAMPLES, None, None)
                time.sleep(0.01)
        threading.Thread(target=feed, daemon=True).start()

    def stop(self):
        self.active = False

    def close(self):
        self.closed = True


def _fake_listener(monkeypatch, levels):
    from claudedive.voice import listener as vl
    sd = types.SimpleNamespace(RawInputStream=FakeStream,
                               query_devices=lambda kind=None: {"default_samplerate": 16000.0})
    monkeypatch.setitem(sys.modules, "sounddevice", sd)
    FakeStream.instances.clear()
    li = vl.Listener(Settings(), lambda: None, lambda t: None, lambda t: None, levels.append)

    def fake_load():
        li._core = VoiceCore(FakeDecoder(spot=["claude"]), FakeDecoder(), "claude",
                             li.on_wake, li.on_partial, li.on_command, li.on_level)
        li._model = object()
        return True
    monkeypatch.setattr(li, "_load_model", fake_load)
    return li


def wait_for(cond, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_listener_mute_closes_stream(monkeypatch):
    levels: list[float] = []
    li = _fake_listener(monkeypatch, levels)
    li.start()
    assert wait_for(lambda: li.available and levels)
    li.set_muted(True)
    assert wait_for(lambda: FakeStream.instances[0].closed)
    assert li._stream is None
    assert li.available            # muted, but the microphone is still there
    li.set_muted(False)
    assert wait_for(lambda: len(FakeStream.instances) == 2 and FakeStream.instances[1].active)
    li.stop()
    assert FakeStream.instances[1].closed


def test_listener_reopens_after_stall(monkeypatch):
    from claudedive.voice import listener as vl
    monkeypatch.setattr(vl, "STALL_SECONDS", 0.3)
    monkeypatch.setattr(vl, "DEVICE_RETRY_SECONDS", 0.1)
    li = _fake_listener(monkeypatch, [])
    li.start()
    assert wait_for(lambda: li.available)
    FakeStream.instances[0].active = False        # device unplugged / PC slept
    assert wait_for(lambda: len(FakeStream.instances) >= 2 and li.available, timeout=5)
    li.stop()


def test_listener_stop_from_callback(monkeypatch):
    li = _fake_listener(monkeypatch, [])
    holder = {}

    def level(_v):
        holder.setdefault("done", True)
        li.stop()
    li.on_level = level
    li.start()
    assert wait_for(lambda: li._thread is not None and not li._thread.is_alive())
    assert FakeStream.instances[0].closed


def test_hybrid_decoder_prefers_whisper_and_keeps_wake_word():
    from claudedive.voice.whisper import HybridDecoder

    class Fast:
        def reset(self): pass
        def feed(self, pcm): pass
        def partial(self): return "claude open my down"
        def final(self): return "claude open my down loads"

    class Engine:
        ready = True
        text = "Claude, open my Downloads."
        def transcribe(self, pcm): return self.text

    eng = Engine()
    d = HybridDecoder(Fast(), eng, ("claude", "cloud"))
    d.feed(b"\x00\x00")
    assert d.partial() == "claude open my down"
    assert d.final() == "Claude, open my Downloads."
    eng.text = "Lord, open my Downloads."        # wake word misheard by Whisper
    assert d.final().startswith("claude ")
    eng.text = ""                                 # Whisper failed -> Vosk text
    assert d.final() == "claude open my down loads"
    eng.ready = False
    assert d.final() == "claude open my down loads"
