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
from .desktop import screen, shell, uia, windows

SERVER_NAME = "claudedive"

INSTRUCTIONS = (
    "ClaudeDive controls the user's Windows desktop while they watch. Prefer run_command and "
    "open_app for files, folders, settings and launching things; use read_window to get the real "
    "controls of an app before clicking; use screenshot when you need to see. "
    "All x/y coordinates are pixels of the latest screenshot you received. Acting tools return a "
    "fresh screenshot or name the focused window; check that before the next step. Set risky=True (and say why) for anything "
    "that sends, posts, buys, pays, deletes, installs, uninstalls, signs in, changes settings or "
    "cannot be undone. Never type passwords, card numbers, one-time codes or other secrets: ask "
    "the user to type them. If a tool says the user stopped or declined, stop and explain."
)

USER_IDLE_MAX_WAIT = 30.0
SETTLE_MAX = 0.7
SETTLE_POLL = 0.1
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


def _focus_note() -> str:
    w = windows.active_window()
    title = _short(w.get("title", "") or "(no title)", 70)
    return f" Focused window: {title} [{w.get('exe', '')}]."


def _result(text: str) -> list[Any]:
    _settle()
    return [text + _focus_note(), _image(_capture())]


def _text_result(text: str, pause: float = 0.25) -> list[Any]:
    """For steps whose effect the focused-window note is enough to check: no
    screenshot, so the next step starts sooner."""
    _sleep(pause)
    return [text + _focus_note() + " (No screenshot: call screenshot or read_window if you need to see.)"]


def _to_shot(rx: int, ry: int) -> tuple[int, int]:
    """Real screen pixels -> pixels of the latest screenshot."""
    shot = _shot_for_coords()
    return round((rx - shot.left) / shot.scale), round((ry - shot.top) / shot.scale)


def _wrong_window(expected: str) -> str | None:
    """A message when `expected` is given and is not the focused window."""
    if not expected.strip() or windows.matches_active(expected):
        return None
    w = windows.active_window()
    return (f"Nothing was typed: the focused window is {w.get('title', '')!r} [{w.get('exe', '')}], "
            f"not {expected!r}. Use focus_window or click the right field first.")


# ------------------------------------------------------------------ the sequence

class _Halt(Exception):
    """Ends an acting tool early with a message for the model."""


def _gate(action: str, *, risky: bool, why: str, checks: list[tuple[str, str, str]],
          summary: str, point: tuple[int, int] | None, uses_input: bool = True) -> None:
    """Steps 1 and 2: stop flag, user activity, safety confirmation."""
    app = _app()
    status = app.call("status", {})
    if status.get("stop"):
        raise _Halt("Stopped by the user")
    # Only steps that move the mouse or type have to wait for the user's hands.
    if uses_input and status.get("user_active"):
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
def type_text(text: str, submit: bool = False, window: str = "", risky: bool = False,
              why: str = "") -> list[Any]:
    """Type text into the focused field (click the field first). Set submit=True to press Enter after.
    Always pass `window`: part of the title or exe name of the window you mean to type into
    (for example "chrome" or "Notepad"). If another window has the focus, nothing is typed.
    RULE: never type passwords, PINs, card numbers, one-time codes, recovery codes or any other secret,
    even if asked; tell the user to type those themselves. Set risky=True with a reason when the text
    sends, posts, pays or deletes something."""
    if not text and not submit:
        raise ToolError("Nothing to type")
    with _lock:
        try:
            wrong = _wrong_window(window)
            if wrong:
                return [wrong]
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
        done = f"Typed {len(text)} characters" + (" and pressed Enter." if submit else ".")
        return _result(done) if submit else _text_result(done)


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
def press_keys(keys: str, window: str = "", risky: bool = False, why: str = "") -> list[Any]:
    """Press a key or chord, e.g. "enter", "ctrl+s", "alt+tab", "ctrl+shift+t". Several chords may be
    separated by spaces or commas and are pressed in order ("ctrl+a delete"). Pass `window` (part of
    the title or exe name) when the keys are meant for one window: if another window has the focus,
    nothing is pressed. Set risky=True with a
    reason for anything that closes, deletes, sends or cannot be undone."""
    with _lock:
        try:
            chords = _chords(keys)
            wrong = _wrong_window(window)
            if wrong:
                return [wrong]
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
                  summary=f"Open {_short(target)}", point=None, uses_input=False)
            done = windows.open_target(target)
        except _Halt as h:
            return [str(h)]
        except (OSError, ValueError) as exc:
            raise ToolError(f"Could not open {target!r}: {exc}") from exc
        _sleep(0.6)  # give the window a moment to appear before settling
        return _result(done + ".")


@server.tool(structured_output=False)
def run_command(command: str, risky: bool = False, why: str = "") -> str:
    """Run one PowerShell command on the user's PC and return its text output (no screenshot).
    This is the fastest and most reliable way to work with files, folders, processes, settings and
    system information, and to start programs: prefer it over clicking through the desktop.
    Examples: `Get-ChildItem $HOME\\Downloads | Sort-Object LastWriteTime -Descending | Select-Object
    -First 10 Name`, `Start-Process chrome 'https://example.com'`, `explorer $HOME\\Documents`,
    `Get-Process | Sort-Object CPU -Descending | Select-Object -First 5`. The command runs in the
    user's home folder with no window and a time limit; do not start interactive programs that wait
    for input. Set risky=True and explain in `why` for anything that deletes, overwrites, moves,
    installs, uninstalls, stops, sends, changes settings or cannot be undone. Never read or print
    passwords, keys, tokens or browser profiles."""
    command = (command or "").strip()
    if not command:
        raise ToolError("No command given")
    with _lock:
        try:
            _gate("run_command", risky=risky, why=why, checks=[("run_command", command, "")],
                  summary=f"Run command: {_short(command, 110)}", point=None, uses_input=False)
            code, out = shell.run(command, timeout=_settings().command_timeout)
        except _Halt as h:
            return str(h)
        except (OSError, ValueError) as exc:
            raise ToolError(f"Command failed to start: {exc}") from exc
    return f"Exit code {code}.\n{out}"


@server.tool(structured_output=False)
def list_windows() -> str:
    """List the open windows (title, program, which one has the focus, minimized or not), front to
    back. Use it to find out what is open without a screenshot."""
    wins = windows.list_windows()
    if not wins:
        return "No open windows found."
    lines = []
    for w in wins:
        flags = ("  [focused]" if w["active"] else "") + ("  [minimized]" if w["minimized"] else "")
        lines.append(f"- {_short(w['title'], 90)}  ({w['exe']}){flags}")
    return "\n".join(lines)


@server.tool(structured_output=False)
def focus_window(window: str) -> list[Any]:
    """Bring a window to the front by part of its title or its program name ("chrome", "Notepad",
    "Spotify"). Restores it if minimized. Returns a fresh screenshot."""
    with _lock:
        try:
            _gate("focus_window", risky=False, why="", checks=[], summary=f"Switch to {_short(window)}",
                  point=None, uses_input=False)
            w = windows.focus_window(window)
        except _Halt as h:
            return [str(h)]
        except LookupError as exc:
            return [f"{exc}. Use list_windows to see what is open, or open_app to start it."]
        except OSError as exc:
            raise ToolError(f"Could not switch window: {exc}") from exc
        return _text_result(f"Switched to {_short(w['title'], 70)}.", pause=0.3)


@server.tool(structured_output=False)
def read_window(find: str = "", include_text: bool = False) -> str:
    """List the real controls of the focused window (buttons, fields, tabs, links, menu items, list
    items) with their names and the exact (x, y) to click, in screenshot pixels. Far more reliable
    than guessing positions from a picture; works in most apps and in browsers. `find` keeps only
    controls whose name contains that text. Set include_text=True to also list plain text. If it
    returns nothing useful (games, canvases, some custom apps), fall back to screenshot."""
    with _lock:
        _capture()  # coordinates below are for this screenshot
        try:
            window, items = uia.elements(include_text=include_text, name_filter=find)
        except RuntimeError as exc:
            return f"{exc}. Use screenshot instead."
        if not items:
            return (f"No named controls found in {window['title']!r}"
                    + (f" matching {find!r}" if find else "") + ". Use screenshot instead.")
        lines = [f"Window: {_short(window['title'], 90)}"]
        for it in items:
            x, y = _to_shot(it["x"], it["y"])
            line = f"- {it['role']} {it['name']!r} at ({x}, {y})"
            if it.get("value"):
                line += f" value {it['value']!r}"
            lines.append(line)
        return "\n".join(lines)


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
