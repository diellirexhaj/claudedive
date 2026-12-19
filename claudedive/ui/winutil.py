"""Small Win32 helpers for ClaudeDive windows (all no-ops off Windows).

* exclude_from_capture: SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE) so
  screenshots (and the model) never see ClaudeDive's own windows.
* make_click_through / make_no_activate: extended window styles.
* real_to_logical / logical_to_real: contract coordinates are REAL screen
  pixels; Qt widgets use logical (device independent) pixels.
* single_instance: named mutex.
"""
from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes

IS_WIN = sys.platform == "win32"

GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOPMOST = 0x00000008
WDA_NONE = 0x0
WDA_EXCLUDEFROMCAPTURE = 0x11
SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE, SWP_FRAMECHANGED = 0x1, 0x2, 0x10, 0x20
HWND_TOPMOST = -1
ERROR_ALREADY_EXISTS = 183

if IS_WIN:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _ptr_size = ctypes.sizeof(ctypes.c_void_p)
    if _ptr_size == 8:
        _GetWindowLong = user32.GetWindowLongPtrW
        _SetWindowLong = user32.SetWindowLongPtrW
        _GetWindowLong.restype = ctypes.c_ssize_t
        _SetWindowLong.restype = ctypes.c_ssize_t
        _SetWindowLong.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
    else:  # pragma: no cover
        _GetWindowLong = user32.GetWindowLongW
        _SetWindowLong = user32.SetWindowLongW
        _GetWindowLong.restype = ctypes.c_long
        _SetWindowLong.restype = ctypes.c_long
        _SetWindowLong.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
    _GetWindowLong.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
    user32.SetWindowDisplayAffinity.restype = wintypes.BOOL
    user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_int, ctypes.c_int, wintypes.UINT]
    user32.SetWindowPos.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
    kernel32.GetCurrentThreadId.restype = wintypes.DWORD
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CreateMutexW.restype = wintypes.HANDLE


def hwnd_of(widget) -> int:
    """Native window handle of a top-level QWidget (creates it if needed)."""
    try:
        return int(widget.winId())
    except Exception:
        return 0


def exclude_from_capture(hwnd: int) -> bool:
    """Hide the window from screenshots/screen recording (Windows 10 2004+)."""
    if not IS_WIN or not hwnd:
        return False
    ok = bool(user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE))
    if not ok:  # older builds: WDA_MONITOR (shows black instead of hiding)
        ok = bool(user32.SetWindowDisplayAffinity(hwnd, 0x1))
    return ok


def _add_exstyle(hwnd: int, bits: int, remove: int = 0) -> None:
    if not IS_WIN or not hwnd:
        return
    style = _GetWindowLong(hwnd, GWL_EXSTYLE)
    style = (style | bits) & ~remove
    _SetWindowLong(hwnd, GWL_EXSTYLE, style)
    user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                        SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_FRAMECHANGED)


def make_click_through(hwnd: int) -> None:
    """Mouse passes through; never activates; not in Alt+Tab."""
    _add_exstyle(hwnd, WS_EX_TRANSPARENT | WS_EX_LAYERED | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW)


def make_no_activate(hwnd: int) -> None:
    """Clickable, but clicking does not steal focus from the user's app."""
    _add_exstyle(hwnd, WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW)


def make_tool_window(hwnd: int) -> None:
    """Not shown in the taskbar or Alt+Tab, can still take focus."""
    _add_exstyle(hwnd, WS_EX_TOOLWINDOW, remove=WS_EX_NOACTIVATE)


def prepare(widget, click_through: bool = False, no_activate: bool = False) -> int:
    """Apply capture exclusion (+ optional styles) to a top-level widget."""
    hwnd = hwnd_of(widget)
    if click_through:
        make_click_through(hwnd)
    elif no_activate:
        make_no_activate(hwnd)
    exclude_from_capture(hwnd)
    return hwnd


def force_foreground(hwnd: int) -> None:
    """Bring our window to the front even when Windows' foreground lock objects."""
    if not IS_WIN or not hwnd:
        return
    fg = user32.GetForegroundWindow()
    if fg == hwnd:
        return
    cur = kernel32.GetCurrentThreadId()
    other = user32.GetWindowThreadProcessId(fg, None) if fg else 0
    attached = False
    if other and other != cur:
        attached = bool(user32.AttachThreadInput(cur, other, True))
    try:
        user32.SetForegroundWindow(hwnd)
    finally:
        if attached:
            user32.AttachThreadInput(cur, other, False)


# ---------------------------------------------------------------- DPI
def _screen_for_real(x: int, y: int):
    from PySide6.QtGui import QGuiApplication
    screens = QGuiApplication.screens()
    for s in screens:
        g = s.geometry()
        dpr = s.devicePixelRatio()
        # Qt places screens in logical space at their (real) native origin on Windows.
        rx, ry = g.x(), g.y()
        if rx <= x < rx + g.width() * dpr and ry <= y < ry + g.height() * dpr:
            return s
    return QGuiApplication.primaryScreen()


def real_to_logical(x: float, y: float, screen=None) -> tuple[float, float]:
    """Real screen pixels -> Qt logical coordinates (global)."""
    from PySide6.QtGui import QGuiApplication
    s = screen or QGuiApplication.primaryScreen()
    if s is None:
        return float(x), float(y)
    g = s.geometry()
    dpr = s.devicePixelRatio() or 1.0
    return g.x() + (x - g.x()) / dpr, g.y() + (y - g.y()) / dpr


def logical_to_real(x: float, y: float, screen=None) -> tuple[int, int]:
    from PySide6.QtGui import QGuiApplication
    s = screen or QGuiApplication.primaryScreen()
    if s is None:
        return int(x), int(y)
    g = s.geometry()
    dpr = s.devicePixelRatio() or 1.0
    return int(round(g.x() + (x - g.x()) * dpr)), int(round(g.y() + (y - g.y()) * dpr))


# ---------------------------------------------------------------- single instance
_mutex_handle = None


def single_instance(name: str = "Local\\ClaudeDive.SingleInstance") -> bool:
    """True if this is the first instance. Keeps the mutex for the process lifetime."""
    global _mutex_handle
    if not IS_WIN:
        return True
    _mutex_handle = kernel32.CreateMutexW(None, False, name)
    return ctypes.get_last_error() != ERROR_ALREADY_EXISTS
