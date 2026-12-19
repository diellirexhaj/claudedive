"""Offscreen tests for the ClaudeDive UI widgets."""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_fonts = Path(os.environ.get("WINDIR", "C:/Windows"), "Fonts")
if _fonts.is_dir():
    os.environ.setdefault("QT_QPA_FONTDIR", str(_fonts))

import pytest

pytest.importorskip("PySide6")
from PySide6.QtWidgets import QApplication  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication(sys.argv)
    yield app


def pump(app, seconds: float) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.005)


def non_empty(pixmap) -> bool:
    if pixmap.isNull() or pixmap.width() == 0:
        return False
    img = pixmap.toImage()
    # some pixel must be non-transparent
    step = max(1, img.width() // 40)
    for y in range(0, img.height(), max(1, img.height() // 20)):
        for x in range(0, img.width(), step):
            if img.pixelColor(x, y).alpha() > 0:
                return True
    return False


class FakeSettings:
    pointer_speed = 4.0
    caption_seconds = 1.0
    hotkey = "ctrl+shift+space"
    model = "claude-opus-5-5"
    wake_word = "claude"
    always_listen = True
    confirm_risky = True
    custom_instructions = ""


def test_mascot_frames_and_assets(qapp, tmp_path):
    from claudedive.ui import theme
    for f in theme.FRAMES.values():
        assert len(f) == theme.MASCOT_H
        assert all(len(row) == theme.MASCOT_W for row in f)
    assert non_empty(theme.mascot_pixmap(64))
    assert not theme.mascot_icon().isNull()
    files = theme.export_assets(tmp_path)
    names = {p.name for p in files}
    assert {"mascot.svg", "mascot-256.png", "mascot.ico"} <= names
    assert (tmp_path / "mascot.ico").read_bytes()[:4] == b"\x00\x00\x01\x00"
    assert "<rect" in (tmp_path / "mascot.svg").read_text(encoding="utf-8")


def test_pill_states(qapp):
    from claudedive.ui.pill import STATES, Pill
    pill = Pill()
    seen = []
    pill.submitted.connect(seen.append)
    for st in STATES:
        pill.set_state(st)
        pill.set_level(0.6)
        pill.set_text(f"text for {st}", transcript=(st == "listening"))
        pump(qapp, 0.05)
        assert pill.state() == st
        assert non_empty(pill.grab())
    w_collapsed = pill.width()
    pill.expand(focus=False)
    pump(qapp, 0.4)
    assert pill.expanded and pill.width() > w_collapsed
    assert non_empty(pill.grab())
    pill.input.setText("open notepad")
    pill.input.returnPressed.emit()
    assert seen == ["open notepad"]
    pill.set_state("acting")
    pump(qapp, 0.05)
    assert pill.stop_btn.isVisibleTo(pill)
    stops = []
    pill.stop_clicked.connect(lambda: stops.append(1))
    pill.stop_btn.click()
    assert stops == [1]
    pill.set_state("idle")
    pill.collapse()
    pump(qapp, 0.4)
    assert not pill.expanded
    pill.close()


def test_overlay_pointer_annotations_caption(qapp):
    from claudedive.ui.overlay import Overlay
    ov = Overlay(FakeSettings(), close_buttons=False)
    ov.resize(800, 600)
    arrived = []
    ov.move_pointer(300, 200, "click", lambda: arrived.append(1))
    pump(qapp, 0.4)
    assert arrived == [1]
    a = ov.annotate("circle", 100, 100, 80, 80, text="here")
    b = ov.annotate("box", 200, 200, 120, 60)
    c = ov.annotate("arrow", 50, 50, x2=250, y2=250, text="look")
    d = ov.annotate("label", 400, 400, text="Step 1")
    assert len({a, b, c, d}) == 4 and ov.annotation_count == 4
    ov.caption("Hello from the test")
    ov.show_ring(300, 300)
    pump(qapp, 0.3)
    assert non_empty(ov.grab())
    ov.remove_annotation(a)
    assert ov.annotation_count == 3
    ov.clear()
    assert ov.annotation_count == 0
    ov.hide_ring()
    ov.hide_pointer()
    pump(qapp, 0.4)
    assert not ov.pointer.visible
    ov.close()


def test_overlay_close_buttons(qapp):
    from claudedive.ui.overlay import Overlay
    ov = Overlay(FakeSettings(), close_buttons=True)
    ov.resize(800, 600)
    i = ov.annotate("box", 100, 100, 100, 50)
    ann = ov._annotations[i]
    assert ann.close is not None
    ann.close._on_click()
    assert ov.annotation_count == 0
    ov.close()


def test_new_move_releases_previous_waiter(qapp):
    from claudedive.ui.overlay import Overlay
    s = FakeSettings()
    s.pointer_speed = 0.25
    ov = Overlay(s, close_buttons=False)
    ov.resize(800, 600)
    first = []
    ov.move_pointer(700, 500, "move", lambda: first.append(1))
    ov.move_pointer(10, 10, "move", None)
    assert first == [1]
    ov.close()


def test_pointer_easing_and_duration():
    from claudedive.ui.pointer import duration_for, ease_in_out_cubic
    assert ease_in_out_cubic(0) == 0 and ease_in_out_cubic(1) == 1
    assert abs(ease_in_out_cubic(0.5) - 0.5) < 1e-9
    assert duration_for(1000, 1.0) > duration_for(100, 1.0)
    assert duration_for(1000, 0.25) > duration_for(1000, 2.0)
    assert duration_for(1000, 4.0) < 0.1


def test_confirm_card(qapp):
    from claudedive.ui.confirm import ConfirmCard
    from claudedive.ui.overlay import Overlay
    ov = Overlay(FakeSettings(), close_buttons=False)
    card = ConfirmCard(ov)
    answers = []
    card.ask("Delete the file report.docx?", 400, 300, answers.append)
    pump(qapp, 0.05)
    assert card.pending
    assert ov._ring is not None
    assert non_empty(card.grab())
    card.allow_btn.click()
    assert answers == [True] and not card.pending and ov._ring is None
    card.ask("Send it?", None, None, answers.append)
    card.cancel()
    assert answers == [True, False]
    card.close()
    ov.close()


def test_confirm_keyboard(qapp):
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent
    from claudedive.ui.confirm import ConfirmCard
    card = ConfirmCard(None)
    answers = []
    card.ask("Pay?", None, None, answers.append)
    card.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier))
    card.ask("Pay?", None, None, answers.append)
    card.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier))
    assert answers == [False, True]
    card.close()


def test_welcome_and_settings_dialog(qapp):
    from claudedive.ui.confirm import WelcomeCard
    from claudedive.ui.settings_dialog import SettingsDialog
    w = WelcomeCard("ctrl+shift+space")
    w.present()
    pump(qapp, 0.05)
    assert non_empty(w.grab())
    w.close()
    s = FakeSettings()
    dlg = SettingsDialog(s)
    dlg.hotkey.setText("ctrl+alt+k")
    dlg.speed.setValue(200)
    out = dlg.result_settings()
    assert out.hotkey == "ctrl+alt+k" and out.pointer_speed == 2.0
    assert s.hotkey == "ctrl+shift+space"  # original untouched
    assert non_empty(dlg.grab())
    dlg.close()


def test_tray_menu(qapp):
    from claudedive.ui.tray import Tray
    t = Tray()
    labels = [a.text() for a in t.contextMenu().actions() if a.text()]
    for want in ("Ask Claude…", "Mute microphone", "Clear marks", "Settings…", "Start with Windows", "Quit"):
        assert want in labels
    muted = []
    t.mute_toggled.connect(muted.append)
    t.mute_action.trigger()
    assert muted == [True]
    t.set_muted(False)
    assert not t.mute_action.isChecked()


def test_hotkey_parsing_and_watcher():
    from claudedive.ui.hotkey import InputWatcher, MOD_CONTROL, MOD_SHIFT, parse_hotkey
    assert parse_hotkey("ctrl+shift+space") == (MOD_CONTROL | MOD_SHIFT, 0x20)
    assert parse_hotkey("Alt+F4")[1] == 0x73
    with pytest.raises(ValueError):
        parse_hotkey("ctrl+shift")
    w = InputWatcher()
    w._hooks_ok = True  # pretend hooks run, without installing any
    assert not w.user_active()
    w.note_real_input()
    assert w.user_active()
    w._last_real -= 2.0
    assert not w.user_active()
    # agent-tagged events are ignored
    w._tag = 0x1234
    assert w._is_agent(True, 0x1234) and not w._is_agent(True, 0)


def test_winutil_coordinates(qapp):
    from claudedive.ui import winutil
    lx, ly = winutil.real_to_logical(200, 100)
    rx, ry = winutil.logical_to_real(lx, ly)
    assert (rx, ry) == (200, 100)


def test_app_handlers_and_flow(qapp, tmp_path, monkeypatch):
    """Drive ClaudeDiveApp's IPC handlers and task flow with a fake Brain (no hooks, no server)."""
    import threading

    from claudedive import app as appmod
    from claudedive import config

    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "load_settings", lambda: config.Settings(pointer_speed=4.0))
    a = appmod.ClaudeDiveApp(qapp)
    a.overlay.resize(800, 600)

    class FakeBrain:
        def __init__(self):
            self.stopped = threading.Event()
            self.tasks = []

        def run(self, task, on_event, context=None):
            from claudedive.brain import Event
            self.tasks.append(task)
            on_event(Event("start"))
            on_event(Event("tool", "click", {"name": "click", "input": {"why": "open the menu"}}))
            on_event(Event("text", "Opening the menu"))
            self.stopped.wait(0.3)
            on_event(Event("stopped" if self.stopped.is_set() else "done", "All done"))

        def stop(self):
            self.stopped.set()

        @property
        def busy(self):
            return False

    fb = FakeBrain()
    a._brain = fb

    # status + pointer from a server-like thread
    res = {}

    def server_side():
        res["status"] = a._h_status({})
        res["pointer"] = a._h_pointer({"x": 100, "y": 100, "action": "click"})
        res["annotate"] = a._h_annotate({"shape": "box", "x": 10, "y": 10, "w": 50, "h": 50})
        res["confirm"] = a._h_confirm({"summary": "Send?", "x": None, "y": None})

    t = threading.Thread(target=server_side)
    t.start()
    end = time.monotonic() + 3
    while time.monotonic() < end and not a.confirm.pending:
        pump(qapp, 0.02)
    assert a.confirm.pending
    assert a.pill.state() == "waiting"
    a.confirm.allow_btn.click()
    while t.is_alive() and time.monotonic() < end + 2:
        pump(qapp, 0.02)
    # user_active reflects the real mouse and keyboard, so only its type is checked
    assert res["status"]["stop"] is False and isinstance(res["status"]["user_active"], bool)
    assert res["pointer"] == {"ok": True}
    assert res["annotate"]["ok"] and res["annotate"]["id"] >= 1
    assert res["confirm"] == {"allowed": True}

    # task flow
    a.handle_command("open the start menu")
    pump(qapp, 0.1)
    assert a.busy and fb.tasks == ["open the start menu"]
    # follow-up while busy: stops the run then starts the new one
    a.handle_command("actually open settings")
    end = time.monotonic() + 3
    while time.monotonic() < end and len(fb.tasks) < 2:
        pump(qapp, 0.02)
    assert fb.tasks[-1] == "actually open settings"
    fb.stopped.clear()
    end = time.monotonic() + 3
    while time.monotonic() < end and a.busy:
        pump(qapp, 0.02)
    pump(qapp, 0.05)
    assert not a.busy and a.pill.state() == "idle"
    # stop word with nothing running is harmless
    a.handle_command("stop")
    for w in (a.pill, a.overlay, a.confirm):
        w.close()


def test_annotations_remove_themselves(qapp):
    from PySide6.QtTest import QTest
    from claudedive.ui.overlay import Overlay

    class S:
        caption_seconds = 1.0
        annotation_seconds = 0.2
        pointer_speed = 4.0

    ov = Overlay(S())
    ov.annotate("circle", 200, 200, 80, 80)
    assert ov.annotation_count == 1
    QTest.qWait(600)
    assert ov.annotation_count == 0


def test_is_question():
    from claudedive.app import is_question
    assert is_question("I found two files. Which one should I open?")
    assert is_question("Done.\n\nDo you want the first or the second?")
    assert is_question("**Which one?**")
    assert not is_question("I opened Notepad.")
    assert not is_question("Is it open? Yes, I opened it.")
    assert not is_question("")


def test_question_waits_for_answer(qapp, tmp_path, monkeypatch):
    from claudedive import app as appmod
    from claudedive import config
    from claudedive.brain import Event

    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "load_settings", lambda: config.Settings(pointer_speed=4.0))
    a = appmod.ClaudeDiveApp(qapp)

    class FakeBrain:
        tasks: list = []
        replies = ["I found two reports. Which one should I open?", "Opened the March report."]

        def run(self, task, on_event, context=None):
            self.tasks.append(task)
            on_event(Event("start"))
            on_event(Event("done", self.replies[len(self.tasks) - 1]))

        def stop(self):
            pass

    fb = FakeBrain()
    a._brain = fb
    a.start_task("open the report")
    end = time.monotonic() + 3
    while time.monotonic() < end and not a._awaiting:
        pump(qapp, 0.02)
    assert a._awaiting                      # still waiting, not shut down
    assert a.pill.expanded
    a._maybe_collapse()
    assert a.pill.expanded                  # does not collapse while a question is open

    a.handle_command("the March one")       # the answer continues the task
    end = time.monotonic() + 3
    while time.monotonic() < end and (a.busy or len(fb.tasks) < 2):
        pump(qapp, 0.02)
    pump(qapp, 0.1)
    assert fb.tasks == ["open the report", "the March one"]
    assert not a._awaiting                  # the second reply was not a question
    a.quit()


def test_is_noise():
    from claudedive.app import is_noise
    assert is_noise("you") and is_noise("thank you") and is_noise("okay")
    assert not is_noise("stop") and not is_noise("never mind")
    assert not is_noise("use the second one instead")
