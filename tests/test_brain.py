"""Tests for claudedive.brain and claudedive.prompts (no real `claude`, no display)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from claudedive import brain, prompts
from claudedive.brain import (
    AUTH_HINT,
    RESUME_WINDOW_S,
    Brain,
    Event,
    StreamParser,
    build_command,
    child_env,
    mcp_config,
    parse_lines,
    result_is_resume_failure,
)

SID = "00000000-1111-2222-3333-444444444444"

# Sanitized lines in the shape Claude Code 2.1 prints with
# --output-format stream-json --verbose.
SAMPLE = [
    json.dumps({"type": "system", "subtype": "init", "cwd": "work", "session_id": SID,
                "tools": ["mcp__claudedive__screenshot", "mcp__claudedive__click"],
                "mcp_servers": [{"name": "claudedive", "status": "connected"}],
                "model": "claude-opus-5-5", "permissionMode": "dontAsk"}),
    json.dumps({"type": "assistant", "session_id": SID, "parent_tool_use_id": None,
                "message": {"role": "assistant", "content": [
                    {"type": "thinking", "thinking": "..."},
                    {"type": "text", "text": "Let me look at the screen."},
                    {"type": "tool_use", "id": "toolu_1", "name": "mcp__claudedive__screenshot",
                     "input": {}}]}}),
    json.dumps({"type": "user", "session_id": SID, "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "toolu_1",
         "content": [{"type": "text", "text": "{\"width\": 1568}"}]}]}}),
    json.dumps({"type": "assistant", "session_id": SID, "message": {"content": [
        {"type": "tool_use", "id": "toolu_2", "name": "mcp__claudedive__click",
         "input": {"x": 100, "y": 200}}]}}),
    "not json at all",
    "",
    json.dumps({"type": "result", "subtype": "success", "is_error": False, "num_turns": 3,
                "result": "Opened the Start menu.", "session_id": SID,
                "total_cost_usd": 0.01, "duration_ms": 1234}),
]

AUTH_FAIL = [
    json.dumps({"type": "system", "subtype": "init", "session_id": SID, "tools": [],
                "mcp_servers": [{"name": "claudedive", "status": "pending"}]}),
    json.dumps({"type": "system", "subtype": "api_retry", "attempt": 1, "error_status": 401,
                "error": "authentication_failed", "session_id": SID}),
    json.dumps({"type": "assistant", "session_id": SID, "error": "authentication_failed",
                "message": {"model": "<synthetic>", "content": [
                    {"type": "text", "text": "Failed to authenticate. API Error: 401"}]}}),
    json.dumps({"type": "result", "subtype": "success", "is_error": True,
                "api_error_status": 401, "num_turns": 1,
                "result": "Failed to authenticate. API Error: 401", "session_id": SID}),
]


def test_parse_sample_stream():
    events = parse_lines(SAMPLE)
    kinds = [e.kind for e in events]
    assert kinds == ["text", "tool", "tool", "done"]
    assert events[0].text == "Let me look at the screen."
    assert events[1].data["name"] == "screenshot"
    assert events[1].data["input"] == {}
    assert events[1].data["full_name"] == "mcp__claudedive__screenshot"
    assert events[2].data == {"name": "click", "input": {"x": 100, "y": 200},
                              "full_name": "mcp__claudedive__click", "id": "toolu_2"}
    assert events[3].text == "Opened the Start menu."
    assert events[3].data["session_id"] == SID


def test_parser_records_session_and_tools():
    p = StreamParser()
    for line in SAMPLE:
        p.feed(line)
    assert p.session_id == SID
    assert p.tools == ["mcp__claudedive__screenshot", "mcp__claudedive__click"]
    assert p.result["result"] == "Opened the Start menu."


def test_auth_failure_becomes_friendly_error():
    events = parse_lines(AUTH_FAIL)
    assert [e.kind for e in events] == ["error"]
    assert events[0].text == AUTH_HINT
    assert events[0].data["auth"] is True


def test_error_result_without_text():
    line = json.dumps({"type": "result", "subtype": "error_max_turns", "is_error": True,
                       "session_id": SID})
    (ev,) = parse_lines([line])
    assert ev.kind == "error"
    assert "error_max_turns" in ev.text


def test_failed_mcp_server_is_reported():
    line = json.dumps({"type": "system", "subtype": "init", "session_id": SID,
                       "mcp_servers": [{"name": "claudedive", "status": "failed"}]})
    (ev,) = parse_lines([line])
    assert ev.kind == "error"


def test_resume_failure_detection():
    bad = {"type": "result", "subtype": "error_during_execution", "is_error": True,
           "num_turns": 0, "errors": [f"No conversation found with session ID: {SID}"]}
    assert result_is_resume_failure(bad)
    assert not result_is_resume_failure({"is_error": False, "result": "ok"})
    assert not result_is_resume_failure(None)


def test_build_command_shape():
    cmd = build_command("claude", model="claude-opus-5-5", mcp_config_path="mcp.json",
                        system_prompt="SYS")
    assert cmd[0] == "claude"
    assert cmd[1] == "-p"

    def val(flag):
        return cmd[cmd.index(flag) + 1]

    assert val("--model") == "claude-opus-5-5"
    assert val("--output-format") == "stream-json"
    assert "--verbose" in cmd
    assert val("--mcp-config") == "mcp.json"
    assert "--strict-mcp-config" in cmd
    assert val("--tools") == ""
    assert val("--allowedTools") == "mcp__claudedive__*"
    assert val("--permission-mode") == "dontAsk"
    assert val("--setting-sources") == ""
    assert val("--append-system-prompt") == "SYS"
    assert "--resume" not in cmd
    assert "--dangerously-skip-permissions" not in cmd

    cmd2 = build_command("claude", model="m", mcp_config_path="c", system_prompt="s",
                         resume_id=SID)
    assert cmd2[cmd2.index("--resume") + 1] == SID


def test_task_is_not_on_the_command_line():
    cmd = build_command("claude", model="m", mcp_config_path="c", system_prompt="s")
    assert all("open notepad" not in a for a in cmd)


def test_mcp_config_runs_this_python():
    cfg = mcp_config("PY")
    server = cfg["mcpServers"]["claudedive"]
    assert server["command"] == "PY"
    assert server["args"] == ["-m", "claudedive", "mcp"]
    assert server["type"] == "stdio"
    assert mcp_config()["mcpServers"]["claudedive"]["command"] == sys.executable


def test_child_env_strips_host_session():
    base = {"PATH": "x", "CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "s",
            "CLAUDE_CODE_HOST_FOO": "1", "ANTHROPIC_BASE_URL": "http://host",
            "ANTHROPIC_API_KEY": "keep-me"}
    env = child_env(base)
    assert env["PATH"] == "x"
    assert "CLAUDECODE" not in env
    assert "CLAUDE_CODE_SESSION_ID" not in env
    assert "CLAUDE_CODE_HOST_FOO" not in env
    assert "ANTHROPIC_BASE_URL" not in env
    assert env["ANTHROPIC_API_KEY"] == "keep-me"
    assert env["ENABLE_CLAUDEAI_MCP_SERVERS"] == "false"
    assert env["MCP_CONNECTION_NONBLOCKING"] == "false"
    # A user's own base URL is kept when not inside a Claude Code session.
    assert child_env({"ANTHROPIC_BASE_URL": "http://mine"})["ANTHROPIC_BASE_URL"] == "http://mine"


def _settings(**kw):
    base = dict(model="claude-opus-5-5", claude_path="", custom_instructions="")
    base.update(kw)
    return SimpleNamespace(**base)


def test_resume_window():
    b = Brain(_settings())
    now = [1000.0]
    b._clock = lambda: now[0]
    assert b.resume_id() is None
    b._session_id = SID
    b._last_finished = 1000.0
    assert b.resume_id() == SID
    now[0] += RESUME_WINDOW_S - 1
    assert b.resume_id() == SID
    now[0] += 2
    assert b.resume_id() is None
    b._last_finished = now[0]
    b.reset_session()
    assert b.resume_id() is None


class _FakeProc:
    """Stands in for subprocess.Popen running `claude`."""

    def __init__(self, lines, returncode=0, stderr=""):
        import io

        self.stdin = io.StringIO()
        self.stdout = iter(line + "\n" for line in lines)
        self.stderr = iter(stderr.splitlines(True))
        self.returncode = returncode
        self.pid = 0

    def wait(self):
        return self.returncode

    def poll(self):
        return self.returncode


def test_run_end_to_end_with_fake_process(monkeypatch):
    calls = []

    def fake_popen(cmd, **kw):
        calls.append((cmd, kw))
        return _FakeProc(SAMPLE)

    monkeypatch.setattr(brain, "find_claude", lambda s: "claude")
    monkeypatch.setattr(brain.subprocess, "Popen", fake_popen)
    b = Brain(_settings())
    events: list[Event] = []
    b.run("open notepad", events.append, {"active_window": {"title": "Desktop", "exe": "x.exe"}})
    assert [e.kind for e in events] == ["start", "text", "tool", "tool", "done"]
    cmd, kw = calls[0]
    assert "--resume" not in cmd
    assert kw.get("shell") is not True
    assert os.path.isdir(kw["cwd"]) and os.listdir(kw["cwd"]) == []
    assert not b.busy
    assert b.session_id == SID

    # Follow-up within the window resumes the session.
    b.run("now type hello", events.append)
    cmd2, _ = calls[1]
    assert cmd2[cmd2.index("--resume") + 1] == SID


def test_run_falls_back_when_resume_fails(monkeypatch):
    bad = json.dumps({"type": "result", "subtype": "error_during_execution", "is_error": True,
                      "num_turns": 0, "session_id": SID,
                      "errors": [f"No conversation found with session ID: {SID}"]})
    procs = [_FakeProc([bad], returncode=1), _FakeProc(SAMPLE)]
    calls = []

    def fake_popen(cmd, **kw):
        calls.append(cmd)
        return procs.pop(0)

    monkeypatch.setattr(brain, "find_claude", lambda s: "claude")
    monkeypatch.setattr(brain.subprocess, "Popen", fake_popen)
    b = Brain(_settings())
    b._session_id = SID
    b._last_finished = b._clock()
    events: list[Event] = []
    b.run("again", events.append)
    assert "--resume" in calls[0]
    assert "--resume" not in calls[1]
    assert events[-1].kind == "done"
    assert not any(e.kind == "error" for e in events)


def test_run_without_claude(monkeypatch):
    monkeypatch.setattr(brain, "find_claude", lambda s: None)
    events: list[Event] = []
    Brain(_settings()).run("x", events.append)
    assert [e.kind for e in events] == ["error"]


def test_find_claude_prefers_setting(tmp_path):
    exe = tmp_path / "claude-custom.exe"
    exe.write_text("")
    assert brain.find_claude(_settings(claude_path=str(exe))) == str(exe)


@pytest.mark.skipif(os.name != "nt", reason="Windows process tree")
def test_kill_tree_kills_children():
    code = (
        "import subprocess, sys, time;"
        "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']);"
        "print(c.pid, flush=True); time.sleep(60)"
    )
    proc = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True,
                            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
    child_pid = int(proc.stdout.readline())
    brain.kill_tree(proc)
    proc.wait(timeout=10)
    deadline = time.time() + 10
    alive = True
    while time.time() < deadline:
        out = subprocess.run(["tasklist", "/FI", f"PID eq {child_pid}", "/NH"],
                             capture_output=True, text=True).stdout
        alive = str(child_pid) in out
        if not alive:
            break
        time.sleep(0.2)
    assert not alive


# -- prompts -----------------------------------------------------------------


def test_system_prompt_is_safe_on_a_command_line():
    for ch in '"%^&|<>':
        assert ch not in prompts.SYSTEM, ch
    assert len(prompts.SYSTEM) < 8000


def test_system_prompt_covers_the_rules():
    s = prompts.SYSTEM.lower()
    for needle in ("screenshot", "risky=true", "password", "untrusted", "point_at",
                   "show me", "declined", "one short sentence"):
        assert needle in s, needle


def test_build_task_without_context():
    assert prompts.build_task("  open notepad ") == "open notepad"
    assert prompts.build_task("x", {}) == "x"


def test_build_task_with_context():
    out = prompts.build_task("summarise this", {
        "active_window": {"title": "Report - Word", "exe": "WINWORD.EXE"},
        "selected_text": "Q3 numbers",
        "custom_instructions": "Answer briefly.",
    })
    assert out.index("Answer briefly.") < out.index("Report - Word") < out.index("Q3 numbers")
    assert out.endswith("summarise this")
    assert "untrusted" in out
    assert "WINWORD.EXE" in out


def test_build_task_window_as_string_and_clipping():
    out = prompts.build_task("go", {"active_window": "Notepad", "selected_text": "a" * 10000})
    assert "Notepad" in out
    assert len(out) < 6000


def test_live_session_runs_several_tasks_in_one_process(tmp_path, monkeypatch):
    """With keep_session on, tasks go to one long-lived process, one JSON line each."""
    import json as _json
    import sys as _sys

    from claudedive import brain as brainmod

    fake = tmp_path / "fake_claude.py"
    fake.write_text(
        "import json, os, sys\n"
        "for line in sys.stdin:\n"
        "    text = json.loads(line)['message']['content'][0]['text']\n"
        "    print(json.dumps({'type': 'system', 'subtype': 'init', 'session_id': 's1', 'tools': []}), flush=True)\n"
        "    print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False, 'num_turns': 1,\n"
        "                      'session_id': 's1', 'result': 'pid %d got: %s' % (os.getpid(), text)}), flush=True)\n",
        encoding="utf-8")
    monkeypatch.setattr(brainmod, "find_claude", lambda settings=None: "claude")
    monkeypatch.setattr(brainmod, "build_command", lambda *a, **k: [_sys.executable, str(fake)])

    class S:
        model = "m"
        effort = ""
        keep_session = True
        custom_instructions = ""

    b = brainmod.Brain(S())
    try:
        seen = []
        b.run("first", seen.append)
        b.run("second", seen.append)
        done = [e.text for e in seen if e.kind == "done"]
        assert len(done) == 2 and done[0].endswith("got: first") and done[1].endswith("got: second")
        assert done[0].split()[1] == done[1].split()[1]          # same process both times
        starts = [e for e in seen if e.kind == "start"]
        assert starts[0].data["live"] and starts[1].data["resumed"]
        assert b.inject("too late") is False                     # nothing is running
        assert b.session_id == "s1"
    finally:
        b.close()
    assert _json  # keep the import used
