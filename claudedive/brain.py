"""Run Claude Code (the ``claude`` CLI) headless for one task.

Each task starts ``claude -p`` with only the ClaudeDive MCP tools available.
The prompt goes in on stdin, the system prompt and every other value are
passed as separate arguments (never through a shell). Claude Code's
``stream-json`` output is parsed line by line into :class:`Event` objects.

Follow-up tasks within :data:`RESUME_WINDOW_S` seconds continue the same Claude
Code session with ``--resume <session_id>``.
"""

from __future__ import annotations

import atexit
import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover
    from claudedive.config import Settings

MCP_SERVER_NAME = "claudedive"
TOOL_PREFIX = f"mcp__{MCP_SERVER_NAME}__"
DEFAULT_MODEL = "claude-opus-5-5"
RESUME_WINDOW_S = 10 * 60

AUTH_HINT = (
    "Claude Code is not signed in, or its sign-in has expired. Open a terminal, "
    "run `claude` and use /login (or run `claude auth login`), then try again."
)

# Environment variables that identify a running Claude Code session. They are
# present when ClaudeDive itself is started from inside Claude Code and would
# make the child think it is a nested session.
_HOST_SESSION_VARS = (
    "CLAUDECODE",
    "CLAUDE_CODE_ENTRYPOINT",
    "CLAUDE_CODE_SESSION_ID",
    "CLAUDE_CODE_CHILD_SESSION",
    "CLAUDE_CODE_SIMPLE",
    "CLAUDE_CODE_EXECPATH",
    "CLAUDE_CODE_SDK_HAS_HOST_AUTH_REFRESH",
    "CLAUDE_CODE_SESSION_ATTENDED",
    "CLAUDE_PID",
)
_HOST_SESSION_PREFIXES = (
    "CLAUDE_CODE_HOST_",
    "CLAUDE_CODE_MESSAGING_",
    "CLAUDE_AGENT_SDK_",
)
# Only removed when we can tell they were injected by a host Claude Code
# session (CLAUDECODE is set); a user may set them deliberately otherwise.
_HOST_INJECTED_VARS = ("ANTHROPIC_BASE_URL", "USE_LOCAL_OAUTH", "USE_STAGING_OAUTH")


@dataclass
class Event:
    kind: str  # "start" | "text" | "tool" | "done" | "error" | "stopped"
    text: str = ""
    data: dict | None = None


# --------------------------------------------------------------------------
# Locating the CLI


def _candidate_paths() -> Iterator[Path]:
    home = Path.home()
    if os.name == "nt":
        yield home / ".local" / "bin" / "claude.exe"
        appdata = os.environ.get("APPDATA")
        if appdata:
            yield Path(appdata) / "npm" / "claude.cmd"
        local = os.environ.get("LOCALAPPDATA")
        if local:
            yield Path(local) / "Programs" / "claude" / "claude.exe"
    else:
        yield home / ".local" / "bin" / "claude"
        yield home / ".claude" / "local" / "claude"
        yield Path("/usr/local/bin/claude")
        yield Path("/opt/homebrew/bin/claude")


def find_claude(settings: "Settings | None" = None) -> str | None:
    """Return the path of the ``claude`` executable, or None if not found.

    Order: ``settings.claude_path`` if set and existing, ``claude`` on PATH,
    then the usual install locations.
    """
    configured = (getattr(settings, "claude_path", "") or "").strip().strip('"')
    if configured:
        p = Path(os.path.expandvars(os.path.expanduser(configured)))
        if p.is_file():
            return str(p)
        found = shutil.which(configured)
        if found:
            return found
    found = shutil.which("claude")
    if found:
        return found
    for p in _candidate_paths():
        if p.is_file():
            return str(p)
    return None


# --------------------------------------------------------------------------
# Command line, environment, MCP config


def _package_parent() -> str:
    """Folder that contains the ``claudedive`` package (for PYTHONPATH)."""
    return str(Path(__file__).resolve().parent.parent)


def mcp_config(python: str | None = None) -> dict:
    """The ``--mcp-config`` document: one stdio server, ``python -m claudedive mcp``."""
    python = python or sys.executable
    env: dict[str, str] = {}
    # Running from a source checkout (not pip-installed): make the package
    # importable from Claude Code's neutral working folder.
    parent = _package_parent()
    existing = os.environ.get("PYTHONPATH", "")
    env["PYTHONPATH"] = parent + (os.pathsep + existing if existing else "")
    env["PYTHONIOENCODING"] = "utf-8"
    return {
        "mcpServers": {
            MCP_SERVER_NAME: {
                "type": "stdio",
                "command": python,
                "args": ["-m", "claudedive", "mcp"],
                "env": env,
            }
        }
    }


def build_command(
    claude: str,
    *,
    model: str,
    mcp_config_path: str,
    system_prompt: str,
    resume_id: str | None = None,
    effort: str = "",
    live: bool = False,
) -> list[str]:
    """Return the argv for one headless Claude Code run.

    The task itself is not part of argv: it is written to stdin.
    """
    cmd = [
        claude,
        "-p",
        "--model", model,
        "--output-format", "stream-json",
        "--verbose",
        "--mcp-config", mcp_config_path,
        "--strict-mcp-config",
        # No built-in tools at all (Bash, Read, Edit, Write, WebFetch, ...).
        "--tools", "",
        "--allowedTools", f"{TOOL_PREFIX}*",
        # Anything not allowed above is denied instead of prompting.
        "--permission-mode", "dontAsk",
        # Do not load user/project/local settings (hooks, permissions, env).
        "--setting-sources", "",
        "--disable-slash-commands",
        "--no-chrome",
        "--append-system-prompt", system_prompt,
    ]
    if effort in ("low", "medium", "high"):
        cmd += ["--effort", effort]
    if live:
        # Stay open and read one JSON message per line from stdin.
        cmd += ["--input-format", "stream-json"]
    if resume_id:
        cmd += ["--resume", resume_id]
    return cmd


def child_env(base: dict[str, str] | None = None) -> dict[str, str]:
    """Environment for the ``claude`` child process."""
    env = dict(os.environ if base is None else base)
    nested = "CLAUDECODE" in env
    for name in list(env):
        if name in _HOST_SESSION_VARS or name.startswith(_HOST_SESSION_PREFIXES):
            env.pop(name, None)
        elif nested and name in _HOST_INJECTED_VARS:
            env.pop(name, None)
    # Do not pull in the user's claude.ai connectors; only our MCP server.
    env["ENABLE_CLAUDEAI_MCP_SERVERS"] = "false"
    # Wait for the MCP server to connect before the first model turn, so the
    # tools are there from the start.
    env["MCP_CONNECTION_NONBLOCKING"] = "false"
    env.setdefault("PYTHONIOENCODING", "utf-8")
    return env


# --------------------------------------------------------------------------
# Stream parsing


def _short_tool_name(name: str) -> str:
    return name[len(TOOL_PREFIX):] if name.startswith(TOOL_PREFIX) else name


def _is_auth_error(msg: dict) -> bool:
    if msg.get("api_error_status") == 401 or msg.get("error_status") == 401:
        return True
    text = str(msg.get("result") or msg.get("error") or "")
    low = text.lower()
    return (
        "failed to authenticate" in low
        or "authentication_error" in low
        or "oauth access token has expired" in low
        or "not logged in" in low
        or "please run /login" in low
        or "invalid api key" in low
    )


class StreamParser:
    """Turns Claude Code ``stream-json`` lines into :class:`Event` objects.

    Feed one line at a time with :meth:`feed`. ``session_id`` and ``result``
    are recorded as they are seen.
    """

    def __init__(self) -> None:
        self.session_id: str | None = None
        self.result: dict | None = None
        self.tools: list[str] | None = None
        self.auth_error = False

    def feed(self, line: str) -> list[Event]:
        line = line.strip()
        if not line:
            return []
        try:
            msg = json.loads(line)
        except ValueError:
            return []
        if not isinstance(msg, dict):
            return []
        sid = msg.get("session_id")
        if isinstance(sid, str) and sid:
            self.session_id = sid

        kind = msg.get("type")
        if kind == "system":
            return self._system(msg)
        if kind == "assistant":
            return self._assistant(msg)
        if kind == "result":
            return self._result(msg)
        return []  # "user" (tool results), stream events, etc.

    def _system(self, msg: dict) -> list[Event]:
        sub = msg.get("subtype")
        if sub == "init":
            tools = msg.get("tools")
            if isinstance(tools, list):
                self.tools = [str(t) for t in tools]
            servers = msg.get("mcp_servers") or []
            bad = [
                s.get("name", "?")
                for s in servers
                if isinstance(s, dict) and s.get("status") not in ("connected", "pending")
            ]
            if bad:
                return [Event("error", "The ClaudeDive tool server failed to start.",
                              {"servers": servers})]
        elif sub == "api_retry" and msg.get("error_status") == 401:
            self.auth_error = True
        return []

    def _assistant(self, msg: dict) -> list[Event]:
        if msg.get("error"):
            # Synthetic message carrying an API error; the result line that
            # follows reports it, so it is not shown as assistant text.
            if msg.get("error") == "authentication_failed":
                self.auth_error = True
            return []
        message = msg.get("message") or {}
        content = message.get("content") or []
        if isinstance(content, str):
            content = [{"type": "text", "text": content}]
        out: list[Event] = []
        for block in content:
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            if btype == "text":
                text = str(block.get("text") or "")
                if text.strip():
                    out.append(Event("text", text))
            elif btype == "tool_use":
                full = str(block.get("name") or "")
                inp = block.get("input")
                out.append(Event(
                    "tool",
                    _short_tool_name(full),
                    {
                        "name": _short_tool_name(full),
                        "input": inp if isinstance(inp, dict) else {},
                        "full_name": full,
                        "id": block.get("id"),
                    },
                ))
        return out

    def _result(self, msg: dict) -> list[Event]:
        self.result = msg
        text = str(msg.get("result") or "")
        data = {
            "session_id": msg.get("session_id"),
            "subtype": msg.get("subtype"),
            "num_turns": msg.get("num_turns"),
            "duration_ms": msg.get("duration_ms"),
            "cost_usd": msg.get("total_cost_usd"),
        }
        is_error = bool(msg.get("is_error")) or str(msg.get("subtype", "")).startswith("error")
        if is_error:
            if _is_auth_error(msg) or self.auth_error:
                self.auth_error = True
                return [Event("error", AUTH_HINT, {**data, "detail": text, "auth": True})]
            if not text:
                errors = msg.get("errors")
                if isinstance(errors, list) and errors:
                    text = "; ".join(str(e) for e in errors)
                else:
                    text = f"Claude Code stopped with an error ({msg.get('subtype')})."
            return [Event("error", text, data)]
        return [Event("done", text, data)]


def parse_lines(lines: Iterable[str]) -> list[Event]:
    """Parse a whole recorded stream (helper for tests and tools)."""
    p = StreamParser()
    out: list[Event] = []
    for line in lines:
        out.extend(p.feed(line))
    return out


# --------------------------------------------------------------------------
# Process tree control


def kill_tree(proc: subprocess.Popen) -> None:
    """Kill ``proc`` and all of its children."""
    if proc.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            pass
    else:
        try:
            os.killpg(proc.pid, 9)
        except (OSError, AttributeError):
            pass
    if proc.poll() is None:
        try:
            proc.kill()
        except OSError:
            pass


# --------------------------------------------------------------------------
# A Claude Code process that stays open between tasks


def _popen_kwargs() -> dict[str, Any]:
    kwargs: dict[str, Any] = {}
    if os.name == "nt":
        kwargs["creationflags"] = (
            getattr(subprocess, "CREATE_NO_WINDOW", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        )
    else:
        kwargs["start_new_session"] = True
    return kwargs


class LiveSession:
    """One long-lived ``claude -p --input-format stream-json`` process.

    Starting Claude Code and its tool server costs a few seconds; keeping the
    process open pays that once. Each task is one JSON line on stdin. A line
    sent while a turn is running is picked up inside that turn, which is how a
    spoken change reaches Claude without restarting the task.
    """

    def __init__(self, cmd: list[str], cwd: str, signature: tuple, resumed: bool):
        self.signature = signature
        self.resumed = resumed
        self.parser = StreamParser()
        self.events: "queue.Queue[Event | None]" = queue.Queue()
        self.stderr_tail: deque[str] = deque(maxlen=40)
        self.used = False
        self.proc = subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            cwd=cwd, env=child_env(), text=True, encoding="utf-8", errors="replace",
            bufsize=1, **_popen_kwargs())
        threading.Thread(target=self._read_out, name="claudedive-live-out", daemon=True).start()
        threading.Thread(target=self._read_err, name="claudedive-live-err", daemon=True).start()

    @property
    def alive(self) -> bool:
        return self.proc.poll() is None

    def _read_out(self) -> None:
        try:
            assert self.proc.stdout is not None
            for line in self.proc.stdout:
                if '"subtype":"init"' in line.replace(" ", ""):
                    self.events.put(Event("init"))
                for ev in self.parser.feed(line):
                    self.events.put(ev)
        except (OSError, ValueError):
            pass
        self.events.put(None)   # the process ended

    def _read_err(self) -> None:
        try:
            assert self.proc.stderr is not None
            for line in self.proc.stderr:
                self.stderr_tail.append(line.rstrip())
        except (OSError, ValueError):
            pass

    def send(self, text: str) -> bool:
        msg = {"type": "user", "message": {"role": "user",
                                           "content": [{"type": "text", "text": text}]}}
        try:
            assert self.proc.stdin is not None
            self.proc.stdin.write(json.dumps(msg) + "\n")
            self.proc.stdin.flush()
            self.used = True
            return True
        except (OSError, ValueError):
            return False

    def drain(self) -> None:
        try:
            while True:
                if self.events.get_nowait() is None:
                    self.events.put(None)
                    return
        except queue.Empty:
            pass

    def close(self) -> None:
        kill_tree(self.proc)


# --------------------------------------------------------------------------
# Brain


class Brain:
    """Runs one Claude Code task at a time and reports progress as events."""

    def __init__(self, settings: "Settings") -> None:
        self.settings = settings
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._stopping = False
        self._busy = False
        self._session_id: str | None = None
        self._last_finished: float | None = None
        self._root = Path(tempfile.mkdtemp(prefix="claudedive-"))
        self._workdir = self._root / "work"   # neutral, empty working folder
        self._workdir.mkdir(exist_ok=True)
        self._mcp_path = self._root / "mcp.json"
        self._mcp_path.write_text(json.dumps(mcp_config()), encoding="utf-8")
        atexit.register(self._cleanup)
        self._clock: Callable[[], float] = time.monotonic
        self._live: LiveSession | None = None
        self._live_lock = threading.Lock()
        self._injected = False

    # -- public API ---------------------------------------------------------

    @property
    def busy(self) -> bool:
        return self._busy

    @property
    def session_id(self) -> str | None:
        return self._session_id

    def reset_session(self) -> None:
        """Forget the current session; the next task starts fresh."""
        self._session_id = None
        self._last_finished = None

    def resume_id(self) -> str | None:
        """Session to continue for the next task, or None for a new one."""
        if not self._session_id or self._last_finished is None:
            return None
        if self._clock() - self._last_finished > RESUME_WINDOW_S:
            return None
        return self._session_id

    def stop(self) -> None:
        """Stop the running task and kill the Claude Code process tree."""
        with self._lock:
            self._stopping = True
            proc = self._proc
            was_busy = self._busy
        if proc is not None:
            kill_tree(proc)
        live = self._live
        if live is not None and was_busy:
            # There is no gentler way to halt a step in progress. The session
            # is reopened in the background (resuming the conversation) so the
            # next task is fast again.
            live.close()
            threading.Thread(target=self._rewarm, name="claudedive-rewarm", daemon=True).start()

    def _rewarm(self) -> None:
        end = time.monotonic() + 5.0
        while self._busy and time.monotonic() < end:
            time.sleep(0.05)
        self.warm()

    # -- the long-lived session ------------------------------------------------

    def _live_enabled(self) -> bool:
        return bool(getattr(self.settings, "keep_session", False))

    def _signature(self, claude: str) -> tuple:
        return (claude, getattr(self.settings, "model", "") or DEFAULT_MODEL,
                str(getattr(self.settings, "effort", "") or ""), _system_prompt())

    def _ensure_live(self, fresh: bool = False) -> LiveSession | None:
        """The open session, started (or restarted) if needed. None if it cannot start."""
        claude = find_claude(self.settings)
        if not claude:
            return None
        with self._live_lock:
            live = self._live
            sig = self._signature(claude)
            stale = (live is not None and live.used and self._last_finished is not None
                     and self._clock() - self._last_finished > RESUME_WINDOW_S)
            if live is not None and (not live.alive or live.signature != sig or stale or fresh):
                live.close()
                live = self._live = None
                if stale or fresh:
                    self.reset_session()
            if live is None:
                resume = None if fresh else self.resume_id()
                cmd = build_command(claude, model=sig[1], mcp_config_path=str(self._mcp_path),
                                    system_prompt=sig[3], resume_id=resume, effort=sig[2], live=True)
                try:
                    live = self._live = LiveSession(cmd, str(self._workdir), sig, bool(resume))
                except OSError:
                    return None
            return live

    def warm(self) -> None:
        """Open the session ahead of time so the first task starts quickly.
        Safe to call often (it does nothing when the session is ready)."""
        if self._live_enabled() and not self._busy:
            self._ensure_live()

    def inject(self, text: str, context: dict | None = None) -> bool:
        """Give the running task a new message from the user (a change of
        plan). Returns False when nothing is running or it could not be sent."""
        live = self._live
        if not (self._busy and live is not None and live.alive and not self._stopping):
            return False
        self._injected = True
        return live.send("The user just said (while you were working): " + text.strip())

    def run(
        self,
        task: str,
        on_event: Callable[[Event], None],
        context: dict | None = None,
    ) -> None:
        """Run one task, blocking until it finishes. Call from a worker thread."""
        with self._lock:
            if self._busy:
                on_event(Event("error", "A task is already running."))
                return
            self._busy = True
            self._stopping = False
        try:
            self._run(task, on_event, context)
        finally:
            with self._lock:
                self._proc = None
                self._busy = False
            self._last_finished = self._clock()

    # -- internals ------------------------------------------------------------

    def _emit(self, on_event: Callable[[Event], None], ev: Event) -> None:
        try:
            on_event(ev)
        except Exception:  # a UI callback must never kill the worker
            pass

    def _run(self, task: str, on_event: Callable[[Event], None], context: dict | None) -> None:
        from claudedive import prompts

        claude = find_claude(self.settings)
        if not claude:
            self._emit(on_event, Event(
                "error",
                "Claude Code (`claude`) was not found. Install it from "
                "https://claude.com/claude-code or set its path in Settings.",
            ))
            return

        ctx = dict(context or {})
        custom = getattr(self.settings, "custom_instructions", "") or ""
        if custom and not ctx.get("custom_instructions"):
            ctx["custom_instructions"] = custom
        prompt = prompts.build_task(task, ctx)
        model = getattr(self.settings, "model", "") or DEFAULT_MODEL

        if self._live_enabled():
            outcome = self._run_live(prompt, model, on_event)
            if outcome != "fallback":
                return
        resume = self.resume_id()
        outcome = self._attempt(claude, model, prompt, resume, on_event)
        if outcome == "resume_failed" and not self._stopping:
            # The old session could not be continued: start a new one.
            self.reset_session()
            self._attempt(claude, model, prompt, None, on_event)

    def _run_live(self, prompt: str, model: str, on_event: Callable[[Event], None],
                  retried: bool = False) -> str:
        """Run one task in the open session. Returns "ok", "error", "stopped",
        or "fallback" when the session could not be used at all."""
        live = self._ensure_live()
        if live is None:
            return "fallback"
        was_resumed = live.resumed and not live.used
        live.drain()
        self._injected = False
        self._emit(on_event, Event("start", "", {"resumed": live.used or live.resumed,
                                                  "model": model, "live": True}))
        if not live.send(prompt):
            live.close()
            if retried:
                return "fallback"
            return self._run_live(prompt, model, on_event, retried=True)

        while True:
            ev = live.events.get()
            if ev is None:                      # the process ended
                if live.parser.session_id:
                    self._session_id = live.parser.session_id
                with self._live_lock:
                    if self._live is live:
                        self._live = None
                if self._stopping:
                    self._emit(on_event, Event("stopped", "Stopped."))
                    return "stopped"
                err = "\n".join(live.stderr_tail).strip()
                if was_resumed and not retried and _looks_like_resume_failure(err):
                    self.reset_session()
                    return self._run_live(prompt, model, on_event, retried=True)
                if live.parser.auth_error or _is_auth_error({"result": err}):
                    self._emit(on_event, Event("error", AUTH_HINT, {"auth": True}))
                    return "error"
                msg = err.splitlines()[-1] if err else "Claude Code stopped unexpectedly."
                self._emit(on_event, Event("error", msg))
                return "error"
            if ev.kind == "init":
                continue
            is_result = ev.kind in ("done", "error") and "num_turns" in (ev.data or {})
            if not is_result:
                self._emit(on_event, ev)
                if ev.kind == "error":          # the tool server failed to start
                    live.close()
                    return "error"
                continue
            if live.parser.session_id:
                self._session_id = live.parser.session_id
            if was_resumed and not retried and ev.kind == "error" \
                    and result_is_resume_failure(live.parser.result):
                live.close()
                self.reset_session()
                return self._run_live(prompt, model, on_event, retried=True)
            if self._injected and ev.kind == "done":
                # A message sent at the very end may start one more turn.
                self._injected = False
                try:
                    nxt = live.events.get(timeout=1.0)
                except queue.Empty:
                    nxt = Event("none")
                if nxt is not None and nxt.kind == "init":
                    if ev.text.strip():
                        self._emit(on_event, Event("text", ev.text))
                    continue
                if nxt is None:
                    live.events.put(None)
            if self._stopping:
                self._emit(on_event, Event("stopped", "Stopped."))
                return "stopped"
            self._emit(on_event, ev)
            return "ok" if ev.kind == "done" else "error"

    def _attempt(
        self,
        claude: str,
        model: str,
        prompt: str,
        resume: str | None,
        on_event: Callable[[Event], None],
    ) -> str:
        """One ``claude -p`` run. Returns "ok", "error", "stopped" or "resume_failed"."""
        cmd = build_command(
            claude,
            model=model,
            mcp_config_path=str(self._mcp_path),
            system_prompt=_system_prompt(),
            resume_id=resume,
            effort=str(getattr(self.settings, "effort", "") or ""),
        )
        kwargs: dict[str, Any] = {}
        if os.name == "nt":
            kwargs["creationflags"] = (
                getattr(subprocess, "CREATE_NO_WINDOW", 0)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            )
        else:
            kwargs["start_new_session"] = True

        try:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=str(self._workdir),
                env=child_env(),
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                **kwargs,
            )
        except OSError as exc:
            self._emit(on_event, Event("error", f"Could not start Claude Code: {exc}"))
            return "error"

        with self._lock:
            self._proc = proc
            if self._stopping:
                kill_tree(proc)

        self._emit(on_event, Event("start", "", {"resumed": bool(resume), "model": model}))

        stderr_tail: deque[str] = deque(maxlen=40)

        def drain_stderr() -> None:
            assert proc.stderr is not None
            for line in proc.stderr:
                stderr_tail.append(line.rstrip())

        t_err = threading.Thread(target=drain_stderr, daemon=True)
        t_err.start()

        try:
            assert proc.stdin is not None
            proc.stdin.write(prompt)
            proc.stdin.close()
        except (OSError, ValueError):
            pass

        parser = StreamParser()
        final: Event | None = None
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                for ev in parser.feed(line):
                    if ev.kind in ("done", "error") and parser.result is not None:
                        final = ev
                        continue
                    self._emit(on_event, ev)
        except (OSError, ValueError):
            pass
        proc.wait()
        t_err.join(timeout=2)

        if parser.session_id:
            self._session_id = parser.session_id

        if self._stopping:
            self._emit(on_event, Event("stopped", "Stopped."))
            return "stopped"

        if final is not None:
            if resume and final.kind == "error" and result_is_resume_failure(parser.result):
                return "resume_failed"
            self._emit(on_event, final)
            return "ok" if final.kind == "done" else "error"

        err = "\n".join(stderr_tail).strip()
        if resume and _looks_like_resume_failure(err):
            return "resume_failed"
        if parser.auth_error or _is_auth_error({"result": err}):
            self._emit(on_event, Event("error", AUTH_HINT, {"auth": True}))
            return "error"
        msg = err.splitlines()[-1] if err else f"Claude Code exited with code {proc.returncode}."
        self._emit(on_event, Event("error", msg, {"returncode": proc.returncode}))
        return "error"

    def close(self) -> None:
        """Close the open session (if any)."""
        with self._live_lock:
            live, self._live = self._live, None
        if live is not None:
            live.close()

    def _cleanup(self) -> None:
        proc = self._proc
        if proc is not None:
            kill_tree(proc)
        self.close()
        shutil.rmtree(self._root, ignore_errors=True)


def _looks_like_resume_failure(stderr: str) -> bool:
    low = stderr.lower()
    return "no conversation found" in low or ("session" in low and "not found" in low)


def result_is_resume_failure(result: dict | None) -> bool:
    """True if a ``result`` line says the session to resume does not exist."""
    if not result or not result.get("is_error"):
        return False
    if result.get("num_turns"):
        return False
    texts = [str(result.get("result") or "")]
    errors = result.get("errors")
    if isinstance(errors, list):
        texts += [str(e) for e in errors]
    return any(_looks_like_resume_failure(t) for t in texts)


def _system_prompt() -> str:
    from claudedive import prompts

    return prompts.SYSTEM
