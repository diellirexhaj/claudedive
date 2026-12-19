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
