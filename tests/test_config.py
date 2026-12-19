import json

import pytest

from claudedive import config


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    return tmp_path


def test_defaults_when_missing():
    s = config.load_settings()
    assert s == config.Settings()
    assert s.model == "claude-opus-5-5"
    assert s.wake_word == "claude"
    assert s.always_listen is True


_ORIGINAL_DATA_DIR = config.DATA_DIR


def test_data_dir_is_home_dot_claudedive():
    from pathlib import Path

    assert _ORIGINAL_DATA_DIR == Path.home() / ".claudedive"


def test_round_trip(data_dir):
    s = config.Settings(model="claude-sonnet-5-5", pointer_speed=2.0, custom_instructions="be brief")
    config.save_settings(s)
    assert (data_dir / "settings.json").exists()
    assert config.load_settings() == s


def test_bad_values_fall_back(data_dir):
    (data_dir / "settings.json").write_text(json.dumps({
        "pointer_speed": "fast",
        "always_listen": "nope",
        "caption_seconds": 3,
        "max_screenshot_width": 99999,
        "unknown_key": 1,
        "wake_word": "  ",
    }), encoding="utf-8")
    s = config.load_settings()
    assert s.pointer_speed == config.Settings.pointer_speed
    assert s.always_listen is True
    assert s.caption_seconds == 3.0
    assert s.max_screenshot_width == 3840
    assert s.wake_word == "claude"


def test_corrupt_file(data_dir):
    (data_dir / "settings.json").write_text("{not json", encoding="utf-8")
    assert config.load_settings() == config.Settings()


def test_clamps_pointer_speed(data_dir):
    (data_dir / "settings.json").write_text(json.dumps({"pointer_speed": 100}), encoding="utf-8")
    assert config.load_settings().pointer_speed == 4.0
