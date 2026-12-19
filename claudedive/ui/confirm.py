"""Allow / Deny card for risky steps, and the one-time welcome card."""
from __future__ import annotations

import time
from typing import Callable

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QFont, QGuiApplication, QKeyEvent, QPainter, QPen
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from . import theme, winutil

TIMEOUT_S = 60

_BTN_CSS = """
QPushButton {{
  background: {bg}; color: {fg}; border: 1px solid {border};
  border-radius: 15px; padding: 6px 18px; font-weight: 600;
}}
QPushButton:hover {{ background: {hover}; }}
QPushButton:focus {{ outline: none; border: 1px solid #F5F0E8; }}
"""


def _button(text: str, primary: bool) -> QPushButton:
    b = QPushButton(text)
    b.setFont(theme.ui_font(10, QFont.Weight.DemiBold))
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    b.setMinimumHeight(32)
    if primary:
        b.setStyleSheet(_BTN_CSS.format(bg="#D97757", fg="#1F1E1D", border="#D97757", hover="#E89A7E"))
    else:
        b.setStyleSheet(_BTN_CSS.format(bg="#2B2927", fg="#F5F0E8", border="#3A3734", hover="#3A3734"))
    return b


class _Card(QWidget):
    """Frameless rounded ink card with a soft shadow."""

    MARGIN = 14
    RADIUS = 18

    def __init__(self):
        super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool
                         | Qt.WindowType.WindowStaysOnTopHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

    def showEvent(self, e):
        super().showEvent(e)
        winutil.prepare(self)

    def card_rect(self) -> QRectF:
        m = self.MARGIN
        return QRectF(m, m, self.width() - 2 * m, self.height() - 2 * m)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = self.card_rect()
        theme.rounded_shadow(p, r, self.RADIUS, spread=self.MARGIN - 2, strength=0.6)
        p.setPen(QPen(theme.with_alpha(theme.CORAL, 0.45), 1))
        p.setBrush(theme.INK)
        p.drawRoundedRect(r, self.RADIUS, self.RADIUS)
        self.paint_extra(p, r)

    def paint_extra(self, p: QPainter, r: QRectF) -> None:
        pass

    def place_near(self, x: int | None, y: int | None) -> None:
        """Place next to real-pixel (x, y) if given, else centre of the primary screen."""
        scr = QGuiApplication.primaryScreen()
        g = scr.availableGeometry() if scr else None
        lay = self.layout()
        if lay is not None and lay.hasHeightForWidth():
            self.setFixedHeight(lay.totalHeightForWidth(self.width()))
        else:
            self.adjustSize()
        w, h = self.width(), self.height()
        if g is None:
            return
        if x is None or y is None:
            self.move(g.x() + (g.width() - w) // 2, g.y() + int(g.height() * 0.38) - h // 2)
            return
        lx, ly = winutil.real_to_logical(x, y, scr)
        nx, ny = lx + 40, ly - h / 2
        if nx + w > g.right():
            nx = lx - 40 - w
        nx = max(g.x() + 8, min(nx, g.right() - w - 8))
        ny = max(g.y() + 8, min(ny, g.bottom() - h - 8))
        self.move(int(nx), int(ny))


class ConfirmCard(_Card):
    answered = Signal(bool)

    def __init__(self, overlay=None):
        super().__init__()
        self._overlay = overlay
        self._cb: Callable[[bool], None] | None = None
        self._deadline = 0.0
        self.setFixedWidth(430 + 2 * self.MARGIN)

        self.title = QLabel("Claude wants to do something important")
        self.title.setFont(theme.ui_font(10.5, QFont.Weight.DemiBold))
        self.title.setStyleSheet("color:#E89A7E; background:transparent;")
        self.summary = QLabel("")
        self.summary.setWordWrap(True)
        self.summary.setFont(theme.ui_font(11.5))
        self.summary.setStyleSheet("color:#F5F0E8; background:transparent;")
        self.summary.setTextFormat(Qt.TextFormat.PlainText)
        self.countdown = QLabel("")
        self.countdown.setFont(theme.ui_font(9))
        self.countdown.setStyleSheet("color:#A8A196; background:transparent;")
        self.deny_btn = _button("Deny", False)
        self.allow_btn = _button("Allow", True)
        self.deny_btn.clicked.connect(lambda: self._answer(False))
        self.allow_btn.clicked.connect(lambda: self._answer(True))

        lay = QVBoxLayout(self)
        m = self.MARGIN
        lay.setContentsMargins(m + 64, m + 18, m + 20, m + 16)
        lay.setSpacing(8)
        lay.addWidget(self.title)
        lay.addWidget(self.summary)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(self.countdown)
        row.addStretch(1)
        row.addWidget(self.deny_btn)
        row.addWidget(self.allow_btn)
        lay.addSpacing(6)
        lay.addLayout(row)

        self._tick = QTimer(self, interval=250, timeout=self._update_countdown)

    # contract: ask(summary, x, y, cb)
    def ask(self, summary: str, x: int | None, y: int | None, cb: Callable[[bool], None]) -> None:
        if self._cb is not None:      # a previous question is still open: deny it
            self._answer(False)
        self._cb = cb
        self.summary.setText(summary.strip() or "Continue with the next step?")
        self._deadline = time.monotonic() + TIMEOUT_S
        self._update_countdown()
        self.place_near(x, y)
        if self._overlay is not None:
            self._overlay.show_ring(x, y)
        self.show()
        self.raise_()
        self.activateWindow()
        winutil.force_foreground(winutil.hwnd_of(self))
        self.allow_btn.setFocus()
        self._tick.start()

    @property
    def pending(self) -> bool:
        return self._cb is not None

    def cancel(self) -> None:
        """Deny any open question (used by Stop)."""
        if self._cb is not None:
            self._answer(False)

    def _update_countdown(self) -> None:
        left = max(0, int(round(self._deadline - time.monotonic())))
        self.countdown.setText(f"Enter allows · Esc denies · {left}s")
        self.update()
        if left <= 0 and self._cb is not None:
            self._answer(False)

    def _answer(self, allowed: bool) -> None:
        cb, self._cb = self._cb, None
        self._tick.stop()
        if self._overlay is not None:
            self._overlay.hide_ring()
        self.hide()
        if cb is not None:
            try:
                cb(bool(allowed))
            except Exception:
                pass
        self.answered.emit(bool(allowed))

    def keyPressEvent(self, e: QKeyEvent):
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._answer(True)
        elif e.key() == Qt.Key.Key_Escape:
            self._answer(False)
        else:
            super().keyPressEvent(e)

    def paint_extra(self, p: QPainter, r: QRectF) -> None:
        # mascot badge on the left
        badge = QRectF(r.x() + 16, r.y() + 18, 40, 40)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(theme.INK_SOFT)
        p.drawRoundedRect(badge, 12, 12)
        theme.paint_mascot(p, badge.adjusted(6, 5, -6, -5), "idle")
        # countdown bar along the bottom edge
        left = max(0.0, self._deadline - time.monotonic()) / TIMEOUT_S if self._cb else 0
        if left > 0:
            bar = QRectF(r.x() + 18, r.bottom() - 5, (r.width() - 36) * left, 2.5)
            p.setBrush(theme.with_alpha(theme.CORAL, 0.8))
            p.drawRoundedRect(bar, 1.2, 1.2)

    def closeEvent(self, e):
        self.cancel()
        super().closeEvent(e)


class WelcomeCard(_Card):
    """Shown once on first run."""

    closed = Signal()

    TEXT = (
        "<b style='color:#F5F0E8;font-size:15px'>Hi, I'm ClaudeDive.</b><br><br>"
        "Say <b style='color:#E89A7E'>“Claude, …”</b> or press the shortcut "
        "(<b>{hotkey}</b>) and Claude Code will look at your screen and click, type "
        "or point things out while you watch. It moves its own coral pointer; "
        "moving your mouse or typing pauses it.<br><br>"
        "• The microphone is processed <b>on this computer</b> only; audio is never "
        "saved or sent.<br>"
        "• Screenshots of your screen are sent to <b>Claude Code / Anthropic</b> "
        "while a task runs, and never saved.<br>"
        "• Risky steps (send, pay, delete, install…) ask you first.<br>"
        "• To stop at any time press <b style='color:#E89A7E'>Esc twice</b>, click "
        "Stop, or say “Claude, stop”."
    )

    def __init__(self, hotkey: str = "Ctrl+Shift+Space"):
        super().__init__()
        self.setFixedWidth(440 + 2 * self.MARGIN)
        body = QLabel(self.TEXT.format(hotkey=hotkey.title()))
        body.setWordWrap(True)
        body.setTextFormat(Qt.TextFormat.RichText)
        body.setFont(theme.ui_font(10.5))
        body.setStyleSheet("color:#D9D2C5; background:transparent;")
        ok = _button("Got it", True)
        ok.clicked.connect(self.close)
        lay = QVBoxLayout(self)
        m = self.MARGIN
        lay.setContentsMargins(m + 84, m + 22, m + 24, m + 18)
        lay.addWidget(body)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(ok)
        lay.addSpacing(8)
        lay.addLayout(row)
        self.ok_btn = ok

    def present(self) -> None:
        self.place_near(None, None)
        self.show()
        self.raise_()
        self.activateWindow()
        self.ok_btn.setFocus()

    def paint_extra(self, p: QPainter, r: QRectF) -> None:
        badge = QRectF(r.x() + 20, r.y() + 22, 56, 56)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(theme.INK_SOFT)
        p.drawRoundedRect(badge, 14, 14)
        theme.paint_mascot(p, badge.adjusted(8, 6, -8, -6), "wave")

    def keyPressEvent(self, e: QKeyEvent):
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Escape):
            self.close()
        else:
            super().keyPressEvent(e)

    def closeEvent(self, e):
        super().closeEvent(e)
        self.closed.emit()
