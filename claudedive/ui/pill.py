"""The pill: ClaudeDive's small panel at the top centre of the screen.

Collapsed it is a capsule with the mascot (where the product logo sits) and a
status dot / waveform. Expanded (click, hotkey or wake word) it shows a
"Talk or type" field, a microphone toggle and, while a task runs, a Stop
button, plus a second line with the live transcript or the agent's latest
caption.

States (contract): idle, listening, thinking, acting, paused, waiting.
"""
from __future__ import annotations

import math
import random
import time
from collections import deque

from PySide6.QtCore import QEasingCurve, QPointF, QRect, QRectF, QSize, Qt, QTimer, QVariantAnimation, Signal
from PySide6.QtGui import (QAction, QColor, QFont, QFontMetricsF, QGuiApplication, QLinearGradient, QPainter,
                           QPainterPath, QPen)
from PySide6.QtWidgets import QAbstractButton, QLineEdit, QMenu, QWidget

from . import theme, winutil

STATES = ("idle", "listening", "thinking", "acting", "paused", "waiting")
BUSY_STATES = {"thinking", "acting", "paused", "waiting"}
STATE_LABELS = {
    "idle": "Claude",
    "listening": "Listening…",
    "thinking": "Thinking…",
    "acting": "Working…",
    "paused": "You have the controls",
    "waiting": "Waiting for you",
}

MARGIN = 12          # transparent margin for the shadow
H_COLLAPSED = 44
H_ROW = 54
H_TEXT = 26
W_EXPANDED = 560


def _pen(color, width=1.0, cap=Qt.PenCapStyle.RoundCap):
    pn = QPen(color, width)
    pn.setCapStyle(cap)
    pn.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    return pn


class _PillButton(QAbstractButton):
    """Small custom-painted buttons: 'mic', 'stop' (labelled) and 'ministop'."""

    def __init__(self, kind: str, parent=None):
        super().__init__(parent)
        self.kind = kind
        self._hover = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        if kind == "mic":
            self.setCheckable(True)
            self.setChecked(True)
            self.setFixedSize(34, 34)
            self.setToolTip("Microphone on / off (processed on this computer)")
        elif kind == "stop":
            self.setFixedSize(78, 34)
            self.setToolTip("Stop (or press Esc twice)")
        else:
            self.setFixedSize(26, 26)
            self.setToolTip("Stop (or press Esc twice)")

    def enterEvent(self, e):
        self._hover = True
        self.update()

    def leaveEvent(self, e):
        self._hover = False
        self.update()

    def sizeHint(self):
        return self.size()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        if self.kind == "mic":
            on = self.isChecked()
            bg = theme.with_alpha(theme.CREAM, 0.16 if self._hover else 0.08)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(bg)
            p.drawEllipse(r)
            col = theme.CREAM if on else theme.MUTED
            c = r.center()
            p.setPen(_pen(col, 1.7))
            p.setBrush(Qt.BrushStyle.NoBrush)
            body = QRectF(c.x() - 3.6, c.y() - 8.5, 7.2, 11.5)
            p.drawRoundedRect(body, 3.6, 3.6)
            arc = QRectF(c.x() - 6.5, c.y() - 5.0, 13, 11.5)
            p.drawArc(arc, 200 * 16, 140 * 16)
            p.drawLine(QPointF(c.x(), c.y() + 6.6), QPointF(c.x(), c.y() + 9.2))
            if not on:
                p.setPen(_pen(theme.CORAL, 2.0))
                p.drawLine(QPointF(c.x() - 8, c.y() - 8), QPointF(c.x() + 8, c.y() + 8))
        elif self.kind == "stop":
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(theme.CORAL_LIGHT if self._hover else theme.CORAL)
            p.drawRoundedRect(r, r.height() / 2, r.height() / 2)
            p.setBrush(theme.INK)
            sq = QRectF(r.x() + 14, r.center().y() - 4.5, 9, 9)
            p.drawRoundedRect(sq, 2, 2)
            p.setPen(theme.INK)
            p.setFont(theme.ui_font(10, QFont.Weight.DemiBold))
            p.drawText(QRectF(sq.right() + 7, r.y(), r.width(), r.height()),
                       int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), "Stop")
        else:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(theme.CORAL_LIGHT if self._hover else theme.CORAL)
            p.drawEllipse(r)
            p.setBrush(theme.INK)
            c = r.center()
            p.drawRoundedRect(QRectF(c.x() - 4, c.y() - 4, 8, 8), 1.5, 1.5)


class _Input(QLineEdit):
    escape = Signal()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            self.escape.emit()
            return
        super().keyPressEvent(e)


class Pill(QWidget):
    submitted = Signal(str)
    stop_clicked = Signal()
    mic_toggled = Signal(bool)
    clear_requested = Signal()
    settings_requested = Signal()
    expanded_changed = Signal(bool)

    def __init__(self, parent=None):
        super().__init__(parent, Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool
                         | Qt.WindowType.WindowStaysOnTopHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setWindowTitle("ClaudeDive")
        self._state = "idle"
        self._text = ""
        self._text_is_transcript = False
        self._level = 0.0
        self._levels: deque[float] = deque([0.0] * 24, maxlen=24)
        self._expanded = False
        self._exp = 0.0                    # 0 collapsed .. 1 expanded (animated)
        self._frame = "idle"
        self._t0 = time.monotonic()
        self._mic_available = True

        self.input = _Input(self)
        self.input.setPlaceholderText("Talk or type")
        self.input.setFont(theme.ui_font(11))
        self.input.setFrame(False)
        self.input.setStyleSheet(
            "QLineEdit{background:transparent;color:#F5F0E8;border:none;"
            "selection-background-color:#D97757;selection-color:#1F1E1D;padding:0 4px;}"
        )
        self.input.returnPressed.connect(self._submit)
        self.input.escape.connect(self._on_escape)
        self.mic_btn = _PillButton("mic", self)
        self.mic_btn.toggled.connect(self._on_mic)
        self.stop_btn = _PillButton("stop", self)
        self.stop_btn.clicked.connect(self.stop_clicked.emit)
        self.mini_stop = _PillButton("ministop", self)
        self.mini_stop.clicked.connect(self.stop_clicked.emit)

        self._anim = QVariantAnimation(self)
        self._anim.setDuration(260)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_anim)
        self._anim.finished.connect(self._relayout)

        self._frame_timer = QTimer(self, interval=16, timeout=self._on_frame)
        self._frame_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._blink_timer = QTimer(self, singleShot=True, timeout=self._blink)
        self._blink_timer.start(3000)
        self._collapse_timer = QTimer(self, singleShot=True, timeout=self._auto_collapse)

        self._apply_geometry()

    # ------------------------------------------------------------ public API
    def set_state(self, state: str) -> None:
        if state not in STATES:
            state = "idle"
        if state == self._state:
            return
        self._state = state
        self._t0 = time.monotonic()
        if state == "idle":
            self._levels.extend([0.0] * 24)
        if state in BUSY_STATES or state == "listening":
            self._frame_timer.start()
        self._relayout()
        self._apply_geometry(animate=True)
        self.update()

    def state(self) -> str:
        return self._state

    def set_text(self, text: str, transcript: bool = False) -> None:
        """Second line: live transcript (transcript=True) or the latest caption."""
        text = " ".join((text or "").split())
        if text == self._text and transcript == self._text_is_transcript:
            return
        self._text = text
        self._text_is_transcript = transcript
        self._apply_geometry(animate=True)
        self.update()

    def set_level(self, level: float) -> None:
        lv = max(0.0, min(1.0, float(level)))
        self._level = self._level * 0.5 + lv * 0.5
        self._levels.append(self._level)

    def set_muted(self, muted: bool) -> None:
        self.mic_btn.blockSignals(True)
        self.mic_btn.setChecked(not muted)
        self.mic_btn.blockSignals(False)
        self.update()

    def set_mic_available(self, available: bool) -> None:
        self._mic_available = available
        self.mic_btn.setToolTip("Microphone on / off (processed on this computer)" if available
                                else "No microphone or speech model found")
        self.update()

    @property
    def expanded(self) -> bool:
        return self._expanded

    @property
    def busy(self) -> bool:
        return self._state in BUSY_STATES

    def expand(self, focus: bool = True) -> None:
        self._collapse_timer.stop()
        if not self._expanded:
            self._expanded = True
            self._animate_exp(1.0)
            self.expanded_changed.emit(True)
        if not self.isVisible():
            self.show()
        if focus:
            self.raise_()
            self.activateWindow()
            winutil.force_foreground(winutil.hwnd_of(self))
            self.input.setFocus(Qt.FocusReason.ShortcutFocusReason)

    def collapse(self) -> None:
        if self._expanded:
            self._expanded = False
            self.input.clearFocus()
            self._animate_exp(0.0)
            self.expanded_changed.emit(False)

    def toggle(self) -> None:
        self.collapse() if self._expanded else self.expand()

    def place(self) -> None:
        self._apply_geometry()

    # ------------------------------------------------------------ internals
    def _submit(self) -> None:
        t = self.input.text().strip()
        if t:
            self.input.clear()
            self.submitted.emit(t)

    def _on_escape(self) -> None:
        if self.input.text():
            self.input.clear()
        elif not self.busy:
            self.collapse()

    def _on_mic(self, on: bool) -> None:
        self.mic_toggled.emit(bool(on))
        self.update()

    def _blink(self) -> None:
        if self._frame == "idle":
            self._frame = "blink"
            self.update()
            QTimer.singleShot(140, self._unblink)
        self._blink_timer.start(random.randint(2600, 5600))

    def _unblink(self) -> None:
        self._frame = "idle"
        self.update()

    def _auto_collapse(self) -> None:
        if not self.busy and not self.input.text() and not self.input.hasFocus():
            self.collapse()

    def changeEvent(self, e):
        super().changeEvent(e)
        if e.type() == e.Type.ActivationChange and not self.isActiveWindow() and self._expanded:
            self._collapse_timer.start(1500)

    def _animate_exp(self, target: float) -> None:
        self._anim.stop()
        self._anim.setStartValue(float(self._exp))
        self._anim.setEndValue(float(target))
        self._anim.start()
        if target < 0.5:
            self._show_children(False)

    def _on_anim(self, v) -> None:
        self._exp = float(v)
        self._apply_geometry()
        if self._exp > 0.85 and self._expanded:
            self._show_children(True)

    def _on_frame(self) -> None:
        if self._state == "idle" and not self._anim.state() == QVariantAnimation.State.Running:
            self._frame_timer.stop()
        if self._state == "listening" and len(self._levels):
            # gentle decay so the waveform settles when quiet
            self._level *= 0.92
        self.update()

    # ---- sizes
    def _label(self) -> str:
        if self._text and self._state != "idle":
            return self._text
        return STATE_LABELS.get(self._state, "")

    def _collapsed_width(self) -> float:
        base = 12 + 28 + 8 + 30 + 12        # pad, mascot, gap, indicator, pad
        if self._state == "idle" and not self._text:
            return base
        fm = QFontMetricsF(theme.ui_font(10, QFont.Weight.DemiBold))
        w = base + min(300.0, fm.horizontalAdvance(self._label())) + 6
        if self.busy:
            w += 26 + 8
        return w

    def _target_size(self) -> tuple[float, float]:
        cw, ch = self._collapsed_width(), float(H_COLLAPSED)
        ew = float(W_EXPANDED)
        eh = float(H_ROW + (H_TEXT if self._text else 0))
        k = self._exp
        return cw + (ew - cw) * k, ch + (eh - ch) * k

    def _apply_geometry(self, animate: bool = False) -> None:
        w, h = self._target_size()
        W, H = int(math.ceil(w)) + 2 * MARGIN, int(math.ceil(h)) + 2 * MARGIN
        scr = QGuiApplication.primaryScreen()
        g = scr.availableGeometry() if scr else QRect(0, 0, 1280, 720)
        x = g.x() + (g.width() - W) // 2
        y = g.y() + 10 - MARGIN + 4
        self.setGeometry(x, y, W, H)
        self._relayout()

    def _show_children(self, on: bool) -> None:
        self.input.setVisible(on)
        self.mic_btn.setVisible(on)
        self.stop_btn.setVisible(on and self.busy)
        self.mini_stop.setVisible((not on) and self.busy and self._exp < 0.15)

    def _relayout(self) -> None:
        r = self._card_rect()
        expanded = self._expanded and self._exp > 0.85
        if expanded:
            row_c = r.y() + H_ROW / 2
            right = r.right() - 10
            if self.busy:
                self.stop_btn.move(int(right - self.stop_btn.width()), int(row_c - self.stop_btn.height() / 2))
                right -= self.stop_btn.width() + 6
            self.mic_btn.move(int(right - self.mic_btn.width()), int(row_c - self.mic_btn.height() / 2))
            right -= self.mic_btn.width() + 8
            left = r.x() + 12 + 28 + 8 + 30 + 6
            self.input.setGeometry(int(left), int(row_c - 15), int(max(40, right - left)), 30)
        else:
            self.mini_stop.move(int(r.right() - 10 - self.mini_stop.width()),
                                int(r.y() + H_COLLAPSED / 2 - self.mini_stop.height() / 2))
        self._show_children(expanded)

    def _card_rect(self) -> QRectF:
        return QRectF(MARGIN, MARGIN, self.width() - 2 * MARGIN, self.height() - 2 * MARGIN)

    # ------------------------------------------------------------ input
    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and not self._expanded:
            self.expand()
        elif e.button() == Qt.MouseButton.LeftButton:
            self.input.setFocus()
        super().mousePressEvent(e)

    def contextMenuEvent(self, e):
        m = QMenu(self)
        m.addAction("Clear marks", self.clear_requested.emit)
        m.addAction("Settings…", self.settings_requested.emit)
        m.addSeparator()
        m.addAction("Collapse", self.collapse)
        m.exec(e.globalPos())

    # ------------------------------------------------------------ painting
    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        r = self._card_rect()
        k = self._exp
        radius = (H_COLLAPSED / 2) * (1 - k) + 24 * k
        radius = min(radius, r.height() / 2)
        theme.rounded_shadow(p, r, radius, spread=MARGIN - 2, strength=0.55)
        p.setPen(_pen(theme.with_alpha(theme.CREAM, 0.10), 1))
        p.setBrush(theme.with_alpha(theme.INK, 0.94))
        p.drawRoundedRect(r, radius, radius)
        # subtle coral rim while busy
        if self.busy or self._state == "listening":
            t = time.monotonic() - self._t0
            a = 0.35 + 0.25 * math.sin(t * 3)
            p.setPen(_pen(theme.with_alpha(theme.CORAL, a), 1.3))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(r.adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)

        row_h = H_COLLAPSED + (H_ROW - H_COLLAPSED) * k
        row_c = r.y() + row_h / 2
        # mascot (the logo spot)
        bob = 0.0
        frame = self._frame
        t = time.monotonic() - self._t0
        if self._state == "thinking":
            bob = -abs(math.sin(t * 5.0)) * 1.0
        elif self._state == "acting":
            bob = -abs(math.sin(t * 8.0)) * 0.5
        elif self._state == "waiting":
            frame = "wave" if int(t * 2) % 2 == 0 else frame
        mascot_rect = QRectF(r.x() + 12, row_c - 16, 28, 32)
        theme.paint_mascot(p, mascot_rect, frame, y_offset=bob)
        # indicator
        ind = QRectF(mascot_rect.right() + 8, row_c - 10, 30, 20)
        self._paint_indicator(p, ind, t)
        # collapsed label
        if k < 0.5:
            lab = self._label() if not (self._state == "idle" and not self._text) else ""
            if lab:
                f = theme.ui_font(10, QFont.Weight.DemiBold)
                p.setFont(f)
                fm = QFontMetricsF(f)
                maxw = r.right() - ind.right() - 12 - (34 if self.busy else 0)
                text = fm.elidedText(lab, Qt.TextElideMode.ElideRight, max(10.0, maxw))
                tr = QRectF(ind.right() + 6, r.y(), maxw + 4, H_COLLAPSED)
                p.setOpacity(1 - k * 2)
                if self._state == "thinking" and not self._text:
                    g = QLinearGradient(tr.x(), 0, tr.x() + fm.horizontalAdvance(text), 0)
                    s = (t * 0.8) % 1.6 - 0.3
                    for stop, col in ((max(0, s - 0.3), theme.MUTED), (min(1, max(0, s)), theme.CREAM),
                                      (min(1, s + 0.3), theme.MUTED)):
                        g.setColorAt(stop, col)
                    p.setPen(QPen(g, 1))
                else:
                    p.setPen(theme.CREAM)
                p.drawText(tr, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), text)
                p.setOpacity(1)
        # expanded: second line
        if k > 0.5 and self._text:
            p.setOpacity(min(1.0, (k - 0.5) * 2))
            f = theme.ui_font(9.5)
            f.setItalic(self._text_is_transcript)
            p.setFont(f)
            fm = QFontMetricsF(f)
            tr = QRectF(r.x() + 20, r.y() + H_ROW - 6, r.width() - 40, H_TEXT)
            prefix = "" if self._text_is_transcript else ""
            text = fm.elidedText(prefix + self._text, Qt.TextElideMode.ElideLeft if self._text_is_transcript
                                 else Qt.TextElideMode.ElideRight, tr.width())
            p.setPen(theme.with_alpha(theme.CREAM, 0.72 if self._text_is_transcript else 0.9))
            p.drawText(tr, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), text)
            p.setOpacity(1)
        # divider in expanded mode
        if k > 0.5 and self._text:
            p.setPen(_pen(theme.with_alpha(theme.CREAM, 0.07 * (k - 0.5) * 2), 1))
            p.drawLine(QPointF(r.x() + 18, r.y() + H_ROW - 6), QPointF(r.right() - 18, r.y() + H_ROW - 6))
        p.end()

    def _paint_indicator(self, p: QPainter, r: QRectF, t: float) -> None:
        c = r.center()
        st = self._state
        p.save()
        if st == "listening":
            n = 5
            bw, gap = 3.2, 2.6
            total = n * bw + (n - 1) * gap
            lv = list(self._levels)[-n:]
            for i in range(n):
                amp = lv[i] if i < len(lv) else 0
                wob = 0.18 + 0.12 * math.sin(t * 7 + i * 1.3)
                h = 4 + 14 * min(1.0, max(wob, amp * 1.6))
                x = c.x() - total / 2 + i * (bw + gap)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(theme.CORAL)
                p.drawRoundedRect(QRectF(x, c.y() - h / 2, bw, h), bw / 2, bw / 2)
        elif st == "thinking":
            for i in range(3):
                ph = math.sin(t * 6 - i * 0.8)
                y = c.y() - 3 * max(0.0, ph)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(theme.with_alpha(theme.CORAL, 0.55 + 0.45 * max(0.0, ph)))
                p.drawEllipse(QPointF(c.x() - 8 + i * 8, y), 2.7, 2.7)
        elif st == "acting":
            k = (t * 1.2) % 1.0
            p.setPen(_pen(theme.with_alpha(theme.CORAL, 1 - k), 1.6))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(c, 4 + 6 * k, 4 + 6 * k)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(theme.CORAL)
            p.drawEllipse(c, 4.2, 4.2)
        elif st == "paused":
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(theme.CREAM)
            p.drawRoundedRect(QRectF(c.x() - 5, c.y() - 6, 3.6, 12), 1.5, 1.5)
            p.drawRoundedRect(QRectF(c.x() + 1.4, c.y() - 6, 3.6, 12), 1.5, 1.5)
        elif st == "waiting":
            a = 0.6 + 0.4 * math.sin(t * 4)
            p.setPen(_pen(theme.with_alpha(theme.CORAL, a), 2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(c, 7, 7)
            p.setPen(theme.CORAL)
            p.setFont(theme.ui_font(8.5, QFont.Weight.Bold))
            p.drawText(QRectF(c.x() - 7, c.y() - 7.5, 14, 14), int(Qt.AlignmentFlag.AlignCenter), "?")
        else:  # idle: status dot (coral = waiting for the wake word, grey = mic off)
            on = self.mic_btn.isChecked() and self._mic_available
            p.setPen(Qt.PenStyle.NoPen)
            if on:
                p.setBrush(theme.with_alpha(theme.CORAL, 0.25))
                p.drawEllipse(c, 6.5, 6.5)
            p.setBrush(theme.CORAL if on else theme.MUTED)
            p.drawEllipse(c, 3.6, 3.6)
        p.restore()

    def showEvent(self, e):
        super().showEvent(e)
        winutil.prepare(self)
        winutil.make_tool_window(winutil.hwnd_of(self))

    def sizeHint(self):
        w, h = self._target_size()
        return QSize(int(w) + 2 * MARGIN, int(h) + 2 * MARGIN)
