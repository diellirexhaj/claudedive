"""ClaudeDive Control: a small window to start, restart and stop the app."""

from __future__ import annotations

import sys
import threading

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (QApplication, QCheckBox, QHBoxLayout, QLabel, QPushButton,
                               QVBoxLayout, QWidget)

from . import config, launcher
from .ui import theme


class ControlWindow(QWidget):
    finished = Signal(str)

    def __init__(self):
        super().__init__()
        self.setWindowTitle(launcher.CONTROL_NAME)
        self.setWindowIcon(theme.mascot_icon())
        self.setFixedSize(380, 300)
        self.setStyleSheet(
            f"QWidget {{ background: {theme.HEX['ink']}; color: {theme.HEX['cream']}; font-size: 10.5pt; }}"
            f"QPushButton {{ background: #2E2C2A; border: 1px solid #45423E; border-radius: 9px; padding: 9px 14px; }}"
            f"QPushButton:hover {{ border-color: {theme.HEX['coral']}; }}"
            f"QPushButton:disabled {{ color: #77736D; border-color: #34322F; }}"
            f"QPushButton#primary {{ background: {theme.HEX['coral']}; color: {theme.HEX['ink']}; border: none; font-weight: 600; }}"
            f"QPushButton#primary:disabled {{ background: #2E2C2A; color: #77736D; border: 1px solid #34322F; font-weight: 400; }}"
            f"QCheckBox::indicator {{ width: 16px; height: 16px; }}")

        mascot = QLabel()
        mascot.setPixmap(theme.mascot_pixmap(56))
        title = QLabel("ClaudeDive")
        title.setStyleSheet("font-size: 17pt; font-weight: 600;")
        self.status = QLabel("")
        self.status.setStyleSheet("color: #B9B3AA;")
        head_text = QVBoxLayout()
        head_text.addWidget(title)
        head_text.addWidget(self.status)
        head = QHBoxLayout()
        head.addWidget(mascot)
        head.addSpacing(10)
        head.addLayout(head_text, 1)

        self.btn_start = QPushButton("Start")
        self.btn_start.setObjectName("primary")
        self.btn_restart = QPushButton("Restart")
        self.btn_stop = QPushButton("Stop")
        row = QHBoxLayout()
        for b in (self.btn_start, self.btn_restart, self.btn_stop):
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            row.addWidget(b)

        self.startup = QCheckBox("Start ClaudeDive when I sign in to Windows")
        self.startup.setChecked(launcher.startup_enabled())
        self.model = QLabel("")
        self.model.setStyleSheet("color: #8F8A82; font-size: 9pt;")
        self.model.setWordWrap(True)
        self.note = QLabel("")
        self.note.setStyleSheet(f"color: {theme.HEX['coral']}; font-size: 9pt;")
        self.note.setWordWrap(True)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 20, 22, 16)
        lay.setSpacing(14)
        lay.addLayout(head)
        lay.addLayout(row)
        lay.addWidget(self.startup)
        lay.addStretch(1)
        lay.addWidget(self.note)
        lay.addWidget(self.model)

        self.btn_start.clicked.connect(lambda: self._run("Starting…", launcher.start))
        self.btn_restart.clicked.connect(lambda: self._run("Restarting…", launcher.restart))
        self.btn_stop.clicked.connect(lambda: self._run("Stopping…", launcher.stop))
        self.startup.toggled.connect(self._toggle_startup)
        self.finished.connect(self._done)
        self._busy = False
        self._timer = QTimer(self, interval=1000, timeout=self.refresh)
        self._timer.start()
        self.refresh()

    def refresh(self) -> None:
        if self._busy:
            return
        pid = launcher.running_pid()
        self.status.setText(f"Running (process {pid})" if pid else "Not running")
        self.btn_start.setEnabled(not pid)
        self.btn_restart.setEnabled(bool(pid))
        self.btn_stop.setEnabled(bool(pid))
        s = config.load_settings()
        self.model.setText(f"Model: {s.model}\nSay \u201c{s.wake_word}\u201d or press {s.hotkey}")

    def _run(self, label: str, fn) -> None:
        if self._busy:
            return
        self._busy = True
        self.note.setText("")
        self.status.setText(label)
        for b in (self.btn_start, self.btn_restart, self.btn_stop):
            b.setEnabled(False)

        def work():
            try:
                ok = fn()
                self.finished.emit("" if ok else "That did not work. Try again, or run: claudedive doctor")
            except Exception as exc:  # shown to the user, never raised into Qt
                self.finished.emit(str(exc))
        threading.Thread(target=work, daemon=True).start()

    def _done(self, problem: str) -> None:
        self._busy = False
        self.note.setText(problem)
        self.refresh()

    def _toggle_startup(self, on: bool) -> None:
        try:
            launcher.set_startup(on)
            self.note.setText("")
        except OSError as exc:
            self.note.setText(str(exc))
            self.startup.blockSignals(True)
            self.startup.setChecked(launcher.startup_enabled())
            self.startup.blockSignals(False)


def main() -> int:
    if sys.platform == "win32":
        import ctypes
        try:  # own taskbar identity, so Windows shows the mascot, not Python's icon
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("ClaudeDive.Control")
        except OSError:
            pass
    app = QApplication.instance() or QApplication(sys.argv)
    win = ControlWindow()
    win.show()
    return int(app.exec())


if __name__ == "__main__":
    raise SystemExit(main())
