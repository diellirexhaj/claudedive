"""ClaudeDive desktop app: wires the UI, voice, brain and IPC server together.

Threads:
  * Qt GUI thread: every widget call happens here.
  * ControlServer thread(s): IPC handlers marshal onto the GUI thread with
    `_Bridge.call()` and, for /pointer and /confirm, block until the animation
    arrives / the user answers.
  * Brain worker thread: runs `Brain.run()`; its events are marshalled back.
  * Listener thread (voice) and the input-hook thread: callbacks marshalled.
"""
from __future__ import annotations

import logging
import sys
import os
import threading
import time
from typing import Any, Callable

from PySide6.QtCore import QObject, Qt, QTimer, Signal, Slot

log = logging.getLogger("claudedive.app")

STOP_WORDS = {"stop", "cancel", "stop it", "halt", "never mind", "nevermind", "abort", "quit"}
TOOL_LABELS = {
    "screenshot": "Looking at the screen",
    "click": "Clicking",
    "drag": "Dragging",
    "type_text": "Typing",
    "press_keys": "Pressing keys",
    "scroll": "Scrolling",
    "open_app": "Opening",
    "wait": "Waiting for the screen",
    "point_at": "Pointing",
    "annotate": "Marking the screen",
    "run_command": "Running a command",
    "list_windows": "Checking open windows",
    "focus_window": "Switching window",
    "read_window": "Reading the window",
    "clear_annotations": "Clearing marks",
    "say": "",
}
POINTER_TIMEOUT = 12.0
ANSWER_WAIT_S = 60.0     # how long a question from Claude waits for the answer


# Things a speech model writes for a cough, a click or silence.
_NOISE = {"you", "thank you", "thanks", "thanks for watching", "bye", "okay", "ok", "yeah", "yes",
          "no", "hmm", "uh", "um", "oh", "so", "the", "i", "and", "right", "all right"}


def is_noise(text: str) -> bool:
    """True for a stray sound picked up while the microphone was open without
    the wake word. Stop words always count as real."""
    t = " ".join((text or "").lower().replace(".", " ").replace(",", " ").split())
    if t in STOP_WORDS:
        return False
    return t in _NOISE or len(t.split()) < 2


def is_question(text: str) -> bool:
    """True when Claude's final message ends by asking the user something."""
    lines = [ln.strip() for ln in (text or "").strip().splitlines() if ln.strip()]
    if not lines:
        return False
    return lines[-1].rstrip("*_ )\"'").endswith("?")

CONFIRM_TIMEOUT = 62.0


def tool_label(name: str, inp: dict) -> str:
    """Short human line for the pill while a tool runs."""
    base = TOOL_LABELS.get(name, name.replace("_", " ").capitalize())
    why = str(inp.get("why") or inp.get("label") or "").strip()
    if name == "open_app" and inp.get("target"):
        return f"Opening {inp['target']}"
    if why:
        return why[:1].upper() + why[1:]
    return base


class _Bridge(QObject):
    """Run callables on the GUI thread from any thread."""

    _invoke = Signal(object)

    def __init__(self):
        super().__init__()
        self._invoke.connect(self._run, Qt.ConnectionType.QueuedConnection)

    @Slot(object)
    def _run(self, fn):
        try:
            fn()
        except Exception:
            log.exception("UI call failed")

    def post(self, fn: Callable[[], Any]) -> None:
        self._invoke.emit(fn)

    def call(self, fn: Callable[[], Any], timeout: float = 5.0) -> Any:
        """Run fn on the GUI thread and wait for its return value."""
        if threading.current_thread() is threading.main_thread():
            return fn()
        box: dict[str, Any] = {}
        done = threading.Event()

        def wrapper():
            try:
                box["v"] = fn()
            except Exception as e:  # pragma: no cover
                box["e"] = e
            finally:
                done.set()

        self._invoke.emit(wrapper)
        if not done.wait(timeout):
            raise TimeoutError("UI did not answer in time")
        if "e" in box:
            raise box["e"]
        return box.get("v")


class ClaudeDiveApp(QObject):
    def __init__(self, qapp):
        super().__init__()
        from .config import DATA_DIR, load_settings
        from .ui import theme
        from .ui.confirm import ConfirmCard
        from .ui.hotkey import GlobalHotkey, InputWatcher, set_watcher
        from .ui.overlay import Overlay
        from .ui.pill import Pill
        from .ui.tray import Tray

        self.qapp = qapp
        self.data_dir = DATA_DIR
        self.settings = load_settings()
        self.bridge = _Bridge()
        qapp.setWindowIcon(theme.mascot_icon())

        self.pill = Pill()
        self.overlay = Overlay(self.settings)
        self.confirm = ConfirmCard(self.overlay)
        self.tray = Tray()
        self.hotkey = GlobalHotkey(self)
        self.watcher = InputWatcher(self)
        set_watcher(self.watcher)

        self._state = "idle"
        self._awaiting = False
        self._question = ""
        self._await_gen = 0
        self._stop_flag = False
        self._worker: threading.Thread | None = None
        self._pending: str | None = None
        self._brain = None
        self._listener = None
        self._muted = False
        self._last_tool_text = ""
        self._welcome = None
        self._settings_dlg = None

        # ---- signals
        self.pill.submitted.connect(self.handle_command)
        self.pill.stop_clicked.connect(self.stop)
        self.pill.mic_toggled.connect(lambda on: self.set_muted(not on))
        self.pill.clear_requested.connect(self.overlay.clear)
        self.pill.settings_requested.connect(self.open_settings)
        self.tray.ask_requested.connect(self.ask)
        self.tray.stop_requested.connect(self.stop)
        self.tray.mute_toggled.connect(self.set_muted)
        self.tray.clear_requested.connect(self.overlay.clear)
        self.tray.settings_requested.connect(self.open_settings)
        self.tray.quit_requested.connect(self.quit)
        self.hotkey.activated.connect(self.on_hotkey)
        self.watcher.double_esc.connect(self.on_double_esc)

    # ================================================================ lifecycle
    def start(self) -> None:
        self.pill.show()
        self.overlay.show()
        self.tray.show()
        self.watcher.start()
        if not self.hotkey.register(self.settings.hotkey):
            log.warning("could not register hotkey %s", self.settings.hotkey)
        self._start_server()
        self._start_brain()
        self._start_listener()
        self.set_muted(not self.settings.always_listen)
        self._maybe_welcome()

    def _start_server(self) -> None:
        self.server = None
        try:
            from .ipc import ControlServer
        except Exception:
            log.exception("ipc unavailable")
            return
        handlers = {
            "pointer": self._h_pointer,
            "caption": self._h_caption,
            "annotate": self._h_annotate,
            "clear": self._h_clear,
            "confirm": self._h_confirm,
            "status": self._h_status,
            "state": self._h_state,
        }
        self.server = ControlServer(handlers)
        self.server.start()

    def _start_brain(self) -> None:
        try:
            from .brain import Brain, find_claude
            self._brain = Brain(self.settings)
            if not find_claude(self.settings):
                self.overlay.caption("Claude Code (the `claude` command) was not found. Install it and sign in, "
                                     "then run `claudedive doctor`.")
        except Exception:
            log.exception("brain unavailable")
            self._brain = None

    def _start_listener(self) -> None:
        try:
            from .voice import Listener
        except Exception:
            log.exception("voice unavailable")
            self.pill.set_mic_available(False)
            return
        b = self.bridge
        self._listener = Listener(
            self.settings,
            on_wake=lambda: b.post(self.on_wake),
            on_partial=lambda t: b.post(lambda: self.on_partial(t)),
            on_command=lambda t: b.post(lambda: self.on_voice_command(t)),
            on_level=lambda lv: b.post(lambda: self.pill.set_level(lv)),
        )
        try:
            self._listener.start()
        except Exception:
            log.exception("listener failed to start")
        # the speech model may still be downloading: keep checking
        self._mic_timer = QTimer(self, interval=3000, timeout=self._check_mic)
        self._mic_timer.start()
        self._warm_timer = QTimer(self, interval=60000, timeout=self._warm_brain)
        self._warm_timer.start()
        self._warm_brain()

    def _check_mic(self) -> None:
        ok = bool(self._listener and self._listener.available)
        self.pill.set_mic_available(ok or self._muted)
        if ok:
            self._mic_timer.setInterval(15000)

    def _maybe_welcome(self) -> None:
        marker = self.data_dir / "welcomed"
        if marker.exists():
            return
        from .ui.confirm import WelcomeCard
        self._welcome = WelcomeCard(self.settings.hotkey)
        self._welcome.closed.connect(lambda: self._mark_welcomed(marker))
        self._welcome.present()

    @staticmethod
    def _mark_welcomed(marker) -> None:
        try:
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text("1", encoding="utf-8")
        except OSError:
            pass

    def _warm_brain(self) -> None:
        """Keep the Claude session open and ready (cheap when it already is)."""
        warm = getattr(self._brain, "warm", None)
        if "PYTEST_CURRENT_TEST" in os.environ:
            return
        if warm is not None and not self.busy:
            threading.Thread(target=warm, name="claudedive-warm", daemon=True).start()

    def quit(self) -> None:
        self.stop()
        try:
            close = getattr(self._brain, "close", None)
            if close is not None:
                close()
        except Exception:
            pass
        try:
            if self.server:
                self.server.stop()
        except Exception:
            pass
        try:
            if self._listener:
                self._listener.stop()
        except Exception:
            pass
        self.hotkey.close()
        self.watcher.stop()
        self.tray.hide()
        self.confirm.cancel()
        self.overlay.clear()
        for w in (self.pill, self.overlay, self.confirm):
            w.close()
        self.qapp.quit()

    # ================================================================ state
    @property
    def busy(self) -> bool:
        return self._worker is not None and self._worker.is_alive()

    def set_state(self, state: str) -> None:
        self._state = state
        self.pill.set_state(state)
        self.tray.set_busy(state in ("thinking", "acting", "paused", "waiting") or self.busy)

    def set_muted(self, muted: bool) -> None:
        self._muted = bool(muted)
        self.pill.set_muted(self._muted)
        self.tray.set_muted(self._muted)
        if self._listener:
            try:
                self._listener.set_muted(self._muted)
            except Exception:
                pass

    # ================================================================ user triggers
    def ask(self) -> None:
        """Tray 'Ask Claude…': open the pill for typing (and listening)."""
        self.pill.expand(focus=True)
        self._listen_now()

    def on_hotkey(self) -> None:
        if self.busy:
            self.stop()
            return
        self.pill.expand(focus=True)
        self._listen_now()

    def _listen_now(self, timeout: float | None = None) -> None:
        if self._listener and not self._muted and self._listener.available:
            try:
                if timeout:
                    self._listener.listen_now(timeout)
                else:
                    self._listener.listen_now()
                self.set_state("listening")
            except Exception:
                pass

    def on_voice_command(self, text: str) -> None:
        """A spoken command. While the microphone is open without the wake word
        (during a task, or just after one) stray sounds are ignored."""
        if (self.busy or self._awaiting) and is_noise(text):
            if self.busy:
                self._listen_during_task()
            return
        self.handle_command(text)

    def _listen_during_task(self) -> None:
        """Keep the microphone open while Claude works, so the user can say a
        change or 'stop' at any time without the wake word."""
        if not getattr(self.settings, "listen_during_tasks", True):
            return
        if self._listener and not self._muted and self._listener.available:
            try:
                self._listener.listen_now(900.0)
            except Exception:
                pass

    def _await_followup(self) -> None:
        """After a task, keep listening for a moment for the next thing."""
        secs = float(getattr(self.settings, "conversation_seconds", 20.0) or 0.0)
        if secs <= 0 or not (self._listener and not self._muted and self._listener.available):
            QTimer.singleShot(4000, self._maybe_collapse)
            return
        self._awaiting = True
        self._await_gen += 1
        gen = self._await_gen
        self._listen_now(secs)
        QTimer.singleShot(int(secs * 1000), lambda: self._answer_timed_out(gen))

    def _await_answer(self, question: str) -> None:
        """Claude asked something: keep the question up and wait for the answer
        (spoken without the wake word, or typed). The answer continues the same
        Claude session, so Claude knows what it asked."""
        self._awaiting = True
        self._await_gen += 1
        gen = self._await_gen
        self.overlay.caption(question, seconds=ANSWER_WAIT_S)
        self.pill.expand(focus=True)
        self.pill.set_text(question.strip().splitlines()[-1])
        self._listen_now(ANSWER_WAIT_S)
        QTimer.singleShot(int(ANSWER_WAIT_S * 1000), lambda: self._answer_timed_out(gen))

    def _answer_timed_out(self, gen: int) -> None:
        if self._awaiting and gen == self._await_gen and not self.busy:
            self._awaiting = False
            if self._state == "listening":
                self.set_state("idle")
            self._maybe_collapse()

    def on_double_esc(self) -> None:
        if self.busy or self.confirm.pending:
            self.stop()
        elif self._state == "listening":
            self._awaiting = False
            self.overlay.caption("")
            self.set_state("idle")
            self.pill.set_text("")

    def on_wake(self) -> None:
        if not self.busy:
            self.set_state("listening")
        self.pill.set_text("", transcript=True)
        self.pill.expand(focus=False)

    def on_partial(self, text: str) -> None:
        self.pill.set_text(text, transcript=True)
        if not self.pill.expanded:
            self.pill.expand(focus=False)

    def handle_command(self, text: str) -> None:
        t = (text or "").strip()
        low = t.lower().strip(" .!?,")
        if not t:
            if not self.busy:
                self.set_state("idle")
                self.pill.set_text("")
            return
        if self.busy:
            if low in STOP_WORDS:
                self.stop()
                return
            # a change of plan: hand it to the running task if possible
            inject = getattr(self._brain, "inject", None)
            if inject is not None and inject(t):
                self.overlay.caption("Got it: " + t)
                self.pill.set_text(t)
                self._listen_during_task()
                return
            # otherwise stop the current run, then start this one
            self._pending = t
            self.stop(keep_pending=True)
            return
        if low in STOP_WORDS:
            self.set_state("idle")
            self.pill.set_text("")
            return
        self.start_task(t)

    # ================================================================ tasks
    def start_task(self, task: str) -> None:
        if self._brain is None:
            self.overlay.caption("Claude Code is not available. Run `claudedive doctor` for help.")
            self.set_state("idle")
            return
        self._stop_flag = False
        self._awaiting = False
        self._question = ""
        self._last_tool_text = ""
        self.overlay.clear()
        self.pill.set_text(task)
        self.set_state("thinking")
        ctx = {}
        try:
            from .desktop.windows import active_window
            ctx["active_window"] = active_window()
        except Exception:
            pass
        b = self.bridge
        brain = self._brain

        def on_event(ev):
            b.post(lambda: self._on_event(ev))

        def work():
            try:
                brain.run(task, on_event, context=ctx)
            except Exception as e:
                log.exception("brain.run failed")
                b.post(lambda: self.overlay.caption(f"Something went wrong: {e}"))
            finally:
                b.post(self._on_worker_done)

        self._worker = threading.Thread(target=work, name="claudedive-brain", daemon=True)
        self._worker.start()
        self.tray.set_busy(True)
        self._listen_during_task()

    def _on_event(self, ev) -> None:
        kind = getattr(ev, "kind", "")
        text = getattr(ev, "text", "") or ""
        if kind == "start":
            self.set_state("thinking")
        elif kind == "text":
            if text.strip():
                self.pill.set_text(text.strip().splitlines()[-1])
                self.overlay.caption(text)
        elif kind == "tool":
            if self._state in ("thinking", "idle"):
                self.set_state("acting")
            data = getattr(ev, "data", None) or {}
            label = tool_label(text or str(data.get("name", "") or ""), data.get("input") or {})
            if label:
                self.pill.set_text(label)
        elif kind == "done":
            if text.strip():
                self.overlay.caption(text)
                self.pill.set_text(text.strip().splitlines()[-1])
                if is_question(text):
                    self._question = text.strip()
        elif kind == "error":
            self.overlay.caption(text or "Claude Code reported an error.")
        elif kind == "stopped":
            self.pill.set_text("Stopped")

    def _on_worker_done(self) -> None:
        self._worker = None
        self.overlay.hide_pointer()
        self.confirm.cancel()
        self.set_state("idle")
        self.tray.set_busy(False)
        pending, self._pending = self._pending, None
        question, self._question = getattr(self, "_question", ""), ""
        if pending:
            self.start_task(pending)
        elif question and not self._stop_flag:
            self._await_answer(question)
        elif not self._stop_flag:
            self._await_followup()
        else:
            QTimer.singleShot(4000, self._maybe_collapse)

    def _maybe_collapse(self) -> None:
        if getattr(self, "_awaiting", False):
            return
        if not self.busy and self._state == "idle" and not self.pill.input.text():
            self.pill.collapse()
            self.pill.set_text("")

    def stop(self, keep_pending: bool = False) -> None:
        if not keep_pending:
            self._pending = None
        self._awaiting = False
        self._stop_flag = True
        if self._brain is not None:
            try:
                self._brain.stop()
            except Exception:
                log.exception("brain.stop failed")
        self.confirm.cancel()
        self.overlay.hide_pointer()
        if not keep_pending:
            self.pill.set_text("Stopped")
        self.set_state("idle")

    # ================================================================ settings
    def open_settings(self) -> None:
        from .ui.settings_dialog import SettingsDialog
        if self._settings_dlg is not None:
            self._settings_dlg.raise_()
            self._settings_dlg.activateWindow()
            return
        dlg = SettingsDialog(self.settings)
        self._settings_dlg = dlg
        try:
            if dlg.exec():
                new = dlg.result_settings()
                old_hotkey = self.settings.hotkey
                for k, v in vars(new).items():
                    setattr(self.settings, k, v)   # in place: Brain/Listener share it
                try:
                    from .config import save_settings
                    save_settings(self.settings)
                except Exception:
                    log.exception("save_settings failed")
                self.overlay.apply_settings(self.settings)
                if self.settings.hotkey != old_hotkey:
                    self.hotkey.register(self.settings.hotkey)
                self.set_muted(not self.settings.always_listen)
        finally:
            self._settings_dlg = None

    # ================================================================ IPC handlers (server thread)
    def _h_pointer(self, req: dict) -> dict:
        x, y = int(req.get("x", 0)), int(req.get("y", 0))
        action = str(req.get("action", "move"))
        arrived = threading.Event()
        self.bridge.post(lambda: self.overlay.move_pointer(x, y, action, arrived.set))
        arrived.wait(POINTER_TIMEOUT)
        return {"ok": True}

    def _h_caption(self, req: dict) -> dict:
        text = str(req.get("text", ""))

        def show():
            self.overlay.caption(text)
            if text.strip():
                self.pill.set_text(text.strip().splitlines()[-1])
        self.bridge.post(show)
        return {"ok": True}

    def _h_annotate(self, req: dict) -> dict:
        def add():
            return self.overlay.annotate(
                str(req.get("shape", "circle")), int(req.get("x", 0) or 0), int(req.get("y", 0) or 0),
                int(req.get("w", 0) or 0), int(req.get("h", 0) or 0),
                int(req.get("x2", 0) or 0), int(req.get("y2", 0) or 0), str(req.get("text", "") or ""))
        try:
            ann_id = self.bridge.call(add)
        except Exception:
            return {"ok": False, "id": 0}
        return {"ok": True, "id": int(ann_id)}

    def _h_clear(self, req: dict) -> dict:
        self.bridge.post(self.overlay.clear)
        return {"ok": True}

    def _h_confirm(self, req: dict) -> dict:
        if self._stop_flag:
            return {"allowed": False}
        summary = str(req.get("summary", ""))
        x, y = req.get("x"), req.get("y")
        x = int(x) if x is not None else None
        y = int(y) if y is not None else None
        answer: dict[str, bool] = {}
        done = threading.Event()
        prev_state = {"s": self._state}

        def cb(allowed: bool):
            answer["allowed"] = bool(allowed)
            done.set()
            if not self._stop_flag and self.busy:
                self.set_state(prev_state["s"] if prev_state["s"] != "waiting" else "acting")

        def ask():
            prev_state["s"] = self._state
            self.set_state("waiting")
            self.confirm.ask(summary, x, y, cb)

        self.bridge.post(ask)
        if not done.wait(CONFIRM_TIMEOUT):
            self.bridge.post(self.confirm.cancel)
            return {"allowed": False}
        return {"allowed": bool(answer.get("allowed", False)) and not self._stop_flag}

    def _h_status(self, req: dict) -> dict:
        return {"stop": bool(self._stop_flag), "user_active": bool(self.watcher.user_active())}

    def _h_state(self, req: dict) -> dict:
        state = str(req.get("state", "idle"))

        def apply():
            if state == "idle" and self.busy:
                return  # the run is still going; the worker sets idle when it ends
            if self._stop_flag and state != "idle":
                return
            self.set_state(state)
        self.bridge.post(apply)
        return {"ok": True}


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    from .ui import winutil
    if not winutil.single_instance():
        print("ClaudeDive is already running (look for the mascot in the tray).")
        return 0
    from PySide6.QtWidgets import QApplication
    QApplication.setApplicationName("ClaudeDive")
    QApplication.setOrganizationName("ClaudeDive")
    qapp = QApplication.instance() or QApplication(sys.argv)
    qapp.setQuitOnLastWindowClosed(False)
    try:
        app = ClaudeDiveApp(qapp)
    except Exception:
        log.exception("ClaudeDive failed to start")
        return 1
    app.start()
    import signal
    signal.signal(signal.SIGINT, lambda *a: app.quit())
    # let Python see Ctrl+C while Qt's loop runs
    tick = QTimer()
    tick.start(250)
    tick.timeout.connect(lambda: None)
    return int(qapp.exec())


if __name__ == "__main__":
    raise SystemExit(main())
