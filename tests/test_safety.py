import pytest

from claudedive.safety import classify, normalize_chord

NOTEPAD = "Untitled - Notepad | notepad.exe"


def test_normalize_chord():
    assert normalize_chord("Control + Shift + Esc") == "ctrl+shift+escape"
    assert normalize_chord("shift+ctrl+s") == "ctrl+shift+s"
    assert normalize_chord("Win+R") == "win+r"


@pytest.mark.parametrize("keys", ["alt+f4", "shift+delete", "win+r", "Win + R", "ctrl+alt+del"])
def test_dangerous_chords(keys):
    needs, reason = classify("press_keys", keys, NOTEPAD)
    assert needs and reason


def test_ctrl_w_only_on_unsaved_work():
    assert classify("press_keys", "ctrl+w", "Report.docx - Word | winword.exe")[0] is False
    assert classify("press_keys", "ctrl+w", "*notes.txt - Notepad | notepad.exe")[0] is True
    assert classify("press_keys", "ctrl+w", "notes.txt \u25cf - Visual Studio Code | code.exe")[0] is True


def test_safe_keys():
    assert classify("press_keys", "ctrl+s", NOTEPAD) == (False, "")
    assert classify("press_keys", "enter", NOTEPAD) == (False, "")
    assert classify("press_keys", "alt+tab", NOTEPAD) == (False, "")


def test_terminal_and_run_box():
    assert classify("type_text", "dir", "Command Prompt | cmd.exe")[0]
    assert classify("type_text", "ls", "Windows PowerShell | powershell.exe")[0]
    assert classify("type_text", "x", "anything | WindowsTerminal.exe")[0]
    assert classify("type_text", "notepad", "Run | explorer.exe")[0]
    assert classify("press_keys", "enter", "Run | explorer.exe")[0]
    assert classify("press_keys", "enter", "Administrator: Command Prompt | cmd.exe")[0]


def test_secret_contexts_need_confirmation():
    for title in ("Sign in - Google Accounts - Google Chrome | chrome.exe",
                  "Checkout - Amazon.com | msedge.exe",
                  "Enter your password | firefox.exe",
                  "Two-factor authentication | chrome.exe",
                  "Payment details | chrome.exe"):
        needs, reason = classify("type_text", "hello", title)
        assert needs, title
        assert "sign-in" in reason or "payment" in reason


def test_plain_typing_is_fine():
    assert classify("type_text", "Dear team,", NOTEPAD) == (False, "")
    assert classify("type_text", "weather today", "Google - Google Chrome | chrome.exe") == (False, "")


def test_enter_after_sending_context():
    assert classify("press_keys", "enter", "Inbox - Outlook | outlook.exe")[0]
    assert classify("press_keys", "enter", "Slack | general | slack.exe")[0]
    assert classify("press_keys", "ctrl+enter", "Compose - Gmail | chrome.exe")[0]


def test_open_app():
    for shell in ("cmd", "powershell", "PowerShell.exe", "wt", "regedit", "C:\\Windows\\System32\\cmd.exe"):
        assert classify("open_app", target=shell)[0], shell
    assert classify("open_app", target="D:\\Downloads\\setup.exe")[0]
    assert classify("open_app", target="install.bat")[0]
    assert classify("open_app", target="ms-settings:privacy")[0]
    for ok in ("notepad", "chrome", "spotify", "https://example.com", "github.com", "notepad.exe"):
        assert classify("open_app", target=ok) == (False, ""), ok


def test_click_and_unknown():
    assert classify("click", "", NOTEPAD) == (False, "")
    assert classify("scroll") == (False, "")
    assert classify("") == (False, "")
