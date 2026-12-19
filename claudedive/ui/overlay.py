"""Click-through, always-on-top transparent layer over the primary display.

Draws the agent pointer, caption cards and annotations (circle, box, arrow,
label). Because the overlay ignores the mouse, each annotation's close "x" is
a tiny separate top-level window (`_CloseDot`) that *does* take clicks. The
pill and tray also offer "Clear marks", which calls `clear()`.

Public coordinates (move_pointer, annotate, show_ring) are REAL screen pixels,
as in the IPC contract; they are converted to Qt logical pixels here.
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from typing import Callable

from PySide6.QtCore import QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QGuiApplication, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QWidget

from . import theme, winutil
from .pointer import AgentPointer, ease_in_out_cubic


def _pen(color, width=1.0) -> QPen:
    pn = QPen(color, width)
    pn.setCapStyle(Qt.PenCapStyle.RoundCap)
    pn.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    return pn


@dataclass
class Annotation:
    id: int
    shape: str
    rect: QRectF                 # logical, overlay-local bounding box
    p1: QPointF = field(default_factory=QPointF)
    p2: QPointF = field(default_factory=QPointF)
    text: str = ""
    born: float = field(default_factory=time.monotonic)
    close: "QWidget | None" = None


class _CloseDot(QWidget):
    """18 px clickable 'x' that removes one annotation."""

    SIZE = 20

    def __init__(self, on_click: Callable[[], None]):
        super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool
                         | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFixedSize(self.SIZE, self.SIZE)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Remove this mark")
        self._on_click = on_click
        self._hover = False

    def showEvent(self, e):
        super().showEvent(e)
        winutil.prepare(self, no_activate=True)

    def enterEvent(self, e):
        self._hover = True
        self.update()

    def leaveEvent(self, e):
        self._hover = False
        self.update()

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self._on_click()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(2, 2, self.SIZE - 4, self.SIZE - 4)
        p.setPen(QPen(theme.CORAL, 1.2))
        p.setBrush(theme.CORAL if self._hover else theme.INK)
        p.drawEllipse(r)
        p.setPen(_pen(theme.CREAM, 1.6))
        c = r.center()
        d = 3.4
        p.drawLine(QPointF(c.x() - d, c.y() - d), QPointF(c.x() + d, c.y() + d))
        p.drawLine(QPointF(c.x() - d, c.y() + d), QPointF(c.x() + d, c.y() - d))


class Overlay(QWidget):
    annotation_removed = Signal(int)

    def __init__(self, settings=None, screen=None, close_buttons: bool = True):
        super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool
                         | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowTransparentForInput
                         | Qt.WindowType.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.settings = settings
        self._screen = screen or QGuiApplication.primaryScreen()
        self._close_buttons = close_buttons
        self.pointer = AgentPointer(getattr(settings, "pointer_speed", 1.0))
        self._annotations: dict[int, Annotation] = {}
        self._next_id = 1
        self._caption = ""
        self._caption_alpha = 0.0
        self._caption_target = 0.0
        self._caption_rect = QRectF()
        self._caption_hide = QTimer(self, singleShot=True, timeout=self._fade_caption)
        self._ring: QPointF | None = None
        self._ring_t0 = 0.0
        self._last_dirty = QRectF()
        self._timer = QTimer(self, interval=16, timeout=self._tick)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._fit_screen()

    # ------------------------------------------------------------ setup
    def _fit_screen(self) -> None:
        g = self._screen.geometry() if self._screen else QRect(0, 0, 1280, 720)
        # one px short of full height so Windows does not treat us as a
        # full-screen app (which would hide the taskbar / mute notifications)
        self.setGeometry(g.x(), g.y(), g.width(), g.height() - 1)

    def showEvent(self, e):
        super().showEvent(e)
        winutil.prepare(self, click_through=True)

    def apply_settings(self, settings) -> None:
        self.settings = settings
        self.pointer.speed = getattr(settings, "pointer_speed", 1.0)

    def _to_local(self, x: float, y: float) -> QPointF:
        lx, ly = winutil.real_to_logical(x, y, self._screen)
        return QPointF(lx - self.x(), ly - self.y())

    def _scale(self) -> float:
        return (self._screen.devicePixelRatio() if self._screen else 1.0) or 1.0

    def _ensure_running(self) -> None:
        if not self.isVisible():
            self.show()
        if not self._timer.isActive():
            self.pointer._last_tick = time.monotonic()
            self._timer.start()

    # ------------------------------------------------------------ pointer
    def move_pointer(self, x: int, y: int, action: str = "move",
                     done_cb: Callable[[], None] | None = None) -> None:
        """Animate the agent pointer to real-pixel (x, y); done_cb on arrival."""
        target = self._to_local(x, y)
        origin = QPointF(self.width() / 2, 70)  # first appearance: out of the pill
        self.pointer.move_to(target, action, done_cb, origin=origin)
        self._ensure_running()

    def hide_pointer(self) -> None:
        self.pointer.hide()
        self._ensure_running()

    # ------------------------------------------------------------ captions
    def caption(self, text: str, seconds: float | None = None) -> None:
        text = (text or "").strip()
        if not text:
            self._fade_caption()
            return
        self._caption = text[:600]
        self._caption_target = 1.0
        secs = float(getattr(self.settings, "caption_seconds", 6.0) or 6.0)
        secs += min(8.0, len(self._caption) / 40.0)
        if seconds:
            secs = float(seconds)
        self._caption_hide.start(int(secs * 1000))
        self._ensure_running()
        self.update()

    def _fade_caption(self) -> None:
        self._caption_target = 0.0
        self._ensure_running()

    # ------------------------------------------------------------ annotations
    def annotate(self, shape: str, x: int = 0, y: int = 0, w: int = 0, h: int = 0,
                 x2: int = 0, y2: int = 0, text: str = "") -> int:
        """Add a mark; returns its id.

        circle: centred on (x, y), diameter max(w, h) (default 90 px)
        box:    top-left (x, y), size w x h
        arrow:  from (x, y) to the tip at (x2, y2); if x2 = y2 = 0 the tip is
                at (x, y) and the tail comes from the upper left
        label:  text chip at (x, y)
        `text` is shown beside any shape.
        """
        shape = (shape or "circle").lower()
        sc = self._scale()
        p1 = self._to_local(x, y)
        if shape == "box":
            p2 = self._to_local(x + max(w, 8), y + max(h, 8))
            rect = QRectF(p1, p2).normalized()
        elif shape == "arrow":
            if x2 == 0 and y2 == 0:
                tip = p1
                tail = QPointF(tip.x() - 110, tip.y() - 80)
            else:
                tail, tip = p1, self._to_local(x2, y2)
            p1, p2 = tail, tip
            rect = QRectF(tail, tip).normalized().adjusted(-14, -14, 14, 14)
        elif shape == "label":
            f = theme.ui_font(10.5, QFont.Weight.DemiBold)
            fm = QFontMetricsF(f)
            tw = min(420.0, fm.horizontalAdvance(text or "Here")) + 24
            rect = QRectF(p1.x(), p1.y(), tw, fm.height() + 12)
            p2 = QPointF()
        else:
            shape = "circle"
            d = (max(w, h) or 90) / sc
            rect = QRectF(p1.x() - d / 2, p1.y() - d / 2, d, d)
            p2 = QPointF()
        ann = Annotation(self._next_id, shape, rect, p1, p2, text or "")
        self._next_id += 1
        self._annotations[ann.id] = ann
        if self._close_buttons:
            dot = _CloseDot(lambda i=ann.id: self.remove_annotation(i))
            anchor = rect.topRight() + QPointF(self.x() + 2, self.y() - dot.SIZE + 4)
            if shape == "label":
                anchor = rect.topRight() + QPointF(self.x() - 4, self.y() - dot.SIZE / 2)
            dot.move(int(anchor.x()), int(anchor.y()))
            ann.close = dot
            dot.show()
        # Marks remove themselves so nothing is left on screen after a task.
        secs = float(getattr(self.settings, "annotation_seconds", 12.0) or 12.0)
        QTimer.singleShot(int(secs * 1000), self, lambda i=ann.id: self.remove_annotation(i))
        self._ensure_running()
        self.update()
        return ann.id

    def remove_annotation(self, ann_id: int) -> None:
        ann = self._annotations.pop(ann_id, None)
        if ann is None:
            return
        if ann.close is not None:
            ann.close.hide()
            ann.close.deleteLater()
        self.update()
        self.annotation_removed.emit(ann_id)

    def clear(self) -> None:
        for i in list(self._annotations):
            self.remove_annotation(i)
        self.update()

    @property
    def annotation_count(self) -> int:
        return len(self._annotations)

    # ------------------------------------------------------------ confirm ring
    def show_ring(self, x: int | None, y: int | None) -> None:
        if x is None or y is None:
            self._ring = None
            return
        self._ring = self._to_local(x, y)
        self._ring_t0 = time.monotonic()
        self._ensure_running()

    def hide_ring(self) -> None:
        self._ring = None
        self.update()

    # ------------------------------------------------------------ frame loop
    def _tick(self) -> None:
        self.pointer.tick()
        if self._caption_alpha != self._caption_target:
            step = 0.08
            if self._caption_alpha < self._caption_target:
                self._caption_alpha = min(self._caption_target, self._caption_alpha + step)
            else:
                self._caption_alpha = max(self._caption_target, self._caption_alpha - step)
        young = any(time.monotonic() - a.born < 0.5 for a in self._annotations.values())
        busy = (self.pointer.animating or self.pointer.visible or young or self._ring is not None
                or self._caption_alpha != self._caption_target)
        # partial repaint around the pointer; full repaint for the rest
        if self.pointer.visible or self.pointer.animating:
            b = self.pointer.bounds()
            self.update(b.united(self._last_dirty).toAlignedRect() if not self._last_dirty.isNull()
                        else b.toAlignedRect())
            self._last_dirty = b
        if young or self._ring is not None or self._caption_alpha != self._caption_target:
            self.update()
        if not busy:
            self._timer.stop()
            self.update()
            self._last_dirty = QRectF()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        for ann in self._annotations.values():
            self._paint_annotation(p, ann)
        if self._ring is not None:
            self._paint_ring(p)
        if self._caption_alpha > 0.01 and self._caption:
            self._paint_caption(p)
        self.pointer.paint(p)
        p.end()

    def _paint_annotation(self, p: QPainter, a: Annotation) -> None:
        k = ease_in_out_cubic(min(1.0, (time.monotonic() - a.born) / 0.35))
        coral = theme.with_alpha(theme.CORAL, k)
        glow = _pen(theme.with_alpha(theme.CREAM, 0.75 * k), 7.0)
        pen = _pen(coral, 3.5)
        p.setBrush(Qt.BrushStyle.NoBrush)
        if a.shape == "circle":
            r = a.rect
            grow = 1.25 - 0.25 * k
            c = r.center()
            rr = QRectF(c.x() - r.width() * grow / 2, c.y() - r.height() * grow / 2,
                        r.width() * grow, r.height() * grow)
            for pn in (glow, pen):
                p.setPen(pn)
                p.drawEllipse(rr)
        elif a.shape == "box":
            for pn in (glow, pen):
                p.setPen(pn)
                p.drawRoundedRect(a.rect, 8, 8)
        elif a.shape == "arrow":
            tail, tip = a.p1, a.p2
            tip_k = QPointF(tail.x() + (tip.x() - tail.x()) * k, tail.y() + (tip.y() - tail.y()) * k)
            ang = math.atan2(tip_k.y() - tail.y(), tip_k.x() - tail.x())
            head = 16
            back = QPointF(tip_k.x() - head * 0.7 * math.cos(ang), tip_k.y() - head * 0.7 * math.sin(ang))
            for pn in (glow, pen):
                p.setPen(pn)
                p.drawLine(tail, back)
            poly = QPolygonF([tip_k,
                              QPointF(tip_k.x() - head * math.cos(ang - 0.45), tip_k.y() - head * math.sin(ang - 0.45)),
                              QPointF(tip_k.x() - head * math.cos(ang + 0.45), tip_k.y() - head * math.sin(ang + 0.45))])
            p.setPen(_pen(coral, 2))
            p.setBrush(coral)
            p.drawPolygon(poly)
        if a.shape == "label" or a.text:
            self._paint_chip(p, a, k)

    def _paint_chip(self, p: QPainter, a: Annotation, k: float) -> None:
        f = theme.ui_font(10.5, QFont.Weight.DemiBold)
        p.setFont(f)
        fm = QFontMetricsF(f)
        text = a.text or "Here"
        tw = min(420.0, fm.horizontalAdvance(text))
        text = fm.elidedText(text, Qt.TextElideMode.ElideRight, tw)
        h = fm.height() + 12
        if a.shape == "label":
            chip = QRectF(a.rect.x(), a.rect.y(), tw + 24, h)
        elif a.shape == "arrow":
            chip = QRectF(a.p1.x() - (tw + 24) / 2, a.p1.y() - h - 6, tw + 24, h)
        else:
            chip = QRectF(a.rect.center().x() - (tw + 24) / 2, a.rect.bottom() + 8, tw + 24, h)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(0, 0, 0, int(60 * k)))
        p.drawRoundedRect(chip.translated(0, 2), h / 2, h / 2)
        p.setBrush(theme.with_alpha(theme.CORAL, k))
        p.drawRoundedRect(chip, h / 2, h / 2)
        p.setPen(theme.with_alpha(theme.CREAM, k))
        p.drawText(chip, Qt.AlignmentFlag.AlignCenter, text)

    def _paint_ring(self, p: QPainter) -> None:
        t = time.monotonic() - self._ring_t0
        c = self._ring
        for i in range(2):
            k = ((t * 0.9 + i * 0.5) % 1.0)
            r = 18 + 26 * k
            p.setPen(QPen(theme.with_alpha(theme.CORAL, 0.8 * (1 - k)), 3))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(c, r, r)
        p.setPen(QPen(theme.CREAM, 2))
        p.setBrush(theme.CORAL)
        p.drawEllipse(c, 7, 7)

    def _paint_caption(self, p: QPainter) -> None:
        a = self._caption_alpha
        f = theme.ui_font(12.0)
        p.setFont(f)
        fm = QFontMetricsF(f)
        maxw = min(720.0, self.width() * 0.6)
        icon = 30
        pad = 18
        text_rect = fm.boundingRect(QRectF(0, 0, maxw, 400), int(Qt.TextFlag.TextWordWrap), self._caption)
        tw = min(maxw, text_rect.width())
        th = min(fm.height() * 6, text_rect.height())
        w = tw + icon + pad * 2 + 12
        h = max(th, icon) + pad * 1.4
        slide = (1 - ease_in_out_cubic(a)) * 14
        card = QRectF((self.width() - w) / 2, self.height() - h - 90 + slide, w, h)
        theme.rounded_shadow(p, card, 16, spread=10, strength=0.5 * a)
        p.setPen(QPen(theme.with_alpha(theme.CORAL, 0.35 * a), 1))
        p.setBrush(theme.with_alpha(theme.INK, 0.94 * a))
        p.drawRoundedRect(card, 16, 16)
        ic = QRectF(card.x() + pad - 2, card.center().y() - icon / 2, icon, icon)
        p.setOpacity(a)
        theme.paint_mascot(p, ic, "idle")
        p.setOpacity(1.0)
        p.setPen(theme.with_alpha(theme.CREAM, a))
        tr = QRectF(ic.right() + 12, card.y() + (h - th) / 2, tw + 2, th)
        p.drawText(tr, int(Qt.TextFlag.TextWordWrap | Qt.AlignmentFlag.AlignVCenter), self._caption)
        self._caption_rect = card

    def closeEvent(self, e):
        self.clear()
        super().closeEvent(e)
