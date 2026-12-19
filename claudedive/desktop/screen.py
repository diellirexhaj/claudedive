"""Screen capture of the primary display.

Screenshots stay in memory: they are encoded to JPEG and handed to Claude
Code, never written to disk. ClaudeDive's own windows exclude themselves from
capture (``WDA_EXCLUDEFROMCAPTURE``), so they do not appear here.
"""

from __future__ import annotations

import io
from dataclasses import dataclass

import mss
from PIL import Image

from .input import ensure_dpi_aware

JPEG_QUALITY = 72


@dataclass
class Shot:
    jpeg: bytes
    width: int      # screenshot pixels
    height: int
    scale: float    # real pixels per screenshot pixel
    left: int       # real-screen origin of the captured display
    top: int


def _mss():
    factory = getattr(mss, "MSS", None) or mss.mss
    return factory()


def _grab_primary() -> tuple[Image.Image, dict]:
    ensure_dpi_aware()
    with _mss() as sct:
        mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
        raw = sct.grab(mon)
        img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
        return img, dict(mon)


def capture(max_width: int = 1568) -> Shot:
    """Capture the primary display, downscaled to at most ``max_width`` wide."""
    img, mon = _grab_primary()
    real_w, real_h = img.size
    max_width = max(int(max_width), 64)
    if real_w > max_width:
        w = max_width
        h = max(round(real_h * max_width / real_w), 1)
        img = img.resize((w, h), Image.LANCZOS)
    w, h = img.size
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=JPEG_QUALITY, optimize=True)
    return Shot(
        jpeg=buf.getvalue(),
        width=w,
        height=h,
        scale=real_w / w,
        left=int(mon.get("left", 0)),
        top=int(mon.get("top", 0)),
    )


def capture_small(width: int = 160) -> bytes:
    """A tiny grayscale capture used to detect when the screen has settled."""
    img, _ = _grab_primary()
    real_w, real_h = img.size
    h = max(round(real_h * width / real_w), 1)
    small = img.convert("L").resize((width, h), Image.BILINEAR)
    # Quantise so sub-pixel noise (e.g. a blinking caret's antialias) doesn't count.
    return bytes(v >> 3 for v in small.tobytes())


def to_real(shot_x: float, shot_y: float, shot: Shot) -> tuple[int, int]:
    """Convert screenshot pixels to real screen pixels (clamped to the display)."""
    sx = min(max(float(shot_x), 0.0), shot.width - 1)
    sy = min(max(float(shot_y), 0.0), shot.height - 1)
    real_w = round(shot.width * shot.scale)
    real_h = round(shot.height * shot.scale)
    x = shot.left + min(round(sx * shot.scale), real_w - 1)
    y = shot.top + min(round(sy * shot.scale), real_h - 1)
    return int(x), int(y)
