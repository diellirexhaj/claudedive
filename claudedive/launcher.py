"""Start, stop and restart the ClaudeDive app, and manage its shortcuts.

Used by the control window (``claudedive control``) and by the
``claudedive start|stop|restart|shortcuts|startup`` commands. The app is
started with ``pythonw`` so no console window appears.
"""

from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from . import ipc

ASSETS = Path(__file__).parent / "ui" / "assets"
APP_NAME = "ClaudeDive"
CONTROL_NAME = "ClaudeDive Control"


def pythonw() -> str:
    """The windowless interpreter next to the current one (falls back to it)."""
    exe = Path(sys.executable)
    cand = exe.with_name("pythonw.exe")
    return str(cand if cand.exists() else exe)


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform != "win32":
        try:
            os.kill(pid, 0)
        except OSError:
            return False
        return True
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = ctypes.c_void_p
    h = k32.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    try:
        code = ctypes.c_ulong()
        ok = k32.GetExitCodeProcess(ctypes.c_void_p(h), ctypes.byref(code))
        return bool(ok) and code.value == 259  # STILL_ACTIVE
    finally:
        k32.CloseHandle(ctypes.c_void_p(h))


def running_pid() -> int:
    """PID of the running app, or 0."""
    try:
        info = json.loads(ipc.runtime_path().read_text(encoding="utf-8"))
        pid = int(info.get("pid", 0))
    except (OSError, ValueError, TypeError):
        return 0
    return pid if _pid_alive(pid) else 0


def start() -> bool:
    """Start the app if it is not running. Returns True if it is running afterwards."""
    if running_pid():
        return True
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    subprocess.Popen([pythonw(), "-m", "claudedive"], cwd=str(Path.home()), close_fds=True,
                     creationflags=flags, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return wait_running(True, 20.0)


def stop() -> bool:
    """Stop the app. Returns True if it is not running afterwards."""
    pid = running_pid()
    if not pid:
        _forget_runtime()
        return True
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    else:
        os.kill(pid, 15)
    ok = wait_running(False, 8.0)
    _forget_runtime()
    return ok


def restart() -> bool:
    stop()
    time.sleep(0.5)
    return start()


def wait_running(want: bool, timeout: float) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if bool(running_pid()) == want:
            return True
        time.sleep(0.25)
    return bool(running_pid()) == want


def _forget_runtime() -> None:
    try:
        ipc.runtime_path().unlink()
    except OSError:
        pass


# ------------------------------------------------------------------ shortcuts

def _folder(name: str) -> Path:
    """A shell folder by its .NET SpecialFolder name (Desktop, Programs, Startup)."""
    out = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command",
         f"[Environment]::GetFolderPath('{name}')"],
        capture_output=True, text=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    path = out.stdout.strip()
    if not path:
        raise OSError(f"Could not find the {name} folder")
    return Path(path)


def _write_shortcut(link: Path, arguments: str, description: str) -> None:
    link.parent.mkdir(parents=True, exist_ok=True)
    q = lambda s: str(s).replace("'", "''")  # noqa: E731  (PowerShell single-quote escape)
    script = (
        "$s = (New-Object -ComObject WScript.Shell).CreateShortcut('%s'); "
        "$s.TargetPath = '%s'; $s.Arguments = '%s'; $s.WorkingDirectory = '%s'; "
        "$s.IconLocation = '%s'; $s.Description = '%s'; $s.Save()"
        % (q(link), q(pythonw()), q(arguments), q(Path.home()), q(ASSETS / "mascot.ico"), q(description)))
    done = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                          capture_output=True, text=True,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if done.returncode != 0 or not link.exists():
        raise OSError(f"Could not create {link}: {done.stderr.strip()}")


def startup_link() -> Path:
    return _folder("Startup") / f"{APP_NAME}.lnk"


def startup_enabled() -> bool:
    try:
        return startup_link().exists()
    except OSError:
        return False


def set_startup(enabled: bool) -> Path:
    """Add or remove the shortcut that starts ClaudeDive when you sign in."""
    link = startup_link()
    if enabled:
        _write_shortcut(link, "-m claudedive", "Start ClaudeDive when you sign in")
    else:
        try:
            link.unlink()
        except FileNotFoundError:
            pass
    return link


def install_shortcuts() -> list[Path]:
    """Desktop and Start-menu shortcuts for the control window and the app."""
    made = []
    for folder in ("Desktop", "Programs"):
        base = _folder(folder)
        link = base / f"{CONTROL_NAME}.lnk"
        _write_shortcut(link, "-m claudedive control", "Start, restart and stop ClaudeDive")
        made.append(link)
    link = _folder("Programs") / f"{APP_NAME}.lnk"
    _write_shortcut(link, "-m claudedive", "Start ClaudeDive")
    made.append(link)
    return made


def remove_shortcuts() -> None:
    for folder, name in (("Desktop", CONTROL_NAME), ("Programs", CONTROL_NAME), ("Programs", APP_NAME)):
        try:
            (_folder(folder) / f"{name}.lnk").unlink()
        except OSError:
            pass
