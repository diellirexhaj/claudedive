"""Run one PowerShell command for the agent and return its text output.

Commands are the reliable way to do file, folder and system work: they do not
depend on what the desktop looks like. The command runs without the user's
profile, without a window and with a time limit; output is cut to a size the
model can read.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

MAX_OUTPUT = 6000


def _powershell() -> str:
    return shutil.which("pwsh") or shutil.which("powershell") or "powershell"


def run(command: str, timeout: float = 30.0, cwd: str | None = None) -> tuple[int, str]:
    """Run ``command`` in PowerShell. Returns ``(exit_code, output)``; exit code
    ``-1`` means it timed out."""
    command = (command or "").strip()
    if not command:
        raise ValueError("No command given")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(
            [_powershell(), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", command],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout, cwd=cwd or str(Path.home()), stdin=subprocess.DEVNULL,
            creationflags=flags, env=dict(os.environ))
    except subprocess.TimeoutExpired as exc:
        partial = (exc.stdout or "") if isinstance(exc.stdout, str) else ""
        return -1, _clip(partial + f"\n[timed out after {timeout:g} s]")
    out = proc.stdout or ""
    if proc.stderr and proc.stderr.strip():
        out += ("\n" if out else "") + "[stderr]\n" + proc.stderr
    return proc.returncode, _clip(out.strip() or "(no output)")


def _clip(text: str) -> str:
    if len(text) <= MAX_OUTPUT:
        return text
    head = MAX_OUTPUT * 2 // 3
    return text[:head] + f"\n... [{len(text) - MAX_OUTPUT} characters cut] ...\n" + text[-(MAX_OUTPUT - head):]
