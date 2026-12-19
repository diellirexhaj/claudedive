"""MCP tool tests. No real mouse, keyboard or app: the OS seams are faked."""

import asyncio
import io
import json
import sys
from pathlib import Path

import pytest
from mcp import Client, StdioServerParameters
from PIL import Image as PILImage

from claudedive import config, ipc, mcp_server
from claudedive.desktop import input as dinput
from claudedive.desktop import screen, windows

ROOT = Path(__file__).resolve().parents[1]

EXPECTED_TOOLS = {"screenshot", "click", "drag", "type_text", "press_keys", "scroll", "open_app",
                  "wait", "point_at", "annotate", "clear_annotations", "say",
                  "run_command", "list_windows", "focus_window", "read_window"}


def _jpeg(w=8, h=8):
    buf = io.BytesIO()
    PILImage.new("RGB", (w, h), (217, 119, 87)).save(buf, format="JPEG")
    return buf.getvalue()


class FakeApp:
    def __init__(self, status=None, allowed=True):
        self.connected = True
        self.calls = []
        self.status = status or {"stop": False, "user_active": False}
        self.allowed = allowed

    def call(self, name, payload, timeout=5.0):
        self.calls.append((name, payload))
        if name == "status":
            return dict(self.status)
        if name == "confirm":
            return {"allowed": self.allowed}
        if name == "annotate":
            return {"ok": True, "id": 3}
        return {"ok": True}

    def names(self):
        return [n for n, _ in self.calls]


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    shot = screen.Shot(jpeg=_jpeg(), width=800, height=450, scale=2.0, left=0, top=0)
    monkeypatch.setattr(screen, "capture", lambda max_width=1568: shot)
    monkeypatch.setattr(screen, "capture_small", lambda width=160: b"\x01" * 100)
    window = {"title": "Untitled - Notepad", "exe": "notepad.exe"}
    monkeypatch.setattr(windows, "active_window", lambda: dict(window))
    opened = []
    monkeypatch.setattr(windows, "open_target", lambda t: opened.append(t) or f"Started {t}")

    sent = []
    monkeypatch.setattr(dinput, "_send", lambda inputs: sent.extend(inputs))
    monkeypatch.setattr(dinput, "_get_cursor_pos", lambda: (11, 22))
    monkeypatch.setattr(dinput, "_virtual_screen", lambda: (0, 0, 1601, 901))
    monkeypatch.setattr(dinput, "_scan_code", lambda vk: 0)
    monkeypatch.setattr(dinput, "_sleep", lambda s: None)
    monkeypatch.setattr(dinput, "_dpi_done", True)
    monkeypatch.setattr(mcp_server, "_sleep", lambda s: None)
    monkeypatch.setattr(mcp_server, "_last_shot", None)
    monkeypatch.setattr(mcp_server, "_last_point", None)
    monkeypatch.setattr(mcp_server, "_client", None)

    app = FakeApp()
    monkeypatch.setattr(ipc.AppClient, "connect", classmethod(lambda cls: app))

    class Env:
        pass

    e = Env()
    e.app, e.sent, e.window, e.opened, e.shot = app, sent, window, opened, shot
    return e


def call(name, args=None):
    async def go():
        async with Client(mcp_server.server) as c:
            return await c.call_tool(name, args or {})
    return asyncio.run(go())


def texts(result):
    return [c.text for c in result.content if getattr(c, "type", "") == "text"]


def images(result):
    return [c for c in result.content if getattr(c, "type", "") == "image"]


def mouse_events(sent):
    return [i.mi for i in sent if i.type == dinput.INPUT_MOUSE]


def abs_xy(mi):
    return round(mi.dx * 1600 / 65535), round(mi.dy * 900 / 65535)


# ------------------------------------------------------------------ listing

def test_lists_all_tools():
    async def go():
        async with Client(mcp_server.server) as c:
            return await c.list_tools()
    tools = {t.name: t for t in asyncio.run(go()).tools}
    assert set(tools) == EXPECTED_TOOLS
    assert "never type passwords" in tools["type_text"].description.lower()
    props = tools["click"].input_schema["properties"]
    assert {"x", "y", "button", "double", "risky", "why"} <= set(props)


# ------------------------------------------------------------------ tools

def test_screenshot(env):
    r = call("screenshot")
    assert not r.is_error
    img = images(r)[0]
    assert img.mime_type == "image/jpeg"
    info = json.loads(texts(r)[0])
    assert info == {"width": 800, "height": 450,
                    "active_window": {"title": "Untitled - Notepad", "exe": "notepad.exe"}}


def test_click_sequence_and_restores_pointer(env):
    call("screenshot")
    r = call("click", {"x": 100, "y": 50})
    assert not r.is_error, texts(r)
    assert "Clicked" in texts(r)[0] and images(r)
    # status first, then pointer animation in real pixels (scale 2), no confirm
    assert env.app.names()[:2] == ["status", "pointer"]
    assert "confirm" not in env.app.names()
    assert env.app.calls[1][1] == {"x": 200, "y": 100, "action": "click"}
    ms = mouse_events(env.sent)
    assert abs_xy(ms[0]) == (200, 100)
    assert ms[1].dwFlags == dinput.MOUSEEVENTF_LEFTDOWN and ms[2].dwFlags == dinput.MOUSEEVENTF_LEFTUP
    assert abs_xy(ms[-1]) == (11, 22)  # user's pointer put back
    assert all(m.dwExtraInfo == dinput.INJECT_TAG for m in ms)


def test_double_and_right_click(env):
    call("click", {"x": 10, "y": 10, "double": True})
    downs = [m for m in mouse_events(env.sent) if m.dwFlags == dinput.MOUSEEVENTF_LEFTDOWN]
    assert len(downs) == 2
    env.sent.clear()
    call("click", {"x": 10, "y": 10, "button": "right"})
    assert any(m.dwFlags == dinput.MOUSEEVENTF_RIGHTDOWN for m in mouse_events(env.sent))
    assert env.app.calls[-1][1]["action"] == "right"


def test_stop_flag_does_nothing(env):
    env.app.status = {"stop": True, "user_active": False}
    r = call("click", {"x": 10, "y": 10})
    assert texts(r) == ["Stopped by the user"]
    assert env.sent == []
    assert env.app.names() == ["status"]


def test_user_active_waits_then_acts(env):
    seq = iter([{"stop": False, "user_active": True}, {"stop": False, "user_active": True}])
    orig = env.app.call

    def call_(name, payload, timeout=5.0):
        if name == "status":
            env.app.calls.append((name, payload))
            return next(seq, {"stop": False, "user_active": False})
        return orig(name, payload, timeout)
    env.app.call = call_
    r = call("click", {"x": 10, "y": 10})
    assert not r.is_error
    assert env.app.names().count("status") == 3
    assert env.sent


def test_risky_declined(env):
    env.app.allowed = False
    r = call("click", {"x": 10, "y": 10, "risky": True, "why": "Sends the email"})
    assert texts(r) == ["The user declined"]
    assert env.sent == []
    confirm = [p for n, p in env.app.calls if n == "confirm"][0]
    assert "Sends the email" in confirm["summary"]
    assert (confirm["x"], confirm["y"]) == (20, 20)


def test_risky_allowed(env):
    r = call("click", {"x": 10, "y": 10, "risky": True, "why": "Deletes the file"})
    assert not r.is_error
    assert env.app.names()[:3] == ["status", "confirm", "pointer"]
    assert env.sent


def test_confirm_risky_setting_off(env, tmp_path):
    config.save_settings(config.Settings(confirm_risky=False))
    r = call("press_keys", {"keys": "alt+f4"})
    assert "confirm" not in env.app.names()
    assert not r.is_error


def test_type_text_unicode(env):
    r = call("type_text", {"text": "hi \U0001F600\n"})
    assert not r.is_error
    keys = [i.ki for i in env.sent if i.type == dinput.INPUT_KEYBOARD]
    units = [k.wScan for k in keys if k.dwFlags == dinput.KEYEVENTF_UNICODE]
    assert units == [ord("h"), ord("i"), ord(" "), 0xD83D, 0xDE00]
    assert any(k.wVk == dinput.VK["enter"] for k in keys)
    assert all(k.dwExtraInfo == dinput.INJECT_TAG for k in keys)


def test_type_into_sign_in_window_needs_confirmation(env):
    env.window.update(title="Sign in - Google Accounts - Google Chrome", exe="chrome.exe")
    env.app.allowed = False
    r = call("type_text", {"text": "me@example.com"})
    assert texts(r) == ["The user declined"]
    assert env.sent == []


def test_submit_in_mail_needs_confirmation(env):
    env.window.update(title="Inbox - Outlook", exe="olk.exe")
    call("type_text", {"text": "Thanks!", "submit": True})
    assert "confirm" in env.app.names()


def test_press_keys(env):
    r = call("press_keys", {"keys": "ctrl + s, enter"})
    assert not r.is_error, texts(r)
    keys = [(i.ki.wVk, bool(i.ki.dwFlags & dinput.KEYEVENTF_KEYUP)) for i in env.sent]
    assert keys == [(0x11, False), (ord("S"), False), (ord("S"), True), (0x11, True),
                    (0x0D, False), (0x0D, True)]
    assert "confirm" not in env.app.names()


def test_press_keys_dangerous_asks(env):
    env.app.allowed = False
    assert texts(call("press_keys", {"keys": "alt+f4"})) == ["The user declined"]
    assert env.sent == []


def test_press_keys_unknown_key_is_error(env):
    r = call("press_keys", {"keys": "ctrl+notakey"})
    assert r.is_error
    assert env.sent == []


def test_scroll(env):
    call("scroll", {"x": 100, "y": 100, "direction": "down", "amount": 2})
    wheels = [m for m in mouse_events(env.sent) if m.dwFlags == dinput.MOUSEEVENTF_WHEEL]
    assert len(wheels) == 2
    assert all(m.mouseData == (-120) & 0xFFFFFFFF for m in wheels)
    assert abs_xy(mouse_events(env.sent)[-1]) == (11, 22)


def test_drag(env):
    call("drag", {"x1": 10, "y1": 10, "x2": 100, "y2": 50})
    ms = mouse_events(env.sent)
    assert abs_xy(ms[0]) == (20, 20)
    assert any(m.dwFlags == dinput.MOUSEEVENTF_LEFTUP for m in ms)
    assert abs_xy(ms[-1]) == (11, 22)


def test_out_of_bounds_is_error(env):
    call("screenshot")
    r = call("click", {"x": 5000, "y": 10})
    assert r.is_error
    assert env.sent == []


def test_open_app(env):
    r = call("open_app", {"target": "notepad"})
    assert env.opened == ["notepad"]
    assert images(r)
    env.app.allowed = False
    r = call("open_app", {"target": "powershell"})
    assert texts(r) == ["The user declined"]
    assert env.opened == ["notepad"]


def test_point_annotate_say_clear(env):
    call("screenshot")
    assert "Pointing" in texts(call("point_at", {"x": 50, "y": 60, "label": "Here"}))[0]
    assert ("pointer", {"x": 100, "y": 120, "action": "move"}) in env.app.calls
    r = call("annotate", {"shape": "box", "x": 10, "y": 10, "w": 20, "h": 5})
    assert "id 3" in texts(r)[0]
    ann = [p for n, p in env.app.calls if n == "annotate"][-1]
    assert (ann["x"], ann["y"], ann["w"], ann["h"]) == (20, 20, 40, 10)
    call("say", {"text": "Found it"})
    assert ("caption", {"text": "Found it"}) in env.app.calls
    call("clear_annotations")
    assert env.app.names()[-1] == "clear"
    assert env.sent == []  # none of these touch the real input


def test_wait(env):
    r = call("wait", {"seconds": 0.01})
    assert images(r)


def test_works_without_app(env, monkeypatch):
    monkeypatch.setattr(ipc.AppClient, "connect", classmethod(lambda cls: ipc.AppClient()))
    assert not call("click", {"x": 1, "y": 1}).is_error  # safe step proceeds
    sent_before = len(env.sent)
    r = call("press_keys", {"keys": "alt+f4"})  # risky step: confirm degrades to "no"
    assert texts(r) == ["The user declined"]
    assert len(env.sent) == sent_before


# ------------------------------------------------------------------ helpers

def test_to_real():
    shot = screen.Shot(jpeg=b"", width=800, height=450, scale=2.4, left=-1920, top=0)
    assert screen.to_real(0, 0, shot) == (-1920, 0)
    assert screen.to_real(100, 100, shot) == (-1920 + 240, 240)
    assert screen.to_real(10_000, 10_000, shot)[0] < -1920 + 1920


def test_parse_chord():
    assert dinput.parse_chord("Shift+Ctrl+T") == [0x10, 0x11, ord("T")]
    assert dinput.parse_chord("esc") == [0x1B]
    assert dinput.parse_chord("win+r") == [0x5B, ord("R")]
    with pytest.raises(ValueError):
        dinput.parse_chord("ctrl+bogus")


def test_real_capture_smoke():
    shot = screen.capture(640)
    assert shot.jpeg[:2] == b"\xff\xd8"
    assert 0 < shot.width <= 640 and shot.height > 0
    assert shot.scale >= 1.0
    assert len(screen.capture_small()) > 0


# ------------------------------------------------------------------ stdio

def test_stdio_server_lists_tools():
    params = StdioServerParameters(
        command=sys.executable,
        args=["-c", "from claudedive.mcp_server import main; main()"],
        cwd=str(ROOT),
    )

    async def go():
        async with Client(params) as c:
            return await c.list_tools()
    names = {t.name for t in asyncio.run(asyncio.wait_for(go(), 60)).tools}
    assert names == EXPECTED_TOOLS
