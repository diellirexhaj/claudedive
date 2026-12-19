"""Render every ClaudeDive UI state with fake data and save PNGs.

    python scripts/preview_ui.py            # offscreen, PNGs into a temp folder
    python scripts/preview_ui.py --out DIR  # choose the folder
    python scripts/preview_ui.py --show     # also show the real windows for a few seconds

Nothing is sent anywhere; no input is injected; no hotkey is registered.
"""
from __future__ import annotations

import argparse
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(Path(tempfile.gettempdir()) / "claudedive-preview"))
    ap.add_argument("--show", action="store_true", help="show real windows briefly")
    ap.add_argument("--export-assets", action="store_true", help="rewrite claudedive/ui/assets")
    args = ap.parse_args()
    if not args.show:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        windir = os.environ.get("WINDIR", "C:/Windows")
        if Path(windir, "Fonts").is_dir():  # offscreen Qt needs to be told where fonts are
            os.environ.setdefault("QT_QPA_FONTDIR", str(Path(windir, "Fonts")))

    from PySide6.QtCore import QPointF, QRectF, Qt
    from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPixmap
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(sys.argv)
    from claudedive.ui import theme
    from claudedive.ui.confirm import ConfirmCard, WelcomeCard
    from claudedive.ui.overlay import Overlay
    from claudedive.ui.pill import Pill

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    if args.export_assets:
        for p in theme.export_assets():
            print("asset", p)

    class FakeSettings:
        pointer_speed = 1.0
        caption_seconds = 6.0
        hotkey = "ctrl+shift+space"

    def pump(seconds: float) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            app.processEvents()
            time.sleep(0.005)

    def desktop(w: int, h: int) -> QPixmap:
        """A neutral fake desktop so translucent widgets read correctly."""
        bg = QPixmap(w, h)
        p = QPainter(bg)
        g = QLinearGradient(0, 0, w, h)
        g.setColorAt(0, QColor("#E9E4DA"))
        g.setColorAt(1, QColor("#CFC8BB"))
        p.fillRect(0, 0, w, h, g)
        # a fake app window
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#FFFFFF"))
        p.drawRoundedRect(QRectF(w * 0.08, h * 0.18, w * 0.84, h * 0.76), 10, 10)
        p.setBrush(QColor("#F1EEE8"))
        p.drawRoundedRect(QRectF(w * 0.08, h * 0.18, w * 0.84, 34), 10, 10)
        p.setBrush(QColor("#DAD4CA"))
        for i in range(5):
            p.drawRoundedRect(QRectF(w * 0.12, h * 0.18 + 60 + i * 30, w * (0.5 - i * 0.05), 12), 6, 6)
        p.setBrush(QColor("#3B6FD8"))
        p.drawRoundedRect(QRectF(w * 0.62, h * 0.62, 120, 36), 8, 8)
        p.setPen(QColor("#FFFFFF"))
        p.setFont(theme.ui_font(10, QFont.Weight.DemiBold))
        p.drawText(QRectF(w * 0.62, h * 0.62, 120, 36), Qt.AlignmentFlag.AlignCenter, "Send")
        p.end()
        return bg

    def save_on_bg(widget, name: str, pad: int = 24) -> Path:
        px = widget.grab()
        bg = desktop(px.width() + 2 * pad, px.height() + 2 * pad)
        p = QPainter(bg)
        p.drawPixmap(pad, pad, px)
        p.end()
        path = out / f"{name}.png"
        bg.save(str(path))
        print("saved", path)
        return path

    # ---------------------------------------------------------- pill states
    pill = Pill()
    if args.show:
        pill.show()
    pill.set_muted(False)
    pump(0.05)
    save_on_bg(pill, "pill-idle")

    pill.set_state("listening")
    for i in range(30):
        pill.set_level(abs(((i * 37) % 17) / 17 - 0.4))
    pill.set_text("open my downloads folder and", transcript=True)
    pump(0.3)
    save_on_bg(pill, "pill-listening-collapsed")
    pill.expand(focus=False)
    pump(0.45)
    save_on_bg(pill, "pill-listening")

    pill.set_text("")
    pill.input.setText("")
    pill.set_state("idle")
    pump(0.1)
    save_on_bg(pill, "pill-expanded-idle")

    pill.set_state("thinking")
    pill.set_text("Looking at your screen…")
    pump(0.35)
    save_on_bg(pill, "pill-thinking")
    pill.set_state("acting")
    pill.set_text("Clicking “Downloads” in File Explorer")
    pump(0.2)
    save_on_bg(pill, "pill-acting")
    pill.collapse()
    pump(0.45)
    save_on_bg(pill, "pill-acting-collapsed")
    pill.set_text("")
    pill.set_state("paused")
    pump(0.4)
    save_on_bg(pill, "pill-paused")
    pill.set_state("waiting")
    pump(0.4)
    save_on_bg(pill, "pill-waiting")
    pill.set_state("thinking")
    pump(0.6)
    save_on_bg(pill, "pill-thinking-collapsed")
    pill.set_muted(True)
    pill.set_state("idle")
    pump(0.4)
    save_on_bg(pill, "pill-idle-muted")
    pill.hide()

    # ---------------------------------------------------------- overlay
    ov = Overlay(FakeSettings(), close_buttons=args.show)
    ov.resize(960, 600)
    if args.show:
        ov.show()
    dpr = ov.screen().devicePixelRatio() if ov.screen() else 1.0

    def real(x, y):
        return int(x * dpr), int(y * dpr)

    ov.annotate("circle", *real(250, 330), w=int(110 * dpr), h=int(110 * dpr), text="Your Downloads folder")
    ov.annotate("box", *real(560, 360), w=int(170 * dpr), h=int(70 * dpr))
    ov.annotate("arrow", *real(430, 140), x2=real(560, 260)[0], y2=real(560, 260)[1], text="Settings")
    ov.annotate("label", *real(80, 520), text="Step 2: pick a file")
    ov.caption("I opened File Explorer and found three PDFs from this week. The newest one is ‘invoice-december.pdf’.")
    done = []
    ov.move_pointer(*real(640, 395), "click", lambda: done.append(1))
    pump(1.4)
    # mid-move frame for the trail
    ov.move_pointer(*real(420, 250), "type", None)
    pump(0.22)
    px = ov.grab()
    bg = desktop(px.width(), px.height())
    p = QPainter(bg)
    p.drawPixmap(0, 0, px)
    p.end()
    bg.save(str(out / "overlay.png"))
    print("saved", out / "overlay.png", "arrived:", bool(done))
    pump(0.8)

    # pointer close-up (clean background)
    ov.clear()
    ov.caption("")
    pump(0.6)
    ov.move_pointer(*real(300, 300), "move", None)
    pump(0.9)
    ov.move_pointer(*real(470, 300), "click", None)
    pump(0.55)
    # paint the pointer natively at 2x over a fake desktop for a crisp close-up
    big = desktop(520, 360)
    p = QPainter(big)
    p.scale(2, 2)
    p.translate(-380, -210)
    ov.pointer.paint(p)
    p.end()
    big.save(str(out / "pointer.png"))
    print("saved", out / "pointer.png")
    ov.hide_pointer()
    pump(0.4)
    ov.hide()

    # ---------------------------------------------------------- confirm + welcome
    card = ConfirmCard(None)
    card.ask("Send the email “Quarterly numbers” to finance@example.com?", None, None, lambda ok: None)
    pump(0.3)
    save_on_bg(card, "confirm")
    card.cancel()
    welcome = WelcomeCard("ctrl+shift+space")
    welcome.present()
    pump(0.3)
    save_on_bg(welcome, "welcome")
    welcome.close()

    # ---------------------------------------------------------- mascot sheet
    sheet = QPixmap(600, 220)
    sheet.fill(theme.INK)
    p = QPainter(sheet)
    for i, f in enumerate(["idle", "blink", "wave"]):
        theme.paint_mascot(p, QRectF(30 + i * 140, 20, 120, 180), f)
    p.drawPixmap(470, 30, theme.mascot_pixmap(64, background=theme.INK_SOFT))
    p.drawPixmap(470, 120, theme.mascot_pixmap(32, background=theme.INK_SOFT))
    p.drawPixmap(520, 128, theme.mascot_pixmap(16))
    p.end()
    sheet.save(str(out / "mascot.png"))
    print("saved", out / "mascot.png")

    if args.show:
        pump(1.0)
    pill.close()
    ov.close()
    card.close()
    print("preview folder:", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
