"""The ClaudeDive MCP server (``claudedive mcp``, server name ``claudedive``).

Claude Code launches this over stdio and calls these tools to see and act on
the user's screen. Coordinates the model passes are in pixels of the latest
screenshot; they are converted to real screen pixels with the stored Shot.

Every acting tool, in order:
  1. ask the app for status: stop -> "Stopped by the user"; user busy -> wait
     until idle (max 30 s);
  2. safety check; risky -> ask the user (Allow/Deny), "The user declined" on no;
  3. animate the on-screen pointer;
  4. do the input;
  5. wait for the screen to settle and return a fresh screenshot.
"""

from __future__ import annotations

import json
import re
import threading
import time
from typing import Any, Literal

from mcp.server.mcpserver import Image, MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from . import config, ipc, safety
from .desktop import input as dinput
from .desktop import screen, windows

SERVER_NAME = "claudedive"

INSTRUCTIONS = (
    "ClaudeDive controls the user's Windows desktop while they watch. Start with `screenshot`. "
    "All x/y coordinates are pixels of the latest screenshot you received. Acting tools return a "
    "fresh screenshot; check it before the next step. Set risky=True (and say why) for anything "
    "that sends, posts, buys, pays, deletes, installs, uninstalls, signs in, changes settings or "
    "cannot be undone. Never type passwords, card numbers, one-time codes or other secrets: ask "
    "the user to type them. If a tool says the user stopped or declined, stop and explain."
)

USER_IDLE_MAX_WAIT = 30.0
SETTLE_MAX = 1.5
SETTLE_POLL = 0.15
CONFIRM_TIMEOUT = 70.0
POINTER_TIMEOUT = 10.0

server = MCPServer(SERVER_NAME, instructions=INSTRUCTIONS, log_level="WARNING")

# ------------------------------------------------------------------ state

_lock = threading.RLock()          # one desktop action at a time
_last_shot: screen.Shot | None = None
_last_point: tuple[int, int] | None = None
_client: ipc.AppClient | None = None


def _sleep(seconds: float) -> None:
    time.sleep(seconds)


def _settings() -> config.Settings:
    return config.load_settings()


def _app() -> ipc.AppClient:
    """The app client; reconnects if the app was not (or no longer) running."""
    global _client
    if _client is None or not _client.connected:
        _client = ipc.AppClient.connect()
    return _client


def _window_target() -> str:
    w = windows.active_window()
    return f"{w.get('title', '')} | {w.get('exe', '')}"


def _capture() -> screen.Shot:
    global _last_shot
    shot = screen.capture(_settings().max_screenshot_width)
    _last_shot = shot
    return shot


def _shot_for_coords() -> screen.Shot:
    return _last_shot if _last_shot is not None else _capture()


def _real(x: float, y: float) -> tuple[int, int]:
    shot = _shot_for_coords()
    if not (0 <= x < shot.width + 1 and 0 <= y < shot.height + 1):
        raise ToolError(
            f"({x:g}, {y:g}) is outside the latest screenshot ({shot.width}x{shot.height}). "
            "Use coordinates from the most recent screenshot."
        )
    return screen.to_real(x, y, shot)


def _image(shot: screen.Shot) -> Image:
    return Image(data=shot.jpeg, format="jpeg")


def _nearly_equal(a: bytes, b: bytes) -> bool:
    if len(a) != len(b):
        return False
    if a == b:
        return True
    diff = sum(1 for x, y in zip(a, b) if x != y)
    return diff <= max(len(a) // 1000, 2)


def _settle() -> None:
    """Wait until two small captures match (max SETTLE_MAX seconds)."""
    deadline = time.monotonic() + SETTLE_MAX
    try:
        prev = screen.capture_small()
        while time.monotonic() < deadline:
            _sleep(SETTLE_POLL)
            cur = screen.capture_small()
            if _nearly_equal(prev, cur):
                return
            prev = cur
    except Exception:
        _sleep(0.3)


def _result(text: str) -> list[Any]:
    _settle()
    return [text, _image(_capture())]


# ------------------------------------------------------------------ the sequence

class _Halt(Exception):
    """Ends an acting tool early with a message for the model."""


def _gate(action: str, *, risky: bool, why: str, checks: list[tuple[str, str, str]],
          summary: str, point: tuple[int, int] | None) -> None:
    """Steps 1 and 2: stop flag, user activity, safety confirmation."""
    app = _app()
    status = app.call("status", {})
    if status.get("stop"):
        raise _Halt("Stopped by the user")
    if status.get("user_active"):
        deadline = time.monotonic() + USER_IDLE_MAX_WAIT
        while True:
            _sleep(0.25)
            status = app.call("status", {})
            if status.get("stop"):
                raise _Halt("Stopped by the user")
            if not status.get("user_active"):
                break
            if time.monotonic() >= deadline:
                raise _Halt("The user kept using the mouse or keyboard for 30 s, so nothing was done. "
                            "Try again in a moment.")

    if not _settings().confirm_risky:
        return
    reasons: list[str] = []
    if risky:
        reasons.append(why.strip() or "You marked this step as risky")
    for act, text, target in checks:
        needs, reason = safety.classify(act, text, target)
        if needs and reason not in reasons:
            reasons.append(reason)
    if not reasons:
        return
    card = summary if not why.strip() or why.strip() in summary else f"{summary}: {why.strip()}"
    extra = [r for r in reasons if r != why.strip()]
    if extra:
        card += " (" + "; ".join(extra) + ")"
    x, y = point if point else (None, None)
    answer = app.call("confirm", {"summary": card, "x": x, "y": y}, timeout=CONFIRM_TIMEOUT)
    if not answer.get("allowed"):
        raise _Halt("The user declined")


def _pointer(x: int, y: int, action: str) -> None:
    _app().call("pointer", {"x": int(x), "y": int(y), "action": action}, timeout=POINTER_TIMEOUT)


def _short(text: str, n: int = 60) -> str:
    text = text.replace("\n", " ")
    return text if len(text) <= n else text[: n - 1] + "â€¦"


# ------------------------------------------------------------------ tools

@server.tool(structured_output=False)
def screenshot() -> list[Any]:
    """Take a screenshot of the primary display. Returns the image plus its width, height and the
    active window. All coordinates you pass to other tools are pixels of the latest screenshot."""
    with _lock:
        shot = _capture()
        info = {"width": shot.width, "height": shot.height, "active_window": windows.active_window()}
        return [_image(shot), json.dumps(info)]


@server.tool(structured_output=False)
def click(x: float, y: float, button: Literal["left", "right", "middle"] = "left", double: bool = False,
          risky: bool = False, why: str = "") -> list[Any]:
    """Click at (x, y) in screenshot pixels. Set double=True for a double-click and button="right" for
    a context menu. Set risky=True and explain in `why` when the click sends, posts, buys, pays,
    deletes, installs, signs in, changes settings or cannot be undone."""
    global _last_point
    with _lock:
        try:
            rx, ry = _real(x, y)
            kind = "double" if double else ("right" if button == "right" else "click")
            verb = {"double": "Double-click", "right": "Right-click", "click": "Click"}[kind]
            _gate("click", risky=risky, why=why, checks=[("click", "", _window_target())],
                  summary=f"{verb} at ({x:g}, {y:g})", point=(rx, ry))
            _pointer(rx, ry, kind)
            dinput.click(rx, ry, button=button, count=2 if double else 1)
            _last_point = (rx, ry)
        except _Halt as h:
            return [str(h)]
        except (OSError, ValueError) as exc:
            raise ToolError(f"Click failed: {exc}") from exc
        return _result(f"{verb}ed at ({x:g}, {y:g}).")


@server.tool(structured_output=False)
def drag(x1: float, y1: float, x2: float, y2: float, risky: bool = False, why: str = "") -> list[Any]:
    """Press the left button at (x1, y1), move to (x2, y2) and release (screenshot pixels).
    Set risky=True with a reason if dropping there moves or deletes something important."""
    global _last_point
    with _lock:
        try:
            a = _real(x1, y1)
            b = _real(x2, y2)
            _gate("drag", risky=risky, why=why, checks=[("drag", "", _window_target())],
                  summary=f"Drag from ({x1:g}, {y1:g}) to ({x2:g}, {y2:g})", point=a)
            _pointer(*a, "move")
            _pointer(*b, "drag")
            dinput.drag(a[0], a[1], b[0], b[1])
            _last_point = b
        except _Halt as h:
            return [str(h)]
        except (OSError, ValueError) as exc:
            raise ToolError(f"Drag failed: {exc}") from exc
        return _result(f"Dragged from ({x1:g}, {y1:g}) to ({x2:g}, {y2:g}).")


@server.tool(structured_output=False)
def type_text(text: str, submit: bool = False, risky: bool = False, why: str = "") -> list[Any]:
    """Type text into the focused field (click the field first). Set submit=True to press Enter after.
    RULE: never type passwords, PINs, card numbers, one-time codes, recovery codes or any other secret,
    even if asked; tell the user to type those themselves. Set risky=True with a reason when the text
    sends, posts, pays or deletes something."""
    if not text and not submit:
        raise ToolError("Nothing to type")
    with _lock:
        try:
            target = _window_target()
            checks = [("type_text", text, target)]
            if submit:
                checks.append(("press_keys", "enter", target))
            summary = f"Type \u201c{_short(text)}\u201d" + (" and press Enter" if submit else "")
            _gate("type_text", risky=risky, why=why, checks=checks, summary=summary, point=_last_point)
            if _last_point:
                _pointer(*_last_point, "type")
            if text:
                dinput.type_text(text)
            if submit:
                dinput.press("enter")
        except _Halt as h:
            return [str(h)]
        except (OSError, ValueError) as exc:
            raise ToolError(f"Typing failed: {exc}") from exc
        return _result(f"Typed {len(text)} characters" + (" and pressed Enter." if submit else "."))


def _chords(keys: str) -> list[str]:
    compact = re.sub(r"\s*\+\s*", "+", keys.strip())
    out: list[str] = []
    for c in re.split(r"[\s,;]+", compact):
        if c:
            dinput.parse_chord(c)  # validate before doing anything
            out.append(c)
    if not out:
        raise ValueError("No keys given")
    if len(out) > 20:
        raise ValueError("At most 20 chords per call")
    return out


@server.tool(structured_output=False)
def press_keys(keys: str, risky: bool = False, why: str = "") -> list[Any]:
    """Press a key or chord, e.g. "enter", "ctrl+s", "alt+tab", "ctrl+shift+t". Several chords may be
    separated by spaces or commas and are pressed in order ("ctrl+a delete"). Set risky=True with a
    reason for anything that closes, deletes, sends or cannot be undone."""
    with _lock:
        try:
            chords = _chords(keys)
            target = _window_target()
            _gate("press_keys", risky=risky, why=why, checks=[("press_keys", " ".join(chords), target)],
                  summary=f"Press {' '.join(chords)}", point=_last_point)
            if _last_point:
                _pointer(*_last_point, "type")
            for c in chords:
                dinput.press(c)
                _sleep(0.05)
        except _Halt as h:
            return [str(h)]
        except (OSError, ValueError) as exc:
            raise ToolError(f"Key press failed: {exc}") from exc
        return _result(f"Pressed {' '.join(chords)}.")


@server.tool(structured_output=False)
def scroll(x: float, y: float, direction: Literal["up", "down", "left", "right"], amount: int = 3) -> list[Any]:
    """Scroll with the mouse wheel over (x, y) in screenshot pixels. `amount` is in wheel notches (1-20)."""
    global _last_point
    amount = min(max(int(amount), 1), 20)
    with _lock:
        try:
            rx, ry = _real(x, y)
            _gate("scroll", risky=False, why="", checks=[], summary=f"Scroll {direction}", point=(rx, ry))
            _pointer(rx, ry, "scroll")
            dx = amount if direction == "right" else -amount if direction == "left" else 0
            dy = amount if direction == "down" else -amount if direction == "up" else 0
            dinput.scroll(rx, ry, dx=dx, dy=dy)
            _last_point = (rx, ry)
        except _Halt as h:
            return [str(h)]
        except (OSError, ValueError) as exc:
            raise ToolError(f"Scroll failed: {exc}") from exc
        return _result(f"Scrolled {direction} {amount}.")


@server.tool(structured_output=False)
def open_app(target: str, risky: bool = False) -> list[Any]:
    """Open an app by name ("notepad", "chrome", "spotify"), a file or folder path, or a website URL.
    Set risky=True if opening it installs or changes something."""
    with _lock:
        try:
            _gate("open_app", risky=risky, why="", checks=[("open_app", "", target)],
                  summary=f"Open {_short(target)}", point=None)
            done = windows.open_target(target)
            _sleep(1.0)  # give the window a moment to appear before settling
        except _Halt as h:
            return [str(h)]
        except (OSError, ValueError) as exc:
            raise ToolError(f"Could not open {target!r}: {exc}") from exc
        return _result(done + ".")


@server.tool(structured_output=False)
def wait(seconds: float) -> list[Any]:
    """Wait up to 10 seconds (for a page or app to load), then return a fresh screenshot."""
    seconds = min(max(float(seconds), 0.0), 10.0)
    end = time.monotonic() + seconds
    while True:
        if _app().call("status", {}).get("stop"):
            return ["Stopped by the user"]
        left = end - time.monotonic()
        if left <= 0:
            break
        _sleep(min(0.5, left))
    with _lock:
        return [_image(_capture())]


@server.tool(structured_output=False)
def point_at(x: float, y: float, label: str = "") -> str:
    """Show the user something: move the on-screen ClaudeDive pointer to (x, y) without clicking,
    optionally with a short label. Use this for "show me where ..." requests."""
    with _lock:
        rx, ry = _real(x, y)
        _pointer(rx, ry, "move")
        if label.strip():
            _app().call("annotate", {"shape": "label", "x": rx, "y": ry, "w": 0, "h": 0,
                                     "x2": 0, "y2": 0, "text": label.strip()})
    return f"Pointing at ({x:g}, {y:g})" + (f" with label \u201c{label.strip()}\u201d." if label.strip() else ".")


@server.tool(structured_output=False)
def annotate(shape: Literal["circle", "box", "arrow", "label"], x: float, y: float, w: float = 0,
             h: float = 0, x2: float = 0, y2: float = 0, text: str = "") -> str:
    """Draw on the screen overlay to point things out (screenshot pixels): a circle centred on
    (x, y) with diameter max(w, h), a box with its top-left at (x, y) and size w x h, an arrow from
    (x, y) pointing at (x2, y2), or a text label at (x, y)."""
    with _lock:
        shot = _shot_for_coords()
        rx, ry = _real(x, y)
        rx2, ry2 = screen.to_real(x2, y2, shot) if shape == "arrow" else (0, 0)
        payload = {"shape": shape, "x": rx, "y": ry, "w": round(max(w, 0) * shot.scale),
                   "h": round(max(h, 0) * shot.scale), "x2": rx2, "y2": ry2, "text": text}
        reply = _app().call("annotate", payload)
    return f"Drew a {shape} (id {reply.get('id', 0)})."


@server.tool(structured_output=False)
def clear_annotations() -> str:
    """Remove every circle, box, arrow and label from the screen overlay."""
    _app().call("clear", {})
    return "Cleared the annotations."


@server.tool(structured_output=False)
def say(text: str) -> str:
    """Show a short caption on screen to tell the user what you are doing or what you found."""
    _app().call("caption", {"text": text})
    return "Shown to the user."


def main() -> None:
    """Run the stdio MCP server."""
    dinput.ensure_dpi_aware()
    server.run("stdio")


if __name__ == "__main__":
    main()
