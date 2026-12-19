"""Tray icon and menu."""
from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from . import theme

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = "ClaudeDive"


def _launch_command() -> str:
    exe = Path(sys.executable)
    pyw = exe.with_name("pythonw.exe")
    if pyw.exists():
        exe = pyw
    return f'"{exe}" -m claudedive'


def startup_enabled() -> bool:
    if sys.platform != "win32":
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, RUN_VALUE)
            return True
    except OSError:
        return False


def set_startup(enabled: bool) -> bool:
    """Add/remove the HKCU Run entry. Returns the resulting state."""
    if sys.platform != "win32":
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            if enabled:
                winreg.SetValueEx(k, RUN_VALUE, 0, winreg.REG_SZ, _launch_command())
            else:
                try:
                    winreg.DeleteValue(k, RUN_VALUE)
                except FileNotFoundError:
                    pass
    except OSError:
        pass
    return startup_enabled()


class Tray(QSystemTrayIcon):
    ask_requested = Signal()
    mute_toggled = Signal(bool)
    clear_requested = Signal()
    settings_requested = Signal()
    stop_requested = Signal()
    quit_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(theme.mascot_icon(), parent)
        self.setToolTip("ClaudeDive — say “Claude” or press the shortcut")
        m = QMenu()
        self._menu = m
        self.ask_action = QAction("Ask Claude…", m, triggered=self.ask_requested.emit)
        self.stop_action = QAction("Stop", m, triggered=self.stop_requested.emit)
        self.stop_action.setEnabled(False)
        self.mute_action = QAction("Mute microphone", m, checkable=True)
        self.mute_action.toggled.connect(self.mute_toggled.emit)
        self.clear_action = QAction("Clear marks", m, triggered=self.clear_requested.emit)
        self.settings_action = QAction("Settings…", m, triggered=self.settings_requested.emit)
        self.startup_action = QAction("Start with Windows", m, checkable=True)
        self.startup_action.setChecked(startup_enabled())
        self.startup_action.toggled.connect(self._on_startup)
        self.quit_action = QAction("Quit", m, triggered=self.quit_requested.emit)
        for a in (self.ask_action, self.stop_action, None, self.mute_action, self.clear_action,
                  None, self.settings_action, self.startup_action, None, self.quit_action):
            m.addSeparator() if a is None else m.addAction(a)
        self.setContextMenu(m)
        self.activated.connect(self._on_activated)

    def _on_activated(self, reason) -> None:
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self.ask_requested.emit()

    def _on_startup(self, on: bool) -> None:
        state = set_startup(on)
        if state != on:
            self.startup_action.blockSignals(True)
            self.startup_action.setChecked(state)
            self.startup_action.blockSignals(False)

    def set_muted(self, muted: bool) -> None:
        self.mute_action.blockSignals(True)
        self.mute_action.setChecked(muted)
        self.mute_action.blockSignals(False)

    def set_busy(self, busy: bool) -> None:
        self.stop_action.setEnabled(busy)
