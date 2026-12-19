"""Command line entry point.

    claudedive              start the desktop app
    claudedive run "..."    run one task headless and print what happens
    claudedive mcp          run the MCP tool server on stdio (started by Claude Code)
    claudedive doctor       check that everything needed is in place
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess
import sys
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path


def _version() -> str:
    try:
        from importlib.metadata import version

        return version("claudedive")
    except Exception:
        return "0.1.0"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="claudedive",
        description="ClaudeDive: a Windows desktop agent driven by Claude Code. "
        "With no command, starts the desktop app.",
    )
    parser.add_argument("--version", action="version", version=f"claudedive {_version()}")
    sub = parser.add_subparsers(dest="command", metavar="command")

    run = sub.add_parser("run", help="run one task headless and print the events")
    run.add_argument("task", nargs="+", help="what to do, e.g. \"open Notepad\"")
    run.add_argument("--model", default=None, help="Claude model (default: from settings)")
    run.add_argument("--json", action="store_true", help="print events as JSON lines")

    sub.add_parser("mcp", help="run the MCP tool server on stdio (used by Claude Code)")
    sub.add_parser("control", help="open the control window (start, restart, stop)")
    sub.add_parser("start", help="start the app in the background")
    sub.add_parser("stop", help="stop the app")
    sub.add_parser("restart", help="restart the app")
    sub.add_parser("status", help="say whether the app is running")
    st = sub.add_parser("startup", help="start ClaudeDive when you sign in to Windows")
    st.add_argument("state", choices=["on", "off", "status"])
    sc = sub.add_parser("shortcuts", help="add or remove Desktop and Start-menu shortcuts")
    sc.add_argument("state", choices=["install", "remove"])

    doc = sub.add_parser("doctor", help="check the setup")
    doc.add_argument(
        "--offline",
        action="store_true",
        help="skip the tiny live request that confirms the Claude Code sign-in works",
    )
    return parser


# --------------------------------------------------------------------------
# run


def _load_settings():
    try:
        from claudedive.config import load_settings

        return load_settings()
    except Exception:
        from types import SimpleNamespace

        return SimpleNamespace(
            model="claude-opus-5-5", claude_path="", custom_instructions=""
        )


def _app_running() -> bool:
    try:
        from claudedive.ipc import AppClient

        return bool(AppClient.connect().connected)
    except Exception:
        return False


def format_event(ev) -> str | None:
    """One human-readable line for an event, or None to print nothing."""
    if ev.kind == "start":
        return "[resumed session]" if (ev.data or {}).get("resumed") else None
    if ev.kind == "text":
        return ev.text.strip()
    if ev.kind == "tool":
        data = ev.data or {}
        args = json.dumps(data.get("input") or {}, ensure_ascii=False)
        if len(args) > 200:
            args = args[:200] + "..."
        return f"  -> {data.get('name', ev.text)} {args}"
    if ev.kind == "done":
        return ("Done: " + ev.text.strip()) if ev.text.strip() else "Done."
    if ev.kind == "error":
        return "Error: " + ev.text
    if ev.kind == "stopped":
        return "Stopped."
    return None


def cmd_run(args: argparse.Namespace) -> int:
    from claudedive.brain import Brain

    settings = _load_settings()
    if args.model:
        settings.model = args.model
    task = " ".join(args.task).strip()
    if not task:
        print("Nothing to do: give a task, e.g. claudedive run \"open Notepad\"", file=sys.stderr)
        return 2

    if not _app_running():
        print(
            "Note: the ClaudeDive app is not running, so there is no on-screen pointer "
            "or captions, and every risky step that needs your confirmation is "
            "automatically denied.",
            file=sys.stderr,
        )
    print("Press Ctrl+C to stop.", file=sys.stderr)

    status = {"code": 0}

    def on_event(ev) -> None:
        if args.json:
            print(json.dumps({"kind": ev.kind, "text": ev.text, "data": ev.data},
                             ensure_ascii=False), flush=True)
        else:
            line = format_event(ev)
            if line:
                print(line, flush=True)
        if ev.kind == "error":
            status["code"] = 1
        elif ev.kind == "stopped":
            status["code"] = 130

    brain = Brain(settings)
    try:
        brain.run(task, on_event)
    except KeyboardInterrupt:
        brain.stop()
        print("Stopped.", file=sys.stderr)
        return 130
    return status["code"]


# --------------------------------------------------------------------------
# doctor


class Check:
    def __init__(self, name: str, ok: bool, detail: str = "", required: bool = True):
        self.name = name
        self.ok = ok
        self.detail = detail
        self.required = required


def _no_window() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def check_python() -> Check:
    v = sys.version_info
    ok = v >= (3, 11)
    return Check("Python 3.11 or newer", ok, platform.python_version())


def check_windows() -> Check:
    ok = sys.platform == "win32"
    return Check("Windows", ok, platform.platform() if ok else f"{sys.platform} is not supported")


def check_claude(settings) -> tuple[Check, str | None]:
    from claudedive.brain import find_claude

    path = find_claude(settings)
    if not path:
        return Check("Claude Code installed", False,
                     "`claude` not found; install Claude Code or set claude_path"), None
    try:
        out = subprocess.run(
            [path, "--version"], capture_output=True, text=True, timeout=30,
            creationflags=_no_window(), encoding="utf-8", errors="replace",
        )
        ver = (out.stdout or out.stderr).strip().splitlines()[0] if (out.stdout or out.stderr) else ""
        return Check("Claude Code installed", out.returncode == 0, ver or "no version output"), path
    except (OSError, subprocess.SubprocessError) as exc:
        return Check("Claude Code installed", False, str(exc)), None


def check_signed_in(claude: str) -> Check:
    """``claude auth status`` (no account details are printed)."""
    from claudedive.brain import child_env

    try:
        out = subprocess.run(
            [claude, "auth", "status", "--json"], capture_output=True, text=True, timeout=30,
            creationflags=_no_window(), env=child_env(), encoding="utf-8", errors="replace",
        )
        data = json.loads(out.stdout or "{}")
    except (OSError, subprocess.SubprocessError, ValueError):
        return Check("Claude Code signed in", False, "could not read `claude auth status`")
    if data.get("loggedIn"):
        method = data.get("authMethod") or "signed in"
        return Check("Claude Code signed in", True, str(method))
    return Check("Claude Code signed in", False, "run `claude auth login`")


def check_live(claude: str) -> Check:
    """A one-word request with the smallest model, to prove the sign-in works."""
    from claudedive.brain import _is_auth_error, child_env

    with tempfile.TemporaryDirectory(prefix="claudedive-doctor-") as cwd:
        cmd = [
            claude, "-p", "--model", "claude-haiku-5-5", "--output-format", "json",
            "--tools", "", "--strict-mcp-config", "--setting-sources", "",
            "--disable-slash-commands", "--no-chrome", "--no-session-persistence",
        ]
        try:
            out = subprocess.run(
                cmd, input="Reply with the single word OK.", capture_output=True, text=True,
                timeout=120, cwd=cwd, env=child_env(), creationflags=_no_window(),
                encoding="utf-8", errors="replace",
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return Check("Claude Code answers", False, str(exc))
    try:
        data = json.loads((out.stdout or "").strip().splitlines()[-1])
    except (ValueError, IndexError):
        data = {}
    if data and not data.get("is_error"):
        return Check("Claude Code answers", True, "test request succeeded")
    if _is_auth_error(data) or _is_auth_error({"result": out.stderr}):
        return Check("Claude Code answers", False,
                     "sign-in expired or missing: run `claude`, then /login")
    detail = str(data.get("result") or (out.stderr or "").strip()[-200:] or f"exit {out.returncode}")
    return Check("Claude Code answers", False, detail)


def check_microphone() -> Check:
    try:
        import sounddevice as sd  # type: ignore[import-not-found]

        dev = sd.query_devices(kind="input")
        name = dev.get("name", "input device") if isinstance(dev, dict) else "input device"
        return Check("Microphone", True, str(name), required=False)
    except Exception as exc:
        return Check("Microphone", False, f"no input device ({type(exc).__name__})", required=False)


def speech_model_dir(settings, data_dir: Path) -> Path | None:
    name = getattr(settings, "stt_model", "") or "vosk-model-small-en-us-0.15"
    candidates = [data_dir / "models" / name, data_dir / name]
    try:
        from claudedive import voice  # noqa: F401

        for attr in ("MODELS_DIR", "MODEL_DIR"):
            base = getattr(voice, attr, None)
            if base:
                candidates.insert(0, Path(base) / name)
    except Exception:
        pass
    for c in candidates:
        if c.is_dir() and any(c.iterdir()):
            return c
    return None


def check_speech_model(settings, data_dir: Path) -> Check:
    found = speech_model_dir(settings, data_dir)
    if found:
        return Check("Speech model downloaded", True, found.name, required=False)
    return Check("Speech model downloaded", False,
                 "not yet; the app downloads it on first start", required=False)


def check_screen() -> Check:
    try:
        from claudedive.desktop.screen import capture

        shot = capture(640)
        return Check("Screen capture", shot.width > 0, f"{shot.width}x{shot.height} (scaled)")
    except ImportError:
        pass
    except Exception as exc:
        return Check("Screen capture", False, f"{type(exc).__name__}: {exc}")
    try:
        import mss  # type: ignore[import-not-found]

        with mss.mss() as sct:
            mon = sct.monitors[1]
            img = sct.grab({"left": mon["left"], "top": mon["top"], "width": 64, "height": 64})
            return Check("Screen capture", img.width == 64, f"display {mon['width']}x{mon['height']}")
    except Exception as exc:
        return Check("Screen capture", False, f"{type(exc).__name__}: {exc}")


def check_data_dir(data_dir: Path) -> Check:
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=data_dir, prefix=".write-test-", delete=True) as f:
            f.write(b"ok")
        return Check("Data folder writable", True, "~/.claudedive")
    except OSError as exc:
        return Check("Data folder writable", False, f"~/.claudedive: {exc.strerror or exc}")


def _data_dir() -> Path:
    try:
        from claudedive.config import DATA_DIR

        return Path(DATA_DIR)
    except Exception:
        return Path.home() / ".claudedive"


def run_doctor(offline: bool = False, out: Callable[[str], None] = print) -> int:
    settings = _load_settings()
    data_dir = _data_dir()
    checks: list[Check] = [check_python(), check_windows()]
    claude_check, claude = check_claude(settings)
    checks.append(claude_check)
    if claude:
        checks.append(check_signed_in(claude))
        if offline:
            checks.append(Check("Claude Code answers", True, "skipped (--offline)", required=False))
        else:
            checks.append(check_live(claude))
    checks += [
        check_microphone(),
        check_speech_model(settings, data_dir),
        check_screen(),
        check_data_dir(data_dir),
    ]

    failed = 0
    for c in checks:
        if c.ok:
            mark = "PASS"
        elif c.required:
            mark = "FAIL"
            failed += 1
        else:
            mark = "WARN"
        out(f"[{mark}] {c.name}" + (f" - {c.detail}" if c.detail else ""))
    out("")
    out("All required checks passed." if not failed else f"{failed} required check(s) failed.")
    return 0 if not failed else 1


# --------------------------------------------------------------------------


def cmd_launcher(args: argparse.Namespace) -> int:
    from claudedive import launcher

    try:
        if args.command == "status":
            pid = launcher.running_pid()
            print(f"ClaudeDive is running (process {pid})." if pid else "ClaudeDive is not running.")
            return 0 if pid else 1
        if args.command in ("start", "stop", "restart"):
            ok = getattr(launcher, args.command)()
            pid = launcher.running_pid()
            print(f"ClaudeDive is running (process {pid})." if pid else "ClaudeDive is not running.")
            return 0 if ok else 1
        if args.command == "startup":
            if args.state == "status":
                on = launcher.startup_enabled()
                print("Starts when you sign in." if on else "Does not start when you sign in.")
                return 0
            link = launcher.set_startup(args.state == "on")
            print(f"Added {link}" if args.state == "on" else f"Removed {link}")
            return 0
        if args.state == "install":
            for link in launcher.install_shortcuts():
                print(f"Added {link}")
        else:
            launcher.remove_shortcuts()
            print("Removed the shortcuts.")
        return 0
    except OSError as exc:
        print(f"Failed: {exc}", file=sys.stderr)
        return 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command in ("run", "doctor"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except Exception:
            pass

    if args.command is None:
        from claudedive.app import main as app_main

        return app_main() or 0
    if args.command == "run":
        return cmd_run(args)
    if args.command == "mcp":
        from claudedive.mcp_server import main as mcp_main

        return mcp_main() or 0
    if args.command == "doctor":
        return run_doctor(offline=args.offline)
    if args.command == "control":
        from claudedive.control import main as control_main

        return control_main() or 0
    if args.command in ("start", "stop", "restart", "status", "startup", "shortcuts"):
        return cmd_launcher(args)
    parser.error(f"unknown command {args.command}")
    return 2
