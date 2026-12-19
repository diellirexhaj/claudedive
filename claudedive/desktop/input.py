"""Mouse and keyboard through Win32 ``SendInput``.

All coordinates are real screen pixels (virtual-desktop coordinates). The
process is made per-monitor DPI aware on first use so these match what the
screen capture sees.

Every injected event carries ``INJECT_TAG`` in ``dwExtraInfo`` so the app's
low-level hooks can tell the agent's input from the user's.

After a click, drag or scroll the user's own pointer position is restored, so
the user keeps their mouse.

Test seam: everything that touches the OS goes through the module-level
functions ``_send``, ``_get_cursor_pos``, ``_virtual_screen``, ``_scan_code``
and ``_sleep``; tests monkeypatch them and never move the real mouse.
"""

from __future__ import annotations

import ctypes
import sys
import time
from ctypes import wintypes

INJECT_TAG = 0x434C4456  # "CLDV": dwExtraInfo on every event ClaudeDive injects

# ------------------------------------------------------------------ Win32 types

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x1000
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

WHEEL_DELTA = 120

ULONG_PTR = ctypes.c_size_t


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


# ------------------------------------------------------------------ key names

VK: dict[str, int] = {
    "backspace": 0x08, "tab": 0x09, "enter": 0x0D, "shift": 0x10, "ctrl": 0x11, "alt": 0x12,
    "pause": 0x13, "capslock": 0x14, "escape": 0x1B, "space": 0x20, "pageup": 0x21,
    "pagedown": 0x22, "end": 0x23, "home": 0x24, "left": 0x25, "up": 0x26, "right": 0x27,
    "down": 0x28, "printscreen": 0x2C, "insert": 0x2D, "delete": 0x2E, "win": 0x5B,
    "apps": 0x5D, "menu": 0x5D, "numlock": 0x90, "scrolllock": 0x91,
    "volumemute": 0xAD, "volumedown": 0xAE, "volumeup": 0xAF,
    "medianext": 0xB0, "mediaprev": 0xB1, "mediastop": 0xB2, "playpause": 0xB3,
    ";": 0xBA, "=": 0xBB, ",": 0xBC, "-": 0xBD, ".": 0xBE, "/": 0xBF, "`": 0xC0,
    "[": 0xDB, "\\": 0xDC, "]": 0xDD, "'": 0xDE,
    "plus": 0xBB, "minus": 0xBD, "comma": 0xBC, "period": 0xBE,
}
VK.update({chr(c): c for c in range(ord("0"), ord("9") + 1)})
VK.update({chr(c).lower(): c for c in range(ord("A"), ord("Z") + 1)})
VK.update({f"f{i}": 0x6F + i for i in range(1, 25)})
VK.update({f"num{i}": 0x60 + i for i in range(10)})

_ALIASES = {
    "control": "ctrl", "ctl": "ctrl", "windows": "win", "super": "win", "meta": "win",
    "cmd": "win", "command": "win", "lwin": "win", "option": "alt",
    "esc": "escape", "return": "enter", "del": "delete", "ins": "insert",
    "pgup": "pageup", "pgdn": "pagedown", "page_up": "pageup", "page_down": "pagedown",
    "arrowleft": "left", "arrowright": "right", "arrowup": "up", "arrowdown": "down",
    "bksp": "backspace", "back": "backspace", "spacebar": "space", "prtsc": "printscreen",
    "context": "apps",
}

_EXTENDED = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2C, 0x2D, 0x2E, 0x5B, 0x5D, 0x90,
             0xAD, 0xAE, 0xAF, 0xB0, 0xB1, 0xB2, 0xB3}
_MODIFIERS = {"ctrl", "alt", "shift", "win"}

TYPE_DELAY = 0.008   # seconds between typed characters
STEP_DELAY = 0.03    # seconds between low-level mouse steps

_IS_WINDOWS = sys.platform == "win32"


# ------------------------------------------------------------------ OS seam

def _user32():
    if not _IS_WINDOWS:
        raise RuntimeError("ClaudeDive input only works on Windows")
    return ctypes.WinDLL("user32", use_last_error=True)


_dpi_done = False


def ensure_dpi_aware() -> None:
    """Make the process per-monitor DPI aware (once). Safe to call repeatedly."""
    global _dpi_done
    if _dpi_done or not _IS_WINDOWS:
        return
    _dpi_done = True
    try:
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        fn = u32.SetProcessDpiAwarenessContext
        fn.argtypes = [ctypes.c_void_p]
        fn.restype = wintypes.BOOL
        if fn(ctypes.c_void_p(-4)):  # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
            return
    except (OSError, AttributeError):
        pass
    try:
        if ctypes.WinDLL("shcore").SetProcessDpiAwareness(2) == 0:  # PROCESS_PER_MONITOR_DPI_AWARE
            return
    except (OSError, AttributeError):
        pass
    try:
        ctypes.WinDLL("user32").SetProcessDPIAware()
    except (OSError, AttributeError):
        pass


def _send(inputs: list[INPUT]) -> None:
    """Inject events. The only place that calls SendInput."""
    if not inputs:
        return
    u32 = _user32()
    arr = (INPUT * len(inputs))(*inputs)
    sent = u32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))
    if sent != len(inputs):
        err = ctypes.get_last_error()
        raise OSError(f"SendInput injected {sent} of {len(inputs)} events (error {err}); "
                      "the target window may be running as administrator")


def _get_cursor_pos() -> tuple[int, int]:
    pt = wintypes.POINT()
    if not _user32().GetCursorPos(ctypes.byref(pt)):
        return (0, 0)
    return (pt.x, pt.y)


def _virtual_screen() -> tuple[int, int, int, int]:
    """(left, top, width, height) of the whole virtual desktop."""
    gsm = _user32().GetSystemMetrics
    return (gsm(76), gsm(77), max(gsm(78), 1), max(gsm(79), 1))


def _scan_code(vk: int) -> int:
    try:
        return int(_user32().MapVirtualKeyW(vk, 0)) & 0xFF
    except (OSError, RuntimeError):
        return 0


def _sleep(seconds: float) -> None:
    time.sleep(seconds)


# ------------------------------------------------------------------ builders

def _mouse(flags: int, dx: int = 0, dy: int = 0, data: int = 0) -> INPUT:
    inp = INPUT(type=INPUT_MOUSE)
    inp.mi = MOUSEINPUT(dx, dy, ctypes.c_uint32(data).value, flags, 0, INJECT_TAG)
    return inp


def _key(vk: int, up: bool = False) -> INPUT:
    flags = KEYEVENTF_KEYUP if up else 0
    if vk in _EXTENDED:
        flags |= KEYEVENTF_EXTENDEDKEY
    inp = INPUT(type=INPUT_KEYBOARD)
    inp.ki = KEYBDINPUT(vk, _scan_code(vk), flags, 0, INJECT_TAG)
    return inp


def _unicode(unit: int, up: bool = False) -> INPUT:
    inp = INPUT(type=INPUT_KEYBOARD)
    inp.ki = KEYBDINPUT(0, unit, KEYEVENTF_UNICODE | (KEYEVENTF_KEYUP if up else 0), 0, INJECT_TAG)
    return inp


def _abs_move(x: int, y: int) -> INPUT:
    left, top, w, h = _virtual_screen()
    nx = round((x - left) * 65535 / max(w - 1, 1))
    ny = round((y - top) * 65535 / max(h - 1, 1))
    nx = min(max(nx, 0), 65535)
    ny = min(max(ny, 0), 65535)
    return _mouse(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, nx, ny)


_BUTTONS = {
    "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
    "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
    "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
}


def _button(button: str) -> tuple[int, int]:
    try:
        return _BUTTONS[button.lower()]
    except KeyError:
        raise ValueError(f"Unknown mouse button {button!r}; use left, right or middle") from None


def _restore(pos: tuple[int, int]) -> None:
    _send([_abs_move(*pos)])


# ------------------------------------------------------------------ public API

def move(x: int, y: int) -> None:
    ensure_dpi_aware()
    _send([_abs_move(int(x), int(y))])


def click(x: int, y: int, button: str = "left", count: int = 1) -> None:
    ensure_dpi_aware()
    down, up = _button(button)
    count = min(max(int(count), 1), 3)
    home = _get_cursor_pos()
    _send([_abs_move(int(x), int(y))])
    _sleep(STEP_DELAY)
    events: list[INPUT] = []
    for _ in range(count):
        events += [_mouse(down), _mouse(up)]
    _send(events)
    _sleep(STEP_DELAY)
    _restore(home)


def drag(x1: int, y1: int, x2: int, y2: int) -> None:
    ensure_dpi_aware()
    home = _get_cursor_pos()
    down, up = _BUTTONS["left"]
    _send([_abs_move(int(x1), int(y1))])
    _sleep(STEP_DELAY)
    _send([_mouse(down)])
    _sleep(0.08)
    steps = 12
    try:
        for i in range(1, steps + 1):
            t = i / steps
            _send([_abs_move(round(x1 + (x2 - x1) * t), round(y1 + (y2 - y1) * t))])
            _sleep(0.015)
        _sleep(0.08)
    finally:
        _send([_mouse(up)])
    _sleep(STEP_DELAY)
    _restore(home)


def scroll(x: int, y: int, dx: int = 0, dy: int = 0) -> None:
    """Scroll at (x, y). ``dy>0`` scrolls down, ``dx>0`` right; units are wheel notches."""
    ensure_dpi_aware()
    home = _get_cursor_pos()
    _send([_abs_move(int(x), int(y))])
    _sleep(STEP_DELAY)
    for _ in range(abs(int(dy))):
        _send([_mouse(MOUSEEVENTF_WHEEL, data=-WHEEL_DELTA if dy > 0 else WHEEL_DELTA)])
        _sleep(0.02)
    for _ in range(abs(int(dx))):
        _send([_mouse(MOUSEEVENTF_HWHEEL, data=WHEEL_DELTA if dx > 0 else -WHEEL_DELTA)])
        _sleep(0.02)
    _sleep(STEP_DELAY)
    _restore(home)


def type_text(text: str) -> None:
    """Type unicode text, paced. ``\\n`` presses Enter and ``\\t`` presses Tab."""
    ensure_dpi_aware()
    for ch in text.replace("\r\n", "\n").replace("\r", "\n"):
        if ch == "\n":
            _send([_key(VK["enter"]), _key(VK["enter"], up=True)])
        elif ch == "\t":
            _send([_key(VK["tab"]), _key(VK["tab"], up=True)])
        else:
            data = ch.encode("utf-16-le")
            units = [int.from_bytes(data[i:i + 2], "little") for i in range(0, len(data), 2)]
            _send([_unicode(u) for u in units] + [_unicode(u, up=True) for u in units])
        _sleep(TYPE_DELAY)


def parse_chord(chord: str) -> list[int]:
    """``"ctrl+shift+s"`` -> virtual-key codes, modifiers first. Raises ValueError."""
    raw = chord.strip().lower()
    if raw in ("+", "plus"):
        return [VK["plus"]]
    parts = [p.strip() for p in raw.replace(" ", "").split("+")]
    if raw.endswith("++"):
        parts = parts[:-2] + ["plus"]
    parts = [_ALIASES.get(p, p) for p in parts if p]
    if not parts:
        raise ValueError("Empty key chord")
    codes: list[int] = []
    for p in sorted(parts, key=lambda p: p not in _MODIFIERS):
        if p not in VK:
            raise ValueError(f"Unknown key {p!r} in {chord!r}")
        codes.append(VK[p])
    return codes


def press(chord: str) -> None:
    """Press a chord such as ``"ctrl+s"``, ``"enter"`` or ``"alt+tab"``."""
    ensure_dpi_aware()
    codes = parse_chord(chord)
    down = [_key(c) for c in codes]
    up = [_key(c, up=True) for c in reversed(codes)]
    try:
        _send(down)
        _sleep(0.02)
    finally:
        _send(up)
