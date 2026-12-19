#!/usr/bin/env python3
"""Pre-push safety check for the ClaudeDive repository.

Walks the files git would publish and fails if any of them look like they
contain something that should not be public:

* API keys and tokens (Anthropic, OpenAI, GitHub, AWS, Google, Slack,
  private key blocks, bearer tokens, high-entropy secret assignments)
* e-mail addresses (except GitHub noreply, the Anthropic noreply commit
  address and example domains)
* absolute paths that contain a real user name (Windows, Linux, macOS)
* files larger than 5 MB
* binary or media files (audio, video, archives, executables, model files,
  images) outside ``docs/img`` and ``claudedive/ui/assets``
* files that should never be committed (``.env``, ``*.pem``, ``runtime.json`` ...)

Public IPv4 literals are reported as warnings and do not fail the check
unless ``--strict`` is given.

A line that contains the marker ``safety: allow`` (for example
``# safety: allow``) is skipped.

Usage::

    python scripts/check_repo_safety.py [--root PATH] [--strict] [--quiet]

Exit code 0 = clean, 1 = problems found. Uses only the standard library.
"""

from __future__ import annotations

import argparse
import fnmatch
import ipaddress
import math
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

MAX_BYTES = 5 * 1024 * 1024
ALLOW_MARKER = "safety: allow"

# Folders where images and other binary assets are expected.
ASSET_DIRS = ("docs/img/", "claudedive/ui/assets/")

# Extensions that must not appear outside ASSET_DIRS.
MEDIA_EXTS = {
    # audio / video
    ".wav", ".mp3", ".ogg", ".flac", ".m4a", ".aac", ".wma", ".opus",
    ".mp4", ".mov", ".avi", ".mkv", ".webm",
    # archives
    ".zip", ".7z", ".rar", ".tar", ".gz", ".tgz", ".bz2", ".xz",
    # executables and native libraries
    ".exe", ".dll", ".msi", ".pyd", ".so", ".dylib",
    # model and data blobs
    ".bin", ".onnx", ".pt", ".pth", ".ckpt", ".safetensors", ".gguf",
    ".tflite", ".mdl", ".fst", ".carpa", ".h5", ".pkl", ".pickle",
    ".npy", ".npz", ".db", ".sqlite", ".sqlite3",
    # images (desktop screenshots must not leak into the repo)
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".tif", ".tiff",
    ".ico", ".heic",
}

# File names that should never be published, wherever they are.
FORBIDDEN_NAMES = (
    ".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "id_rsa", "id_rsa.*",
    "id_ed25519", "id_ed25519.*", "runtime.json", "settings.local.json",
    ".mcp.json", "credentials.json", ".netrc", ".pypirc",
)
FORBIDDEN_EXCEPTIONS = (".env.example", ".env.sample")

# Used only when the tree is not a git repository.
DEFAULT_IGNORES = (
    ".git", ".venv", "venv", "env", "__pycache__", "build", "dist", "*.egg-info",
    ".pytest_cache", ".mypy_cache", ".ruff_cache", "node_modules", "runs",
    "logs", "models", "vosk-model-*", "screenshots", ".claude", ".idea",
    ".vscode", "*.pyc",
)

# --------------------------------------------------------------------------
# Detectors
# --------------------------------------------------------------------------

SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("anthropic-key", re.compile(r"(?<![\w-])sk-ant-[A-Za-z0-9_\-]{20,}")),
    ("openai-key", re.compile(r"(?<![\w-])sk-(?!ant-)(?:proj-|svcacct-|admin-)?[A-Za-z0-9_\-]{20,}")),
    ("github-token", re.compile(r"(?<![\w])(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})")),
    ("aws-access-key", re.compile(r"(?<![A-Z0-9])(?:AKIA|ASIA)[0-9A-Z]{16}(?![A-Z0-9])")),
    ("google-api-key", re.compile(r"(?<![\w])AIza[0-9A-Za-z_\-]{35}")),
    ("slack-token", re.compile(r"(?<![\w])xox[abposr]-[A-Za-z0-9\-]{10,}")),
    ("private-key", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    ("bearer-token", re.compile(r"(?<![\w])[Bb]earer\s+([A-Za-z0-9._~+/\-]{20,}=*)")),
]

ASSIGN_RE = re.compile(
    r"(?i)([A-Za-z0-9_.\-]*(?:api[_\-]?key|secret|token|passwd|password|pwd|auth[_\-]?key|access[_\-]?key)[A-Za-z0-9_.\-]*)"
    r"[\"']?\s*(?::=|=>|[:=])\s*[\"']([^\"'\s]{16,})[\"']"
)

EMAIL_RE = re.compile(r"(?<![\w.+\-])([A-Za-z0-9._%+\-]+)@([A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,})(?![\w\-])")
EMAIL_ALLOWED_EXACT = {"noreply@anthropic.com"}
EMAIL_ALLOWED_DOMAINS = ("users.noreply.github.com", "example.com", "example.org", "example.net")
EMAIL_ALLOWED_TLDS = (".example", ".test", ".invalid", ".localhost")
# "icon@2x.png" and similar are file names, not addresses.
EMAIL_FILE_TLDS = {"png", "jpg", "jpeg", "gif", "svg", "webp", "ico", "py", "js", "ts", "json", "md", "txt", "css", "html"}

WIN_PATH_RE = re.compile(r"(?<![A-Za-z])[A-Za-z]:(?:\\\\|\\|/)+Users(?:\\\\|\\|/)+([^\\/\s\"'<>`|*?:;,)\]}]+)", re.IGNORECASE)
POSIX_PATH_RE = re.compile(r"(?<![\w.:~\-])/(home|Users)/([A-Za-z0-9._\-]+)")
PATH_PLACEHOLDERS = {
    "you", "user", "username", "name", "me", "yourname", "your-name", "your_name",
    "runner", "runneradmin", "public", "default", "all users", "example", "someone",
    "...", "%username%", "$env", "$user", "${user}", "$username", "foo", "bar",
}

IPV4_RE = re.compile(r"(?<![\w.])((?:\d{1,3}\.){3}\d{1,3})(?![\w.]*\d)")
IP_ALLOWED = {"127.0.0.1", "0.0.0.0"}

PLACEHOLDER_HINTS = ("your", "xxxx", "example", "changeme", "placeholder", "redacted", "dummy", "<", "{", "$", "...", "****")


@dataclass(frozen=True)
class Finding:
    path: str
    line: int  # 0 = whole file
    rule: str
    level: str  # "error" | "warning"
    detail: str

    def format(self) -> str:
        where = f"{self.path}:{self.line}" if self.line else self.path
        return f"{where}: {self.level}: [{self.rule}] {self.detail}"


def shannon_entropy(s: str) -> float:
    if not s:
        return 0.0
    counts: dict[str, int] = {}
    for ch in s:
        counts[ch] = counts.get(ch, 0) + 1
    n = len(s)
    return -sum(c / n * math.log2(c / n) for c in counts.values())


def redact(value: str) -> str:
    keep = 4 if len(value) > 8 else 1
    return f"{value[:keep]}...[redacted {len(value)} chars]"


def _looks_placeholder(value: str) -> bool:
    low = value.lower()
    return any(h in low for h in PLACEHOLDER_HINTS) or len(set(value)) <= 3


def _has_mixed(value: str) -> bool:
    return any(c.isdigit() for c in value) and any(c.isalpha() for c in value)


def scan_line(text: str, path: str = "<text>", lineno: int = 1) -> list[Finding]:
    """Scan one line of text. Returns findings (secret values redacted)."""
    if ALLOW_MARKER in text:
        return []
    out: list[Finding] = []
    seen_spans: list[tuple[int, int]] = []

    def add(rule: str, level: str, detail: str, span: tuple[int, int] | None = None) -> None:
        if span is not None:
            for a, b in seen_spans:
                if span[0] < b and a < span[1]:
                    return
            seen_spans.append(span)
        out.append(Finding(path, lineno, rule, level, detail))

    for rule, rx in SECRET_PATTERNS:
        for m in rx.finditer(text):
            value = m.group(1) if m.groups() else m.group(0)
            if rule == "private-key":
                add(rule, "error", "private key block", m.span())
                continue
            if rule in ("openai-key", "bearer-token"):
                if not _has_mixed(value) or _looks_placeholder(value) or shannon_entropy(value) < 3.3:
                    continue
            add(rule, "error", redact(value), m.span())

    for m in ASSIGN_RE.finditer(text):
        value = m.group(2)
        if _looks_placeholder(value) or not _has_mixed(value):
            continue
        if shannon_entropy(value) < 3.5:
            continue
        add("secret-assignment", "error", f"{m.group(1)} = {redact(value)}", m.span(2))

    for m in EMAIL_RE.finditer(text):
        local, domain = m.group(1), m.group(2).lower()
        addr = f"{local}@{domain}".lower()
        if addr in EMAIL_ALLOWED_EXACT:
            continue
        if any(domain == d or domain.endswith("." + d) for d in EMAIL_ALLOWED_DOMAINS):
            continue
        if domain.endswith(EMAIL_ALLOWED_TLDS) or domain.rsplit(".", 1)[-1] in EMAIL_FILE_TLDS:
            continue
        add("email", "error", f"{local[:1]}***@{domain}", m.span())

    for m in WIN_PATH_RE.finditer(text):
        name = m.group(1).strip()
        if name.lower() in PATH_PLACEHOLDERS or name.startswith(("%", "$", "{")):
            continue
        add("user-path", "error", "absolute Windows user path (user name redacted)", m.span())
    for m in POSIX_PATH_RE.finditer(text):
        name = m.group(2)
        if name.lower() in PATH_PLACEHOLDERS or name.lower() == "shared":
            continue
        add("user-path", "error", f"absolute /{m.group(1)}/ path (user name redacted)", m.span())

    for m in IPV4_RE.finditer(text):
        ip = m.group(1)
        if ip in IP_ALLOWED:
            continue
        try:
            addr = ipaddress.IPv4Address(ip)
        except ValueError:
            continue
        if addr.is_global:
            add("public-ip", "warning", f"public IPv4 literal {ip}", m.span())
    return out


def scan_text(text: str, path: str = "<text>") -> list[Finding]:
    findings: list[Finding] = []
    for i, line in enumerate(text.splitlines(), start=1):
        findings.extend(scan_line(line, path, i))
    return findings


def check_file_rules(relpath: str, size: int, is_binary: bool) -> list[Finding]:
    """Rules that depend on the file name, size and type, not its content."""
    rel = relpath.replace("\\", "/")
    name = rel.rsplit("/", 1)[-1]
    out: list[Finding] = []
    if size > MAX_BYTES:
        out.append(Finding(rel, 0, "large-file", "error", f"{size / 1048576:.1f} MB (limit 5 MB)"))
    if name not in FORBIDDEN_EXCEPTIONS and any(fnmatch.fnmatch(name, p) for p in FORBIDDEN_NAMES):
        out.append(Finding(rel, 0, "forbidden-file", "error", "this kind of file must not be published"))
    in_assets = rel.startswith(ASSET_DIRS)
    ext = os.path.splitext(name)[1].lower()
    if not in_assets:
        if ext in MEDIA_EXTS:
            out.append(Finding(rel, 0, "binary-media", "error", f"{ext} file outside {' / '.join(d.rstrip('/') for d in ASSET_DIRS)}"))
        elif is_binary:
            out.append(Finding(rel, 0, "binary-media", "error", "binary file outside the asset folders"))
    return out


# --------------------------------------------------------------------------
# File discovery
# --------------------------------------------------------------------------


def _git_files(root: Path) -> list[str] | None:
    try:
        proc = subprocess.run(
            ["git", "ls-files", "-z", "-co", "--exclude-standard"],
            cwd=root, capture_output=True, timeout=60, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    names = [n for n in proc.stdout.decode("utf-8", "replace").split("\0") if n]
    return sorted(set(names))


def _read_ignore_patterns(root: Path) -> list[str]:
    patterns = list(DEFAULT_IGNORES)
    gi = root / ".gitignore"
    if gi.is_file():
        for raw in gi.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw.strip()
            if line and not line.startswith(("#", "!")):
                patterns.append(line.strip("/"))
    return patterns


def _walk_files(root: Path) -> list[str]:
    patterns = _read_ignore_patterns(root)

    def ignored(rel: str, name: str) -> bool:
        return any(fnmatch.fnmatch(name, p) or fnmatch.fnmatch(rel, p) for p in patterns)

    out: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        reldir = os.path.relpath(dirpath, root).replace("\\", "/")
        reldir = "" if reldir == "." else reldir + "/"
        dirnames[:] = [d for d in dirnames if not ignored(reldir + d, d)]
        for f in filenames:
            if not ignored(reldir + f, f):
                out.append(reldir + f)
    return sorted(out)


def list_publishable_files(root: Path) -> tuple[list[str], str]:
    files = _git_files(root) if (root / ".git").exists() else None
    if files is not None:
        return files, "git"
    return _walk_files(root), "walk"


def scan_repo(root: Path) -> list[Finding]:
    root = root.resolve()
    files, _ = list_publishable_files(root)
    findings: list[Finding] = []
    for rel in files:
        p = root / rel
        if not p.is_file():
            continue  # deleted but still tracked
        try:
            data = p.read_bytes()
        except OSError as exc:
            findings.append(Finding(rel, 0, "unreadable", "warning", str(exc)))
            continue
        is_binary = b"\0" in data[:8192]
        findings.extend(check_file_rules(rel, len(data), is_binary))
        if not is_binary:
            findings.extend(scan_text(data.decode("utf-8", errors="replace"), rel))
    return findings


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Check the files git would publish for secrets and personal data.")
    ap.add_argument("--root", default=str(Path(__file__).resolve().parent.parent))
    ap.add_argument("--strict", action="store_true", help="treat warnings as errors")
    ap.add_argument("--quiet", action="store_true", help="only print problems")
    args = ap.parse_args(argv)

    root = Path(args.root)
    files, mode = list_publishable_files(root.resolve())
    findings = scan_repo(root)
    errors = [f for f in findings if f.level == "error" or args.strict]
    warnings = [f for f in findings if f not in errors]
    for f in errors + warnings:
        print(f.format())
    if not args.quiet or errors:
        print(f"check_repo_safety: {len(files)} files ({mode}), {len(errors)} error(s), {len(warnings)} warning(s)")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
