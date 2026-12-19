"""Palette, fonts and the ClaudeDive mascot.

The mascot is an original pixel-art "minifigure" drawn for this project on a
12 x 14 pixel grid: a stud on top of a blocky head, two dark eyes, a cream
belt, arms with cream hands, and two legs. It is drawn in code (no image files
are needed at runtime); `export_assets()` writes the SVG, PNG and ICO copies
that live in ``claudedive/ui/assets``.
"""
from __future__ import annotations

import struct
from pathlib import Path

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QImage, QPainter, QPixmap

# ---------------------------------------------------------------- palette
CORAL = QColor("#D97757")
CORAL_DARK = QColor("#B85C3E")
CORAL_LIGHT = QColor("#E89A7E")
CREAM = QColor("#F5F0E8")
INK = QColor("#1F1E1D")
INK_SOFT = QColor("#2B2927")
MUTED = QColor("#A8A196")
SHADOW = QColor(0, 0, 0, 90)

HEX = {
    "coral": "#D97757",
    "coral_dark": "#B85C3E",
    "coral_light": "#E89A7E",
    "cream": "#F5F0E8",
    "ink": "#1F1E1D",
}

ASSETS = Path(__file__).resolve().parent / "assets"


def ui_font(point_size: float = 10.0, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
    """System UI font (Segoe UI Variable on Windows 11, falls back gracefully)."""
    f = QFont()
    f.setFamilies(["Segoe UI Variable Text", "Segoe UI Variable", "Segoe UI", "Arial"])
    f.setPointSizeF(point_size)
    f.setWeight(weight)
    f.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    return f


def with_alpha(c: QColor, a: float) -> QColor:
    out = QColor(c)
    out.setAlphaF(max(0.0, min(1.0, a)))
    return out


# ---------------------------------------------------------------- mascot
# Legend: . empty | C coral | D dark coral (shade) | E eye (ink)
#         W cream (hands, belt, eye glint) | L light coral (highlight)
MASCOT_W, MASCOT_H = 12, 14

_BASE = [
    "....DDDD....",  # 0  stud
    "..LCCCCCCC..",  # 1  head
    "..CCCCCCCC..",  # 2
    "..CEWCCEWC..",  # 3  eyes (with glint)
    "..CEECCEEC..",  # 4
    "..CCCDDCCC..",  # 5  mouth
    "...DCCCCD...",  # 6  chin
    "....DDDD....",  # 7  neck
    ".CCCCCCCCCC.",  # 8  shoulders
    "CC.CCCCCC.CC",  # 9  arms + torso
    "WW.DDDDDD.WW",  # 10 hands + belt
    "...CC..CC...",  # 11 legs
    "...CC..CC...",  # 12
    "..DDD..DDD..",  # 13 feet
]

_BLINK = list(_BASE)
_BLINK[3] = "..CCCCCCCC.."
_BLINK[4] = "..CEECCEEC.."

_WAVE = list(_BASE)  # arm raised on the viewer's right
_WAVE[6] = "...DCCCCD.WW"
_WAVE[7] = "....DDDD..CC"
_WAVE[8] = ".CCCCCCCCCC."
_WAVE[9] = "CC.CCCCCC..."
_WAVE[10] = "WW.DDDDDD..."

FRAMES = {"idle": _BASE, "blink": _BLINK, "wave": _WAVE}

_COLORS = {"C": CORAL, "D": CORAL_DARK, "E": INK, "W": CREAM, "L": CORAL_LIGHT}


def paint_mascot(p: QPainter, rect: QRectF, frame: str = "idle", y_offset: float = 0.0,
                 integer_scale: bool = True) -> None:
    """Paint the mascot centred in `rect`. `y_offset` is in mascot pixels (bob)."""
    grid = FRAMES.get(frame, _BASE)
    scale = min(rect.width() / MASCOT_W, rect.height() / (MASCOT_H + 1))
    if integer_scale and scale >= 1:
        scale = float(int(scale))
    w, h = MASCOT_W * scale, MASCOT_H * scale
    x0 = rect.x() + (rect.width() - w) / 2
    y0 = rect.y() + (rect.height() - h) / 2 + y_offset * scale
    if integer_scale:
        x0, y0 = round(x0), round(y0)
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
    p.setPen(Qt.PenStyle.NoPen)
    for r, row in enumerate(grid):
        for c, ch in enumerate(row):
            col = _COLORS.get(ch)
            if col is None:
                continue
            p.setBrush(col)
            # +0.5 overlap avoids hairline seams at fractional scales
            p.drawRect(QRectF(x0 + c * scale, y0 + r * scale, scale + 0.02, scale + 0.02))
    p.restore()


def mascot_pixmap(size: int, frame: str = "idle", dpr: float = 1.0,
                  background: QColor | None = None) -> QPixmap:
    px = QPixmap(int(size * dpr), int(size * dpr))
    px.fill(Qt.GlobalColor.transparent)
    p = QPainter(px)
    if background is not None:
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(background)
        p.drawRoundedRect(QRectF(0, 0, size * dpr, size * dpr), size * dpr * 0.22, size * dpr * 0.22)
        pad = size * dpr * 0.14
        paint_mascot(p, QRectF(pad, pad, size * dpr - 2 * pad, size * dpr - 2 * pad), frame)
    else:
        paint_mascot(p, QRectF(0, 0, size * dpr, size * dpr), frame)
    p.end()
    px.setDevicePixelRatio(dpr)
    return px


def mascot_icon() -> QIcon:
    """App/tray icon: the shipped .ico if present, else rendered on the fly."""
    ico = ASSETS / "mascot.ico"
    if ico.exists():
        icon = QIcon(str(ico))
        if not icon.isNull():
            return icon
    icon = QIcon()
    for s in (16, 20, 24, 32, 40, 48, 64, 128, 256):
        icon.addPixmap(mascot_pixmap(s, background=INK if s >= 24 else None))
    return icon


def mascot_svg(frame: str = "idle") -> str:
    grid = FRAMES.get(frame, _BASE)
    hexes = {"C": HEX["coral"], "D": HEX["coral_dark"], "E": HEX["ink"],
             "W": HEX["cream"], "L": HEX["coral_light"]}
    rects = []
    for r, row in enumerate(grid):
        for c, ch in enumerate(row):
            if ch in hexes:
                rects.append(f'  <rect x="{c}" y="{r}" width="1" height="1" fill="{hexes[ch]}"/>')
    return ("<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 12 14\" width=\"120\" height=\"140\" "
            "shape-rendering=\"crispEdges\">\n"
            "  <title>ClaudeDive mascot (original pixel minifigure)</title>\n"
            + "\n".join(rects) + "\n</svg>\n")


def _png_bytes(img: QImage) -> bytes:
    ba = QByteArray()
    buf = QBuffer(ba)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    buf.close()
    return bytes(ba.data())


def _icon_image(size: int) -> QImage:
    return mascot_pixmap(size, background=INK if size >= 24 else None).toImage()


def write_ico(path: Path, sizes=(16, 24, 32, 48, 64, 128, 256)) -> None:
    """Multi-size ICO with PNG-compressed entries (supported since Vista)."""
    pngs = [(_png_bytes(_icon_image(s)), s) for s in sizes]
    header = struct.pack("<HHH", 0, 1, len(pngs))
    offset = 6 + 16 * len(pngs)
    entries, data = b"", b""
    for blob, s in pngs:
        dim = 0 if s >= 256 else s
        entries += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(blob), offset)
        offset += len(blob)
        data += blob
    path.write_bytes(header + entries + data)


def export_assets(folder: Path = ASSETS) -> list[Path]:
    """Write mascot.svg (+ frames), mascot-256.png and mascot.ico."""
    folder.mkdir(parents=True, exist_ok=True)
    out = []
    for name in FRAMES:
        p = folder / ("mascot.svg" if name == "idle" else f"mascot-{name}.svg")
        p.write_text(mascot_svg(name), encoding="utf-8")
        out.append(p)
    png = folder / "mascot-256.png"
    _icon_image(256).save(str(png), "PNG")
    out.append(png)
    plain = folder / "mascot-plain-256.png"
    mascot_pixmap(256).toImage().save(str(plain), "PNG")
    out.append(plain)
    ico = folder / "mascot.ico"
    write_ico(ico)
    out.append(ico)
    return out


def rounded_shadow(p: QPainter, rect: QRectF, radius: float, spread: int = 10,
                   strength: float = 0.28) -> None:
    """Cheap soft shadow: stacked translucent rounded rects."""
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setPen(Qt.PenStyle.NoPen)
    for i in range(spread, 0, -1):
        a = strength * (1 - i / (spread + 1)) ** 2 / 3.2
        p.setBrush(QColor(0, 0, 0, int(255 * a)))
        r = rect.adjusted(-i, -i + 2, i, i + 2)
        p.drawRoundedRect(r, radius + i, radius + i)
    p.restore()


def spark_points(cx: float, cy: float, r_out: float, r_in: float, angle_deg: float,
                 points: int = 8) -> list[QPointF]:
    """Generic n-point starburst polygon (alternating outer / inner radii)."""
    import math
    pts = []
    for i in range(points * 2):
        a = math.radians(angle_deg + i * 180.0 / points)
        r = r_out if i % 2 == 0 else r_in
        pts.append(QPointF(cx + r * math.cos(a), cy + r * math.sin(a)))
    return pts
