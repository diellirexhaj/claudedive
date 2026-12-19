"""Local control channel between the ClaudeDive app and its MCP server.

The app runs :class:`ControlServer` (127.0.0.1 only, random port, bearer
token). The MCP server, launched by Claude Code, uses :class:`AppClient` to
animate the on-screen pointer, show captions, ask the user to confirm risky
steps and read the stop flag. Standard library only.
"""

from __future__ import annotations

import hmac
import json
import os
import secrets
import tempfile
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable

from . import config

RUNTIME_FILE_NAME = "runtime.json"
HOST = "127.0.0.1"
MAX_BODY = 64 * 1024

ENDPOINTS = ("pointer", "caption", "annotate", "clear", "confirm", "status", "state")

# What AppClient.call returns when no app is running (or it went away).
_DEGRADED: dict[str, dict] = {
    "pointer": {"ok": True},
    "caption": {"ok": True},
    "annotate": {"ok": True, "id": 0},
    "clear": {"ok": True},
    "state": {"ok": True},
    "status": {"stop": False, "user_active": False},
    "confirm": {"allowed": False},
}


def runtime_path() -> Path:
    return config.DATA_DIR / RUNTIME_FILE_NAME


def _degraded(name: str) -> dict:
    return dict(_DEGRADED.get(name, {"ok": False}))


class _Handler(BaseHTTPRequestHandler):
    server_version = "ClaudeDive"
    sys_version = ""
    protocol_version = "HTTP/1.1"

    # Silence the default stderr access log (the MCP side uses stdio).
    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return

    def _reply(self, code: int, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self) -> bool:
        expected = ("Bearer " + self.server.token).encode("utf-8")  # type: ignore[attr-defined]
        got = (self.headers.get("Authorization") or "").encode("utf-8", "replace")
        return hmac.compare_digest(got, expected)

    def do_GET(self) -> None:  # noqa: N802
        self._reply(405, {"error": "use POST"})

    def do_POST(self) -> None:  # noqa: N802
        # Reject anything that is not from this machine, before reading a byte.
        if self.client_address[0] != HOST:
            self._reply(403, {"error": "forbidden"})
            return
        if not self._authorized():
            self._reply(401, {"error": "unauthorized"})
            return
        name = self.path.split("?", 1)[0].strip("/")
        handlers: dict = self.server.handlers  # type: ignore[attr-defined]
        if name not in handlers:
            self._reply(404, {"error": "unknown endpoint"})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0 or length > MAX_BODY:
            self._reply(413, {"error": "bad length"})
            return
        try:
            raw = self.rfile.read(length) if length else b"{}"
            payload = json.loads(raw.decode("utf-8") or "{}")
            if not isinstance(payload, dict):
                raise ValueError("payload must be an object")
        except (ValueError, UnicodeDecodeError):
            self._reply(400, {"error": "bad json"})
            return
        try:
            result = handlers[name](payload)
        except Exception as exc:  # handler bug: report, keep serving
            self._reply(500, {"error": type(exc).__name__})
            return
        self._reply(200, result if isinstance(result, dict) else {"ok": True})


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False


class ControlServer:
    """App-side control server. ``handlers`` maps endpoint name to a callable."""

    def __init__(self, handlers: dict[str, Callable[[dict], dict]]):
        self.handlers = dict(handlers)
        self.token = secrets.token_urlsafe(32)
        self.port = 0
        self._httpd: _Server | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._httpd is not None:
            return
        httpd = _Server((HOST, 0), _Handler)  # port 0 = random free port
        httpd.handlers = self.handlers  # type: ignore[attr-defined]
        httpd.token = self.token  # type: ignore[attr-defined]
        self._httpd = httpd
        self.port = httpd.server_address[1]
        self._thread = threading.Thread(
            target=httpd.serve_forever, name="claudedive-ipc", kwargs={"poll_interval": 0.2}, daemon=True
        )
        self._thread.start()
        self._write_runtime()

    def stop(self) -> None:
        httpd, self._httpd = self._httpd, None
        if httpd is not None:
            httpd.shutdown()
            httpd.server_close()
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None
        self._remove_runtime()

    def _write_runtime(self) -> None:
        path = runtime_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        data = json.dumps({"port": self.port, "token": self.token, "pid": os.getpid()})
        fd, tmp = tempfile.mkstemp(prefix=".runtime-", suffix=".tmp", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(data)
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def _remove_runtime(self) -> None:
        path = runtime_path()
        try:
            info = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        # Only remove the file if it is ours (another instance may have replaced it).
        if isinstance(info, dict) and info.get("token") == self.token:
            try:
                path.unlink()
            except OSError:
                pass


class AppClient:
    """MCP-server-side client. Degrades to no-ops when no app is running."""

    def __init__(self, port: int = 0, token: str = "", connected: bool = False):
        self.port = port
        self.token = token
        self.connected = connected

    @classmethod
    def connect(cls) -> "AppClient":
        try:
            info = json.loads(runtime_path().read_text(encoding="utf-8"))
            port = int(info["port"])
            token = str(info["token"])
        except (OSError, ValueError, KeyError, TypeError):
            return cls()
        if not (0 < port < 65536) or not token:
            return cls()
        return cls(port, token, True)

    def call(self, name: str, payload: dict, timeout: float = 5.0) -> dict:
        if not self.connected:
            return _degraded(name)
        body = json.dumps(payload or {}).encode("utf-8")
        req = urllib.request.Request(
            f"http://{HOST}:{self.port}/{name}",
            data=body,
            method="POST",
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.token}"},
        )
        # Never route localhost traffic through a configured proxy.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8") or "{}")
                return data if isinstance(data, dict) else _degraded(name)
        except urllib.error.HTTPError:
            return _degraded(name)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            # Refused = the app is gone (stale runtime.json): stop trying.
            # A timeout keeps the connection; that one call just degrades.
            reason = getattr(exc, "reason", exc)
            if isinstance(reason, ConnectionRefusedError):
                self.connected = False
            return _degraded(name)
