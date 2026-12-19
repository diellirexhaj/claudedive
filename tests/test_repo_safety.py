"""Tests for scripts/check_repo_safety.py.

Every key-, address- or path-looking value below is assembled at runtime from
harmless pieces, so this file itself never contains anything the checker
would flag.
"""

from __future__ import annotations

import importlib.util
import random
import string
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "check_repo_safety.py"

_spec = importlib.util.spec_from_file_location("check_repo_safety", SCRIPT)
crs = importlib.util.module_from_spec(_spec)
assert _spec.loader is not None
sys.modules["check_repo_safety"] = crs
_spec.loader.exec_module(crs)

_rng = random.Random(1234)


def rand(n: int, alphabet: str = string.ascii_letters + string.digits) -> str:
    # Guarantee a mix of letters and digits so the entropy rules see a key-like value.
    body = "".join(_rng.choice(alphabet) for _ in range(n - 2))
    return body + "7" + "q" if n >= 2 else body


def rules(text: str) -> set[str]:
    return {f.rule for f in crs.scan_text(text)}


def j(*parts: str) -> str:
    return "".join(parts)


# --- secrets -------------------------------------------------------------


@pytest.mark.parametrize(
    "value, rule",
    [
        (lambda: j("sk", "-ant-", "api03-", rand(40)), "anthropic-key"),
        (lambda: j("sk", "-proj-", rand(40)), "openai-key"),
        (lambda: j("gh", "p_", rand(36)), "github-token"),
        (lambda: j("gh", "o_", rand(36)), "github-token"),
        (lambda: j("github", "_pat_", rand(60)), "github-token"),
        (lambda: j("AK", "IA", rand(16, string.ascii_uppercase + string.digits).upper()), "aws-access-key"),
        (lambda: j("AI", "za", rand(35)), "google-api-key"),
        (lambda: j("xo", "xb-", rand(24)), "slack-token"),
        (lambda: j("-----BEGIN ", "RSA ", "PRIVATE", " KEY-----"), "private-key"),
        (lambda: j("Authorization: ", "Bea", "rer ", rand(40)), "bearer-token"),
    ],
)
def test_detects_key_patterns(value, rule):
    secret = value()
    found = crs.scan_text(f'config = "{secret}"', "x.py")
    assert rule in {f.rule for f in found}
    # The secret itself never appears in the report.
    for f in found:
        assert secret not in f.format()


def test_detects_high_entropy_assignment():
    line = j("api", "_key", ' = "', rand(32), '"')
    assert "secret-assignment" in rules(line)
    line = j("DB_PASS", "WORD", ": '", rand(24), "'")
    assert "secret-assignment" in rules(line)


@pytest.mark.parametrize(
    "line",
    [
        'token = secrets.token_urlsafe(32)',
        'api_key = "your-api-key-goes-here"',
        'password = "<your password>"',
        'headers = {"Authorization": f"Bearer {self.token}"}',
        'task-runner-with-a-very-long-name-here',
        'disk-' + "abcdefghijklmnopqrstuvwxyz0123",
        'from mcp.server import FastMCP',
    ],
)
def test_ignores_harmless_code(line):
    assert not {r for r in rules(line) if r != "public-ip"}


def test_redaction_hides_value():
    secret = j("sk", "-ant-", rand(50))
    out = crs.scan_text(f"k={secret}", "a.txt")[0].format()
    assert secret not in out and "redacted" in out


# --- e-mail --------------------------------------------------------------


def test_email_detection_and_allowlist():
    person = j("jane", ".doe", "@", "mail", "corp", ".io")
    assert "email" in rules(f"Contact: {person}")
    allowed = [
        j("12345+someone", "@users", ".noreply.github.com"),
        j("noreply", "@anthropic", ".com"),
        j("someone", "@example", ".com"),
        j("dev", "@host", ".test"),
        j("icon", "@2x", ".png"),
    ]
    for a in allowed:
        assert "email" not in rules(f"x {a} y"), a


# --- paths ---------------------------------------------------------------


def test_user_paths():
    win = j("C:", "\\", "Users", "\\", "alice", "\\project")
    assert "user-path" in rules(f'path = "{win}"')
    win_escaped = j("D:", "\\\\", "Users", "\\\\", "bob", "\\\\x")
    assert "user-path" in rules(win_escaped)
    assert "user-path" in rules(j("cd /", "home", "/carol/src"))
    assert "user-path" in rules(j("open /", "Users", "/dave/Desktop"))
    for ok in (
        j("C:", "\\", "Users", "\\", "<you>", "\\x"),
        j("C:", "\\", "Users", "\\", "%USERNAME%"),
        j("/", "home", "/runner/work"),
        "https://github.com/" + "Users/whatever",
    ):
        assert "user-path" not in rules(ok), ok


def test_user_path_detail_does_not_leak_name():
    name = j("zed", "kowalski")
    f = crs.scan_text(j("C:", "\\", "Users", "\\", name, "\\a"), "p.md")[0]
    assert name not in f.format()


# --- IPs -----------------------------------------------------------------


def test_ip_rules():
    found = crs.scan_text(j("server = ", "8.8", ".4.4"))
    assert [f.level for f in found if f.rule == "public-ip"] == ["warning"]
    for ok in ("127.0.0.1", "0.0.0.0", "192.168.1.20", "10.0.0.5", "172.16.3.4", "version 1.2.3.4.5"):
        assert "public-ip" not in rules(ok), ok


# --- allow marker ----------------------------------------------------------


def test_allow_marker():
    secret = j("gh", "p_", rand(36))
    assert rules(f"x = '{secret}'")
    assert not rules(f"x = '{secret}'  # safety" + ": allow")


# --- file rules --------------------------------------------------------------


def test_file_rules():
    def r(path, size=10, binary=False):
        return {f.rule for f in crs.check_file_rules(path, size, binary)}

    assert "large-file" in r("docs/img/big.png", 6 * 1024 * 1024)
    assert "binary-media" in r("recording.wav")
    assert "binary-media" in r("claudedive/voice/model.zip")
    assert "binary-media" in r("desktop.png")
    assert "binary-media" in r("tool.exe")
    assert "binary-media" in r("blob.dat", binary=True)
    assert not r("docs/img/pill-idle.png", binary=True)
    assert not r("claudedive/ui/assets/mascot.png", binary=True)
    assert "forbidden-file" in r(".env")
    assert "forbidden-file" in r("deploy/server.pem")
    assert "forbidden-file" in r("runtime.json")
    assert not r(".env.example")
    assert not r("claudedive/app.py")


def test_walk_mode_without_git(tmp_path):
    (tmp_path / ".gitignore").write_text("ignored_dir/\n", encoding="utf-8")
    (tmp_path / "ok.py").write_text("print('hi')\n", encoding="utf-8")
    (tmp_path / "leak.txt").write_text(j("key=", "gh", "p_", rand(36)) + "\n", encoding="utf-8")
    (tmp_path / "ignored_dir").mkdir()
    (tmp_path / "ignored_dir" / "x.txt").write_text(j("gh", "p_", rand(36)), encoding="utf-8")
    (tmp_path / ".venv").mkdir()
    (tmp_path / ".venv" / "y.txt").write_text(j("gh", "p_", rand(36)), encoding="utf-8")
    files, mode = crs.list_publishable_files(tmp_path)
    assert mode == "walk"
    assert sorted(files) == [".gitignore", "leak.txt", "ok.py"]
    findings = crs.scan_repo(tmp_path)
    assert [(f.path, f.rule) for f in findings] == [("leak.txt", "github-token")]
    assert crs.main(["--root", str(tmp_path), "--quiet"]) == 1


# --- the real repository -------------------------------------------------------


def test_repository_is_clean():
    findings = crs.scan_repo(ROOT)
    errors = [f.format() for f in findings if f.level == "error"]
    assert not errors, "\n".join(errors)


def test_script_runs_as_cli():
    proc = subprocess.run([sys.executable, str(SCRIPT), "--root", str(ROOT)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "0 error(s)" in proc.stdout
