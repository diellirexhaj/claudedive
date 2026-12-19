"""Global hotkey, double-Esc and "is the user using the PC right now?".

* `GlobalHotkey` registers settings.hotkey with RegisterHotKey and listens for
  WM_HOTKEY through a Qt native event filter.
* `InputWatcher` installs read-only low-level mouse/keyboard hooks on its own
  thread. Hooks always call CallNextHookEx, never block, never record which
  keys were pressed (only "Esc down" and "some real input happened now").
  Events injected by ClaudeDive itself carry
  `claudedive.desktop.input.INJECT_TAG` in dwExtraInfo and are ignored, so the
  agent's own clicks don't look like the user taking over.
* `user_active()` is True until 1.5 s after the last real user input.
"""
from __future__ import annotations

import ctypes
import sys
import threading
import time
from ctypes import wintypes

from PySide6.QtCore import QAbstractNativeEventFilter, QObject, QCoreApplication, Signal

IS_WIN = sys.platform == "win32"
IDLE_SECONDS = 0.5
DOUBLE_ESC_WINDOW = 1.0

WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
WM_KEYDOWN, WM_SYSKEYDOWN = 0x0100, 0x0104
WM_MOUSEMOVE = 0x0200
WH_KEYBOARD_LL, WH_MOUSE_LL = 13, 14
LLKHF_INJECTED = 0x10
LLMHF_INJECTED = 0x01
VK_ESCAPE = 0x1B
MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, MOD_NOREPEAT = 0x1, 0x2, 0x4, 0x8, 0x4000

_VK_NAMES = {
    "space": 0x20, "enter": 0x0D, "return": 0x0D, "tab": 0x09, "esc": 0x1B, "escape": 0x1B,
    "backspace": 0x08, "insert": 0x2D, "delete": 0x2E, "home": 0x24, "end": 0x23,
    "pageup": 0x21, "pagedown": 0x22, "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "pause": 0x13, "capslock": 0x14, "scrolllock": 0x91, "printscreen": 0x2C,
    "`": 0xC0, "backquote": 0xC0, "-": 0xBD, "=": 0xBB, "[": 0xDB, "]": 0xDD, ";": 0xBA,
    "'": 0xDE, ",": 0xBC, ".": 0xBE, "/": 0xBF, "\\": 0xDC,
}
_MODS = {"ctrl": MOD_CONTROL, "control": MOD_CONTROL, "shift": MOD_SHIFT, "alt": MOD_ALT,
         "win": MOD_WIN, "super": MOD_WIN, "meta": MOD_WIN}


def parse_hotkey(text: str) -> tuple[int, int]:
    """'ctrl+shift+space' -> (MOD_CONTROL|MOD_SHIFT, VK_SPACE). Raises ValueError."""
    mods, vk = 0, 0
    for part in (text or "").lower().replace(" ", "").split("+"):
        if not part:
            continue
        if part in _MODS:
            mods |= _MODS[part]
        elif part in _VK_NAMES:
            vk = _VK_NAMES[part]
        elif len(part) == 1 and part.isalnum():
            vk = ord(part.upper())
        elif part.startswith("f") and part[1:].isdigit() and 1 <= int(part[1:]) <= 24:
            vk = 0x70 + int(part[1:]) - 1
        else:
            raise ValueError(f"unknown key {part!r} in hotkey {text!r}")
    if not vk:
        raise ValueError(f"hotkey {text!r} has no main key")
    return mods, vk


# ---------------------------------------------------------------- Win32 types
if IS_WIN:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    LRESULT = ctypes.c_ssize_t
    HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)

    class KBDLLHOOKSTRUCT(ctypes.Structure):
        _fields_ = [("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD),
                    ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                    ("dwExtraInfo", ctypes.c_size_t)]

    class MSLLHOOKSTRUCT(ctypes.Structure):
        _fields_ = [("pt", wintypes.POINT), ("mouseData", wintypes.DWORD),
                    ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                    ("dwExtraInfo", ctypes.c_size_t)]

    user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
    user32.SetWindowsHookExW.restype = wintypes.HHOOK
    user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
    user32.CallNextHookEx.restype = LRESULT
    user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
    user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
    user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
    user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wintypes.HMODULE
    kernel32.GetCurrentThreadId.restype = wintypes.DWORD

    class LASTINPUTINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


def _inject_tag():
    try:
        from claudedive.desktop.input import INJECT_TAG  # set by the input engineer
        return int(INJECT_TAG)
    except Exception:
        return None


# ---------------------------------------------------------------- global hotkey
class GlobalHotkey(QObject, QAbstractNativeEventFilter):
    """RegisterHotKey on the GUI thread; emits `activated` on WM_HOTKEY."""

    activated = Signal()
    HOTKEY_ID = 0xCD01

    def __init__(self, parent=None):
        QObject.__init__(self, parent)
        QAbstractNativeEventFilter.__init__(self)
        self._registered = False
        self._installed = False
        self.text = ""

    def register(self, text: str) -> bool:
        self.unregister()
        self.text = text
        if not IS_WIN:
            return False
        try:
            mods, vk = parse_hotkey(text)
        except ValueError:
            return False
        if not self._installed:
            app = QCoreApplication.instance()
            if app is not None:
                app.installNativeEventFilter(self)
                self._installed = True
        self._registered = bool(user32.RegisterHotKey(None, self.HOTKEY_ID, mods | MOD_NOREPEAT, vk))
        return self._registered

    def unregister(self) -> None:
        if IS_WIN and self._registered:
            user32.UnregisterHotKey(None, self.HOTKEY_ID)
        self._registered = False

    @property
    def registered(self) -> bool:
        return self._registered

    def close(self) -> None:
        self.unregister()
        if self._installed:
            app = QCoreApplication.instance()
            if app is not None:
                app.removeNativeEventFilter(self)
            self._installed = False

    def nativeEventFilter(self, eventType, message):
        try:
            if IS_WIN and self._registered and bytes(eventType) == b"windows_generic_MSG":
                msg = wintypes.MSG.from_address(int(message))
                if msg.message == WM_HOTKEY and msg.wParam == self.HOTKEY_ID:
                    self.activated.emit()
                    return True, 0
        except Exception:
            pass
        return False, 0


# ---------------------------------------------------------------- input watcher
class InputWatcher(QObject):
    """Low-level hooks on a private thread. Emits double_esc; answers user_active()."""

    double_esc = Signal()
    esc_pressed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._last_real = 0.0
        self._last_esc = 0.0
        self._tag = _inject_tag()
        self._thread: threading.Thread | None = None
        self._thread_id = 0
        self._hooks_ok = False
        self._last_pt: tuple[int, int] | None = None
        self._kb_proc = None
        self._ms_proc = None

    # -- public
    def start(self) -> None:
        if not IS_WIN or self._thread is not None:
            return
        ready = threading.Event()
        self._thread = threading.Thread(target=self._run, args=(ready,), name="claudedive-hooks", daemon=True)
        self._thread.start()
        ready.wait(2.0)

    def stop(self) -> None:
        if IS_WIN and self._thread_id:
            user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        if self._thread is not None:
            self._thread.join(1.5)
        self._thread = None
        self._thread_id = 0

    @property
    def hooks_ok(self) -> bool:
        return self._hooks_ok

    def user_active(self) -> bool:
        if self._hooks_ok:
            return time.monotonic() - self._last_real < IDLE_SECONDS
        return _idle_seconds_fallback() < IDLE_SECONDS

    def note_real_input(self) -> None:
        """For tests / non-Windows: pretend the user just did something."""
        self._last_real = time.monotonic()

    # -- hook thread
    def _is_agent(self, flags_injected: bool, extra: int) -> bool:
        return self._tag is not None and extra == self._tag

    def _run(self, ready: threading.Event) -> None:
        self._thread_id = kernel32.GetCurrentThreadId()
        hmod = kernel32.GetModuleHandleW(None)

        def kb_proc(n_code, w_param, l_param):
            try:
                if n_code == 0:
                    k = KBDLLHOOKSTRUCT.from_address(l_param)
                    if not self._is_agent(bool(k.flags & LLKHF_INJECTED), int(k.dwExtraInfo)):
                        now = time.monotonic()
                        self._last_real = now
                        if k.vkCode == VK_ESCAPE and w_param in (WM_KEYDOWN, WM_SYSKEYDOWN):
                            self.esc_pressed.emit()
                            if now - self._last_esc <= DOUBLE_ESC_WINDOW:
                                self._last_esc = 0.0
                                self.double_esc.emit()
                            else:
                                self._last_esc = now
            except Exception:
                pass
            return user32.CallNextHookEx(None, n_code, w_param, l_param)

        def ms_proc(n_code, w_param, l_param):
            try:
                if n_code == 0:
                    m = MSLLHOOKSTRUCT.from_address(l_param)
                    if not self._is_agent(bool(m.flags & LLMHF_INJECTED), int(m.dwExtraInfo)):
                        if w_param == WM_MOUSEMOVE:
                            pt = (m.pt.x, m.pt.y)
                            last = self._last_pt
                            self._last_pt = pt
                            # ignore 1-2 px jitter
                            if last is None or abs(pt[0] - last[0]) + abs(pt[1] - last[1]) > 2:
                                self._last_real = time.monotonic()
                        else:
                            self._last_real = time.monotonic()
            except Exception:
                pass
            return user32.CallNextHookEx(None, n_code, w_param, l_param)

        self._kb_proc = HOOKPROC(kb_proc)
        self._ms_proc = HOOKPROC(ms_proc)
        hk = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._kb_proc, hmod, 0)
        hm = user32.SetWindowsHookExW(WH_MOUSE_LL, self._ms_proc, hmod, 0)
        self._hooks_ok = bool(hk and hm)
        ready.set()
        msg = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                pass
        finally:
            if hk:
                user32.UnhookWindowsHookEx(hk)
            if hm:
                user32.UnhookWindowsHookEx(hm)
            self._hooks_ok = False


def _idle_seconds_fallback() -> float:
    """GetLastInputInfo (cannot tell agent input from user input; used only if hooks fail)."""
    if not IS_WIN:
        return 1e9
    lii = LASTINPUTINFO()
    lii.cbSize = ctypes.sizeof(LASTINPUTINFO)
    if not user32.GetLastInputInfo(ctypes.byref(lii)):
        return 1e9
    return max(0.0, (kernel32.GetTickCount() - lii.dwTime) / 1000.0)


_watcher: InputWatcher | None = None


def set_watcher(w: InputWatcher | None) -> None:
    global _watcher
    _watcher = w


def user_active() -> bool:
    """True until 1.5 s after the last real (non-agent) user input."""
    return _watcher.user_active() if _watcher is not None else False
