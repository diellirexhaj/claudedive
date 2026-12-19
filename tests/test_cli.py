"""Tests for claudedive.cli (no real `claude`, no display, no microphone needed)."""

from __future__ import annotations

import sys
import types
from pathlib import Path

import pytest

from claudedive import cli
from claudedive.brain import Event


def test_parse_no_command():
    args = cli.build_parser().parse_args([])
    assert args.command is None


def test_parse_run():
    args = cli.build_parser().parse_args(["run", "open", "notepad", "--model", "m", "--json"])
    assert args.command == "run"
    assert args.task == ["open", "notepad"]
    assert args.model == "m"
    assert args.json is True


def test_parse_run_quoted():
    args = cli.build_parser().parse_args(["run", "open notepad and type hi"])
    assert args.task == ["open notepad and type hi"]


def test_parse_doctor_and_mcp():
    p = cli.build_parser()
    assert p.parse_args(["doctor"]).offline is False
    assert p.parse_args(["doctor", "--offline"]).offline is True
    assert p.parse_args(["mcp"]).command == "mcp"


def test_version(capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(["--version"])
    assert exc.value.code == 0
    assert "claudedive" in capsys.readouterr().out


def test_run_requires_task():
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["run"])


def test_no_command_starts_app(monkeypatch):
    called = {}
    fake = types.ModuleType("claudedive.app")
    fake.main = lambda: called.setdefault("app", True) and 0
    monkeypatch.setitem(sys.modules, "claudedive.app", fake)
    assert cli.main([]) == 0
    assert called["app"]


def test_mcp_command(monkeypatch):
    called = {}
    fake = types.ModuleType("claudedive.mcp_server")
    fake.main = lambda: called.setdefault("mcp", True) and None
    monkeypatch.setitem(sys.modules, "claudedive.mcp_server", fake)
    assert cli.main(["mcp"]) == 0
    assert called["mcp"]


def test_run_command_prints_events(monkeypatch, capsys):
    class FakeBrain:
        def __init__(self, settings):
            self.settings = settings

        def run(self, task, on_event, context=None):
            assert task == "open notepad"
            on_event(Event("start", "", {"resumed": False}))
            on_event(Event("tool", "open_app", {"name": "open_app", "input": {"target": "notepad"}}))
            on_event(Event("done", "Opened Notepad."))

        def stop(self):
            pass

    import claudedive.brain as brain_mod

    monkeypatch.setattr(brain_mod, "Brain", FakeBrain)
    monkeypatch.setattr(cli, "_app_running", lambda: False)
    monkeypatch.setattr(cli, "_load_settings",
                        lambda: types.SimpleNamespace(model="x", claude_path="",
                                                      custom_instructions=""))
    code = cli.main(["run", "open notepad"])
    out = capsys.readouterr()
    assert code == 0
    assert "open_app" in out.out
    assert "Done: Opened Notepad." in out.out
    assert "automatically denied" in out.err


def test_run_command_error_exit_code(monkeypatch, capsys):
    class FakeBrain:
        def __init__(self, settings):
            pass

        def run(self, task, on_event, context=None):
            on_event(Event("error", "boom"))

    import claudedive.brain as brain_mod

    monkeypatch.setattr(brain_mod, "Brain", FakeBrain)
    monkeypatch.setattr(cli, "_app_running", lambda: True)
    monkeypatch.setattr(cli, "_load_settings",
                        lambda: types.SimpleNamespace(model="x", claude_path="",
                                                      custom_instructions=""))
    assert cli.main(["run", "x"]) == 1
    assert "Error: boom" in capsys.readouterr().out


def test_format_event():
    assert cli.format_event(Event("start", "", {"resumed": False})) is None
    assert "resumed" in cli.format_event(Event("start", "", {"resumed": True}))
    assert cli.format_event(Event("stopped")) == "Stopped."
    long = cli.format_event(Event("tool", "type_text", {"name": "type_text",
                                                        "input": {"text": "a" * 500}}))
    assert len(long) < 300


def test_doctor_report(monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "_data_dir", lambda: tmp_path / ".claudedive")
    monkeypatch.setattr(cli, "_load_settings",
                        lambda: types.SimpleNamespace(model="x", claude_path="",
                                                      custom_instructions="", stt_model="m"))
    monkeypatch.setattr(cli, "check_claude", lambda s: (cli.Check("Claude Code installed", True, "v"), "claude"))
    monkeypatch.setattr(cli, "check_signed_in", lambda c: cli.Check("Claude Code signed in", True))
    monkeypatch.setattr(cli, "check_live", lambda c: pytest.fail("live check must be skipped"))
    monkeypatch.setattr(cli, "check_microphone", lambda: cli.Check("Microphone", False, required=False))
    monkeypatch.setattr(cli, "check_screen", lambda: cli.Check("Screen capture", True))
    monkeypatch.setattr(cli, "check_windows", lambda: cli.Check("Windows", True))
    lines: list[str] = []
    code = cli.run_doctor(offline=True, out=lines.append)
    text = "\n".join(lines)
    assert code == 0
    assert "[WARN] Microphone" in text
    assert "[PASS] Data folder writable" in text
    assert "[WARN] Speech model downloaded" in text


def test_doctor_fails_without_claude(monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "_data_dir", lambda: tmp_path)
    monkeypatch.setattr(cli, "check_claude", lambda s: (cli.Check("Claude Code installed", False), None))
    monkeypatch.setattr(cli, "check_microphone", lambda: cli.Check("Microphone", True, required=False))
    monkeypatch.setattr(cli, "check_screen", lambda: cli.Check("Screen capture", True))
    lines: list[str] = []
    assert cli.run_doctor(offline=True, out=lines.append) == 1
    assert any(line.startswith("[FAIL] Claude Code installed") for line in lines)


def test_speech_model_dir(tmp_path):
    s = types.SimpleNamespace(stt_model="vosk-test")
    assert cli.speech_model_dir(s, tmp_path) is None
    d = tmp_path / "models" / "vosk-test"
    d.mkdir(parents=True)
    (d / "conf").write_text("x")
    assert cli.speech_model_dir(s, tmp_path) == d


def test_data_dir_check(tmp_path):
    assert cli.check_data_dir(tmp_path / "new").ok


def test_launcher_status_and_stale_runtime(tmp_path, monkeypatch):
    import json

    from claudedive import config, launcher

    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    assert launcher.running_pid() == 0
    (tmp_path / "runtime.json").write_text(json.dumps({"port": 1, "token": "t", "pid": 999999999}))
    assert launcher.running_pid() == 0          # stale file, dead process
    import os
    (tmp_path / "runtime.json").write_text(json.dumps({"port": 1, "token": "t", "pid": os.getpid()}))
    assert launcher.running_pid() == os.getpid()


def test_control_window_builds(monkeypatch):
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from claudedive import control, launcher

    monkeypatch.setattr(launcher, "startup_enabled", lambda: False)
    monkeypatch.setattr(launcher, "running_pid", lambda: 0)
    app = QApplication.instance() or QApplication([])
    win = control.ControlWindow()
    assert win.btn_start.isEnabled() and not win.btn_stop.isEnabled()
    assert win.status.text() == "Not running"
    win._timer.stop()
    win.deleteLater()
    assert app is not None
