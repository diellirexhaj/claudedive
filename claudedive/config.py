"""User settings for ClaudeDive.

Settings live in ``~/.claudedive/settings.json``. Unknown keys are ignored and
bad values fall back to the defaults, so a hand-edited file can never stop the
app from starting.
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass, fields
from pathlib import Path

DATA_DIR: Path = Path.home() / ".claudedive"

SETTINGS_FILE_NAME = "settings.json"


@dataclass
class Settings:
    model: str = "claude-opus-5-5"
    wake_word: str = "claude"
    always_listen: bool = True      # microphone on from start, local only
    hotkey: str = "ctrl+shift+space"
    pointer_speed: float = 2.5      # 0.25 slow .. 4.0 instant
    confirm_risky: bool = True
    caption_seconds: float = 6.0
    annotation_seconds: float = 12.0  # marks on screen remove themselves
    stt_model: str = "vosk-model-small-en-us-0.15"   # spots the wake word
    whisper_model: str = "small.en"  # writes the command text; "" = Vosk only
    max_screenshot_width: int = 1280
    effort: str = "low"             # Claude Code --effort; "" = its default
    keep_session: bool = True       # keep one Claude Code process open (faster)
    listen_during_tasks: bool = True   # speak a change at any time, no wake word
    conversation_seconds: float = 20.0  # keep listening this long after a task
    command_timeout: float = 30.0   # seconds a run_command may take
    claude_path: str = ""           # empty = find `claude` on PATH
    custom_instructions: str = ""


# (min, max) clamps for numeric settings.
_RANGES: dict[str, tuple[float, float]] = {
    "pointer_speed": (0.25, 4.0),
    "caption_seconds": (1.0, 60.0),
    "annotation_seconds": (2.0, 600.0),
    "command_timeout": (2.0, 300.0),
    "conversation_seconds": (0.0, 300.0),
    "max_screenshot_width": (640, 3840),
}


def settings_path() -> Path:
    # Read DATA_DIR at call time so tests (and the app) can redirect it.
    return DATA_DIR / SETTINGS_FILE_NAME


def _coerce(name: str, value: object, default: object) -> object:
    """Return ``value`` converted to the type of ``default``, or raise ValueError."""
    if isinstance(default, bool):
        if isinstance(value, bool):
            return value
        if isinstance(value, str) and value.strip().lower() in ("true", "false", "1", "0", "yes", "no"):
            return value.strip().lower() in ("true", "1", "yes")
        raise ValueError(name)
    if isinstance(default, int):
        if isinstance(value, bool):
            raise ValueError(name)
        out: object = int(value)  # type: ignore[arg-type]
    elif isinstance(default, float):
        if isinstance(value, bool):
            raise ValueError(name)
        out = float(value)  # type: ignore[arg-type]
    elif isinstance(default, str):
        if not isinstance(value, str):
            raise ValueError(name)
        out = value
    else:
        out = value
    if name in _RANGES:
        lo, hi = _RANGES[name]
        out = type(default)(min(max(out, lo), hi))  # type: ignore[call-overload]
    return out


def load_settings() -> Settings:
    """Load settings, returning defaults for anything missing or invalid."""
    s = Settings()
    path = settings_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return s
    if not isinstance(raw, dict):
        return s
    for f in fields(Settings):
        if f.name not in raw:
            continue
        default = getattr(s, f.name)
        try:
            setattr(s, f.name, _coerce(f.name, raw[f.name], default))
        except (TypeError, ValueError, OverflowError):
            pass
    if not s.wake_word.strip():
        s.wake_word = Settings.wake_word
    if not s.model.strip():
        s.model = Settings.model
    return s


def save_settings(s: Settings) -> None:
    """Write settings atomically to ``~/.claudedive/settings.json``."""
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(asdict(s), indent=2, sort_keys=True)
    fd, tmp = tempfile.mkstemp(prefix=".settings-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(data + "\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
