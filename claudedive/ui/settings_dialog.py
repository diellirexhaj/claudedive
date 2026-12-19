"""Settings dialog. Edits a copy of the Settings dataclass."""
from __future__ import annotations

import copy

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QLabel, QLineEdit,
                               QPlainTextEdit, QSlider, QHBoxLayout, QVBoxLayout, QWidget)

from . import theme

MODELS = ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5", "claude-fable-5-2"]

_CSS = """
QDialog { background: #1F1E1D; }
QLabel { color: #F5F0E8; }
QLabel#hint { color: #A8A196; }
QLineEdit, QPlainTextEdit, QComboBox {
  background: #2B2927; color: #F5F0E8; border: 1px solid #3A3734; border-radius: 8px; padding: 5px 8px;
  selection-background-color: #D97757; selection-color: #1F1E1D;
}
QLineEdit:focus, QPlainTextEdit:focus, QComboBox:focus { border: 1px solid #D97757; }
QComboBox QAbstractItemView { background: #2B2927; color: #F5F0E8; selection-background-color: #D97757; }
QCheckBox { color: #F5F0E8; spacing: 8px; }
QCheckBox::indicator { width: 16px; height: 16px; border-radius: 4px; border: 1px solid #5A554F; background: #2B2927; }
QCheckBox::indicator:checked { background: #D97757; border-color: #D97757; }
QSlider::groove:horizontal { height: 4px; background: #3A3734; border-radius: 2px; }
QSlider::sub-page:horizontal { background: #D97757; border-radius: 2px; }
QSlider::handle:horizontal { background: #F5F0E8; width: 14px; margin: -6px 0; border-radius: 7px; }
QPushButton { background: #2B2927; color: #F5F0E8; border: 1px solid #3A3734; border-radius: 14px; padding: 6px 16px; }
QPushButton:default { background: #D97757; color: #1F1E1D; border-color: #D97757; font-weight: 600; }
QPushButton:hover { border-color: #D97757; }
"""


def _speed_to_slider(v: float) -> int:
    return int(round(max(0.25, min(4.0, v)) * 100))


class SettingsDialog(QDialog):
    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.setWindowTitle("ClaudeDive settings")
        self.setWindowIcon(theme.mascot_icon())
        self.setStyleSheet(_CSS)
        self.setFont(theme.ui_font(10))
        self.setMinimumWidth(480)
        self._orig = settings

        self.model = QComboBox()
        self.model.setEditable(True)
        self.model.addItems(MODELS)
        self.model.setCurrentText(getattr(settings, "model", MODELS[0]))
        self.wake = QLineEdit(getattr(settings, "wake_word", "claude"))
        self.always = QCheckBox("Listen for the wake word all the time (processed on this computer)")
        self.always.setChecked(bool(getattr(settings, "always_listen", True)))
        self.hotkey = QLineEdit(getattr(settings, "hotkey", "ctrl+shift+space"))
        self.hotkey.setPlaceholderText("ctrl+shift+space")
        self.hotkey_err = QLabel("")
        self.hotkey_err.setObjectName("hint")
        self.hotkey.textChanged.connect(self._check_hotkey)

        self.speed = QSlider(Qt.Orientation.Horizontal)
        self.speed.setRange(25, 400)
        self.speed.setValue(_speed_to_slider(float(getattr(settings, "pointer_speed", 1.0))))
        self.speed_lbl = QLabel()
        self.speed.valueChanged.connect(self._speed_text)
        self._speed_text(self.speed.value())
        speed_row = QWidget()
        sl = QHBoxLayout(speed_row)
        sl.setContentsMargins(0, 0, 0, 0)
        sl.addWidget(self.speed, 1)
        sl.addWidget(self.speed_lbl)

        self.confirm = QCheckBox("Ask before risky steps (send, pay, delete, install…)")
        self.confirm.setChecked(bool(getattr(settings, "confirm_risky", True)))
        self.custom = QPlainTextEdit(getattr(settings, "custom_instructions", ""))
        self.custom.setPlaceholderText("Optional extra instructions for Claude, e.g. “Prefer keyboard shortcuts.”")
        self.custom.setFixedHeight(90)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(10)
        form.addRow("Model", self.model)
        form.addRow("Wake word", self.wake)
        form.addRow("", self.always)
        form.addRow("Shortcut", self.hotkey)
        form.addRow("", self.hotkey_err)
        form.addRow("Pointer speed", speed_row)
        form.addRow("", self.confirm)
        form.addRow("Instructions", self.custom)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        self.buttons = buttons

        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 20, 22, 18)
        title = QLabel("<b style='font-size:15px'>ClaudeDive</b>")
        lay.addWidget(title)
        hint = QLabel("Claude Code runs with your own sign-in. No API key is stored.")
        hint.setObjectName("hint")
        lay.addWidget(hint)
        lay.addSpacing(8)
        lay.addLayout(form)
        lay.addSpacing(6)
        lay.addWidget(buttons)
        self._check_hotkey(self.hotkey.text())

    def _speed_text(self, v: int) -> None:
        s = v / 100
        self.speed_lbl.setText("instant" if s >= 3.99 else f"{s:.2f}×")

    def _check_hotkey(self, text: str) -> None:
        from .hotkey import parse_hotkey
        ok_btn = self.buttons.button(QDialogButtonBox.StandardButton.Save) if hasattr(self, "buttons") else None
        try:
            parse_hotkey(text)
            self.hotkey_err.setText("")
            if ok_btn:
                ok_btn.setEnabled(True)
        except ValueError as e:
            self.hotkey_err.setText(str(e))
            if ok_btn:
                ok_btn.setEnabled(False)

    def result_settings(self):
        """A copy of the settings with the dialog's values."""
        s = copy.copy(self._orig)
        s.model = self.model.currentText().strip() or MODELS[0]
        s.wake_word = self.wake.text().strip().lower() or "claude"
        s.always_listen = self.always.isChecked()
        s.hotkey = self.hotkey.text().strip().lower() or "ctrl+shift+space"
        s.pointer_speed = self.speed.value() / 100
        s.confirm_risky = self.confirm.isChecked()
        s.custom_instructions = self.custom.toPlainText().strip()
        return s
