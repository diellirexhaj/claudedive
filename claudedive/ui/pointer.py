"""The agent's own pointer, painted on the overlay with QPainter.

A coral arrow with a cream outline, a small rotating 8-point starburst beside
the tip, a fading trail while it moves, a ripple when it clicks and a label
chip ("Clicking", "Typing", ...) under it. All geometry here is original.

`AgentPointer` is not a widget: the overlay owns it, ticks it from a timer and
asks it to paint itself. Coordinates are overlay-local logical pixels.
"""
from __future__ import annotations

import math
import time
from typing import Callable

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QFontMetricsF, QPainter, QPainterPath, QPen, QPolygonF

from . import theme

ACTION_LABELS = {
    "move": "Moving",
    "click": "Clicking",
    "double": "Double-clicking",
    "right": "Right-clicking",
    "drag": "Dragging",
    "scroll": "Scrolling",
    "type": "Typing",
    "point": "Look here",
}
CLICKY = {"click", "double", "right", "drag"}


def ease_in_out_cubic(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 4 * t * t * t if t < 0.5 else 1 - (-2 * t + 2) ** 3 / 2


def duration_for(distance: float, speed: float) -> float:
    """Seconds for a move of `distance` logical px. speed 0.25 slow .. 4.0 instant."""
    speed = max(0.25, min(4.0, float(speed or 1.0)))
    if speed >= 3.99:
        return 0.06
    base = 0.22 + 0.5 * min(1.0, distance / 1400.0) + 0.08 * math.sqrt(min(distance, 400) / 400)
    return max(0.08, base / speed)


# Arrow polygon (tip at 0,0), in px at scale 1. Classic cursor proportions.
_ARROW = [(0, 0), (0, 19), (4.6, 14.8), (7.8, 21.6), (10.9, 20.2), (7.8, 13.6), (13.6, 13.4)]


class AgentPointer:
    def __init__(self, speed: float = 1.0):
        self.speed = speed
        self.pos = QPointF(-100, -100)
        self.visible = False
        self.alpha = 0.0          # fades in/out
        self.action = "move"
        self.label = ""
        self.scale = 1.4
        self._start = QPointF()
        self._ctrl = QPointF()
        self._end = QPointF()
        self._t0 = 0.0
        self._dur = 0.0
        self._moving = False
        self._done_cb: Callable[[], None] | None = None
        self._trail: list[tuple[QPointF, float]] = []
        self._ripples: list[tuple[QPointF, float]] = []
        self._spin = 0.0
        self._last_tick = time.monotonic()
        self._hiding = False
        self._press = 0.0          # 0..1 "pressed" squash during click

    # ------------------------------------------------------------ control
    def move_to(self, target: QPointF, action: str = "move",
                done_cb: Callable[[], None] | None = None, origin: QPointF | None = None) -> None:
        self._finish_cb()  # never leave a waiter hanging
        if not self.visible:
            self.pos = QPointF(origin) if origin is not None else QPointF(target)
            self.visible = True
            self._trail.clear()
        self._hiding = False
        self.action = action
        self.label = ACTION_LABELS.get(action, action.capitalize())
        self._start = QPointF(self.pos)
        self._end = QPointF(target)
        d = math.hypot(self._end.x() - self._start.x(), self._end.y() - self._start.y())
        # control point: perpendicular offset for a gentle arc
        mx, my = (self._start.x() + self._end.x()) / 2, (self._start.y() + self._end.y()) / 2
        if d > 1:
            nx, ny = -(self._end.y() - self._start.y()) / d, (self._end.x() - self._start.x()) / d
            off = min(140.0, d * 0.14)
            self._ctrl = QPointF(mx + nx * off, my + ny * off)
        else:
            self._ctrl = QPointF(mx, my)
        self._dur = duration_for(d, self.speed) if d > 1 else 0.0
        self._t0 = time.monotonic()
        self._done_cb = done_cb
        self._moving = self._dur > 0
        if not self._moving:
            self.pos = QPointF(self._end)
            self._arrive()

    def hide(self) -> None:
        self._finish_cb()
        self._moving = False
        self._hiding = True

    @property
    def animating(self) -> bool:
        return (self._moving or self._hiding or bool(self._ripples) or bool(self._trail)
                or (self.visible and self.alpha < 1.0) or self._press > 0)

    def _finish_cb(self) -> None:
        cb, self._done_cb = self._done_cb, None
        if cb:
            try:
                cb()
            except Exception:
                pass

    def _arrive(self) -> None:
        self._moving = False
        if self.action in CLICKY:
            self._ripples.append((QPointF(self.pos), time.monotonic()))
            if self.action == "double":
                self._ripples.append((QPointF(self.pos), time.monotonic() + 0.16))
            self._press = 1.0
        self._finish_cb()

    # ------------------------------------------------------------ animation
    def tick(self) -> None:
        now = time.monotonic()
        dt = min(0.1, now - self._last_tick)
        self._last_tick = now
        self._spin = (self._spin + dt * (220 if self._moving else 70)) % 360
        if self._moving:
            t = (now - self._t0) / self._dur
            e = ease_in_out_cubic(t)
            u = 1 - e
            x = u * u * self._start.x() + 2 * u * e * self._ctrl.x() + e * e * self._end.x()
            y = u * u * self._start.y() + 2 * u * e * self._ctrl.y() + e * e * self._end.y()
            self.pos = QPointF(x, y)
            self._trail.append((QPointF(self.pos), now))
            if t >= 1.0:
                self.pos = QPointF(self._end)
                self._arrive()
        self._trail = [(p, t) for p, t in self._trail if now - t < 0.28]
        self._ripples = [(p, t) for p, t in self._ripples if now - t < 0.7]
        if self._press > 0:
            self._press = max(0.0, self._press - dt * 5)
        if self._hiding:
            self.alpha = max(0.0, self.alpha - dt * 4)
            if self.alpha <= 0:
                self.visible = False
                self._hiding = False
                self._trail.clear()
        elif self.visible and self.alpha < 1:
            self.alpha = min(1.0, self.alpha + dt * 6)

    # ------------------------------------------------------------ painting
    def bounds(self) -> QRectF:
        """Area touched by the last paint (for partial repaints)."""
        pts = [self.pos] + [p for p, _ in self._trail] + [p for p, _ in self._ripples]
        xs = [p.x() for p in pts]
        ys = [p.y() for p in pts]
        return QRectF(min(xs) - 60, min(ys) - 60, max(xs) - min(xs) + 220, max(ys) - min(ys) + 130)

    def paint(self, p: QPainter) -> None:
        if not self.visible and not self._ripples:
            return
        now = time.monotonic()
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        a = self.alpha

        # ripples
        for rp, t0 in self._ripples:
            k = (now - t0) / 0.7
            if k < 0:
                continue
            r = 6 + 34 * ease_in_out_cubic(min(1, k * 1.2))
            col = theme.with_alpha(theme.CORAL, 0.55 * (1 - k) * max(a, 0.4))
            p.setPen(QPen(col, 3.0 * (1 - k) + 1))
            p.setBrush(theme.with_alpha(theme.CORAL, 0.12 * (1 - k)))
            p.drawEllipse(rp, r, r)

        if not self.visible:
            p.restore()
            return

        # trail: a tapered, fading ribbon behind the arrow
        n = len(self._trail)
        if n >= 2:
            p.setBrush(Qt.BrushStyle.NoBrush)
            for i in range(1, n):
                (pa, ta), (pb, tb) = self._trail[i - 1], self._trail[i]
                k = max(0.0, 1 - (now - tb) / 0.28)
                if k <= 0:
                    continue
                pen = QPen(theme.with_alpha(theme.CORAL, 0.38 * k * a), 1.5 + 6.5 * k * i / n)
                pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                p.setPen(pen)
                p.drawLine(QPointF(pa.x() + 3, pa.y() + 6), QPointF(pb.x() + 3, pb.y() + 6))

        s = self.scale * (1 - 0.12 * self._press)
        x, y = self.pos.x(), self.pos.y()

        # soft shadow
        poly_s = QPolygonF([QPointF(x + px * s + 1.5, y + py * s + 2.5) for px, py in _ARROW])
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(0, 0, 0, int(60 * a)))
        p.drawPolygon(poly_s)

        # arrow
        poly = QPolygonF([QPointF(x + px * s, y + py * s) for px, py in _ARROW])
        pen = QPen(theme.with_alpha(theme.CREAM, a), 2.0)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(theme.with_alpha(theme.CORAL, a))
        p.drawPolygon(poly)

        # starburst beside the tip (generic 8-point spark), spins
        sx, sy = x + 20 * self.scale, y + 1 * self.scale
        pulse = 1 + 0.12 * math.sin(now * 5)
        r_out = 7.0 * self.scale * pulse
        pts = theme.spark_points(sx, sy, r_out, r_out * 0.38, self._spin, 8)
        path = QPainterPath()
        path.addPolygon(QPolygonF(pts))
        path.closeSubpath()
        p.setPen(QPen(theme.with_alpha(theme.CREAM, 0.9 * a), 1.2))
        p.setBrush(theme.with_alpha(theme.CORAL, a))
        p.drawPath(path)

        # label chip
        if self.label:
            f = theme.ui_font(8.5, theme.QFont.Weight.DemiBold)
            p.setFont(f)
            fm = QFontMetricsF(f)
            tw = fm.horizontalAdvance(self.label)
            chip = QRectF(x + 12 * self.scale, y + 24 * self.scale, tw + 18, fm.height() + 7)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, int(50 * a)))
            p.drawRoundedRect(chip.translated(0, 1.5), chip.height() / 2, chip.height() / 2)
            p.setBrush(theme.with_alpha(theme.INK, 0.92 * a))
            p.setPen(QPen(theme.with_alpha(theme.CORAL, 0.8 * a), 1))
            p.drawRoundedRect(chip, chip.height() / 2, chip.height() / 2)
            p.setPen(theme.with_alpha(theme.CREAM, a))
            p.drawText(chip, Qt.AlignmentFlag.AlignCenter, self.label)
        p.restore()
