"""Active-window info and opening apps, files and URLs through the shell."""

from __future__ import annotations

import ctypes
import os
import re
import shutil
import sys
from ctypes import wintypes
from pathlib import Path

_IS_WINDOWS = sys.platform == "win32"
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

_URL = re.compile(r"^(https?://|mailto:)", re.I)
_BARE_DOMAIN = re.compile(r"^(www\.)?[a-z0-9-]+(\.[a-z0-9-]+)*\.[a-z]{2,}(:\d+)?(/\S*)?$", re.I)
_BLOCKED_SCHEMES = re.compile(r"^(javascript|data|vbscript|file|ms-msdt|search-ms|ms-officecmd):", re.I)


def active_window() -> dict:
    """``{"title": str, "exe": str}`` of the foreground window (empty strings if unknown)."""
    if not _IS_WINDOWS:
        return {"title": "", "exe": ""}
    try:
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        u32.GetForegroundWindow.restype = wintypes.HWND
        hwnd = u32.GetForegroundWindow()
        if not hwnd:
            return {"title": "", "exe": ""}
        n = u32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(max(n + 1, 1))
        u32.GetWindowTextW(hwnd, buf, len(buf))
        title = buf.value
        pid = wintypes.DWORD()
        u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        exe = ""
        k32.OpenProcess.restype = wintypes.HANDLE
        h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if h:
            try:
                size = wintypes.DWORD(1024)
                path = ctypes.create_unicode_buffer(size.value)
                if k32.QueryFullProcessImageNameW(h, 0, path, ctypes.byref(size)):
                    exe = os.path.basename(path.value)
            finally:
                k32.CloseHandle(h)
        return {"title": title, "exe": exe}
    except OSError:
        return {"title": "", "exe": ""}


def _start(target: str) -> None:
    os.startfile(target)  # type: ignore[attr-defined]  # ShellExecute "open"


def _start_menu_shortcut(name: str) -> Path | None:
    """Find a Start-menu shortcut whose name matches ``name`` (case-insensitive)."""
    roots = []
    for env in ("PROGRAMDATA", "APPDATA"):
        base = os.environ.get(env)
        if base:
            roots.append(Path(base) / "Microsoft" / "Windows" / "Start Menu" / "Programs")
    want = name.lower().removesuffix(".lnk")
    partial: Path | None = None
    for root in roots:
        if not root.is_dir():
            continue
        for lnk in root.rglob("*.lnk"):
            stem = lnk.stem.lower()
            if stem == want:
                return lnk
            if partial is None and stem.startswith(want):
                partial = lnk
    return partial


def open_target(target: str) -> str:
    """Open an app name, a path or a URL via the shell. Returns what was done."""
    t = (target or "").strip().strip('"').strip()
    if not t:
        raise ValueError("Nothing to open")
    if _BLOCKED_SCHEMES.match(t):
        raise ValueError("That kind of link is not allowed")
    if _URL.match(t):
        _start(t)
        return f"Opened {t}"
    expanded = os.path.expandvars(os.path.expanduser(t))
    if os.path.exists(expanded):
        _start(expanded)
        return f"Opened {expanded}"
    if _BARE_DOMAIN.match(t) and " " not in t:
        url = "https://" + t
        _start(url)
        return f"Opened {url}"
    if re.match(r"^[a-z][a-z0-9+.-]*:", t, re.I) and not re.match(r"^[a-z]:[\\/]", t, re.I):
        _start(t)  # protocol handler such as ms-settings: or spotify:
        return f"Opened {t}"
    exe = shutil.which(t)
    if exe:
        _start(exe)
        return f"Started {os.path.basename(exe)}"
    lnk = _start_menu_shortcut(t)
    if lnk is not None:
        _start(str(lnk))
        return f"Started {lnk.stem}"
    try:
        _start(t)  # App Paths registrations, e.g. "chrome", "excel"
    except OSError as exc:
        raise FileNotFoundError(f"Could not find an app, file or website called {t!r}") from exc
    return f"Started {t}"


# ------------------------------------------------------------------ window list / focus

def _exe_of(hwnd: int) -> str:
    u32 = ctypes.WinDLL("user32", use_last_error=True)
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    pid = wintypes.DWORD()
    u32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
    k32.OpenProcess.restype = wintypes.HANDLE
    h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    if not h:
        return ""
    try:
        size = wintypes.DWORD(1024)
        path = ctypes.create_unicode_buffer(size.value)
        if k32.QueryFullProcessImageNameW(wintypes.HANDLE(h), 0, path, ctypes.byref(size)):
            return os.path.basename(path.value)
    finally:
        k32.CloseHandle(wintypes.HANDLE(h))
    return ""


def list_windows() -> list[dict]:
    """Visible top-level windows with a title, front to back:
    ``{"hwnd", "title", "exe", "minimized", "active", "rect": (l, t, r, b)}``."""
    if not _IS_WINDOWS:
        return []
    u32 = ctypes.WinDLL("user32", use_last_error=True)
    u32.GetForegroundWindow.restype = wintypes.HWND
    fg = u32.GetForegroundWindow() or 0
    out: list[dict] = []
    own_pid = os.getpid()

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _lparam):
        try:
            if not u32.IsWindowVisible(hwnd):
                return True
            n = u32.GetWindowTextLengthW(hwnd)
            if n <= 0:
                return True
            buf = ctypes.create_unicode_buffer(n + 1)
            u32.GetWindowTextW(hwnd, buf, n + 1)
            title = buf.value.strip()
            if not title:
                return True
            pid = wintypes.DWORD()
            u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value == own_pid:
                return True
            # Skip tool windows (overlays, tray helpers) unless they are app windows.
            ex = u32.GetWindowLongW(hwnd, -20)
            if ex & 0x00000080 and not ex & 0x00040000:
                return True
            r = wintypes.RECT()
            u32.GetWindowRect(hwnd, ctypes.byref(r))
            minimized = bool(u32.IsIconic(hwnd))
            if not minimized and (r.right - r.left < 40 or r.bottom - r.top < 40):
                return True
            exe = _exe_of(hwnd)
            if exe.lower() in ("textinputhost.exe",) or title in ("Program Manager",):
                return True
            out.append({"hwnd": int(hwnd), "title": title, "exe": exe, "minimized": minimized,
                        "active": int(hwnd) == int(fg), "rect": (r.left, r.top, r.right, r.bottom)})
        except OSError:
            pass
        return True

    u32.EnumWindows(each, 0)
    return out


def find_window(query: str) -> dict | None:
    """Best window for ``query`` (matches the title or the exe name, case-insensitive)."""
    q = (query or "").strip().lower()
    if not q:
        return None
    wins = list_windows()
    stem = q.removesuffix(".exe")
    for test in (lambda w: w["title"].lower() == q,
                 lambda w: w["exe"].lower().removesuffix(".exe") == stem,
                 lambda w: q in w["title"].lower(),
                 lambda w: stem in w["exe"].lower()):
        for w in wins:
            if test(w):
                return w
    return None


def focus_window(query: str) -> dict:
    """Bring the window matching ``query`` to the front. Returns the window dict."""
    w = find_window(query)
    if w is None:
        raise LookupError(f"No open window matches {query!r}")
    u32 = ctypes.WinDLL("user32", use_last_error=True)
    hwnd = wintypes.HWND(w["hwnd"])
    if u32.IsIconic(hwnd):
        u32.ShowWindow(hwnd, 9)  # SW_RESTORE
    # Windows only lets the foreground process hand focus over; a tap of Alt
    # makes this process eligible, which is the documented workaround.
    if not u32.SetForegroundWindow(hwnd):
        u32.keybd_event(0x12, 0, 0, 0)
        u32.keybd_event(0x12, 0, 2, 0)
        u32.SetForegroundWindow(hwnd)
    u32.BringWindowToTop(hwnd)
    return w


def matches_active(expected: str) -> bool:
    """True when ``expected`` appears in the foreground window's title or exe name."""
    e = (expected or "").strip().lower()
    if not e:
        return True
    w = active_window()
    title, exe = w.get("title", "").lower(), w.get("exe", "").lower()
    return e in title or e.removesuffix(".exe") in exe
