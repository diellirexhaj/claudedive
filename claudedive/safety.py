"""Risk rules for agent actions.

``classify`` decides whether a step must wait for the user's Allow/Deny. It is
deliberately conservative and cheap: it looks at the tool name, the text or
keys involved and a ``target`` context string. For ``type_text``,
``press_keys`` and ``click`` the target is the active window ("title | exe");
for ``open_app`` it is what is being opened.

The model also marks steps ``risky=True`` itself (send, post, buy, pay,
delete, install, sign in, settings ...); the MCP server asks for confirmation
in that case without consulting this module.

Secrets: passwords, card numbers and one-time codes cannot be detected
reliably from the text, so the tool description forbids typing them and this
module flags any typing into a window whose title suggests a sign-in,
password or payment context.
"""

from __future__ import annotations

import re

# ---------------------------------------------------------------- vocabularies

_SECRET_CONTEXT = re.compile(
    r"pass(word|code|phrase)|\bpin\b|sign[\s-]?in|log[\s-]?in|\blogon\b|authenticat|\bverif|"
    r"two[\s-]?factor|\b2fa\b|\bmfa\b|one[\s-]?time|\botp\b|security code|"
    r"payment|checkout|check out|billing|credit card|debit card|card number|\bcvv\b|\bcvc\b|"
    r"\bbank|paypal|wallet|credential|keychain|vault|bitwarden|1password|lastpass|keepass",
    re.I,
)

_COMMIT_WORDS = re.compile(
    r"\b(send|sent|post|publish|reply|tweet|comment|submit|pay|purchase|buy|order|checkout|"
    r"transfer|delete|remove|erase|wipe|format|uninstall|install|confirm|approve|accept|"
    r"unsubscribe|cancel subscription)\b",
    re.I,
)

_MESSAGING_CONTEXT = re.compile(
    r"\b(mail|gmail|outlook|inbox|compose|message|messages|messenger|chat|slack|teams|discord|"
    r"whatsapp|telegram|signal|twitter|x\.com|facebook|instagram|linkedin|reddit|comment)\b",
    re.I,
)

_TERMINAL_EXES = {
    "cmd.exe", "powershell.exe", "pwsh.exe", "windowsterminal.exe", "wt.exe", "conhost.exe",
    "openconsole.exe", "bash.exe", "wsl.exe", "wslhost.exe", "mintty.exe", "putty.exe",
    "alacritty.exe", "wezterm-gui.exe", "kitty.exe", "git-bash.exe", "tabby.exe", "hyper.exe",
}
_TERMINAL_TITLE = re.compile(
    r"command prompt|windows powershell|\bpowershell\b|\bpwsh\b|terminal|\bcmd(\.exe)?\b|"
    r"\bbash\b|\bwsl\b|ubuntu|administrator:|mingw",
    re.I,
)
_RUN_BOX_TITLE = re.compile(r"^\s*run\s*$", re.I)

_SHELL_TARGETS = re.compile(
    r"^(cmd|command prompt|powershell|windows powershell|pwsh|wt|windows terminal|terminal|bash|"
    r"wsl|ubuntu|git bash|regedit|registry editor|mmc|gpedit|secpol|diskpart|diskmgmt|"
    r"compmgmt|services|taskschd|control|msconfig|mshta|wscript|cscript|rundll32|certutil|"
    r"bitsadmin|reg)(\.exe|\.msc)?$",
    re.I,
)
_SCRIPT_EXT = re.compile(
    r"\.(bat|cmd|ps1|psm1|vbs|vbe|js|jse|wsf|wsh|hta|msi|msp|msc|reg|scr|cpl|lnk|exe|jar|py|pyw)$",
    re.I,
)

_UNSAVED_TITLE = re.compile(r"^\s*\*|\*\s*(-|$)|[●•]|\bunsaved\b|\bmodified\b|\bnot saved\b", re.I)

# Normalised chords that always need the user's OK.
_DANGEROUS_CHORDS = {
    "alt+f4": "closes the active window",
    "shift+delete": "deletes permanently, skipping the Recycle Bin",
    "win+r": "opens the Run box",
    "win+x": "opens the power-user menu",
    "win+l": "locks the computer",
    "ctrl+alt+delete": "opens the security screen",
    "ctrl+shift+escape": "opens Task Manager",
    "ctrl+shift+delete": "clears browsing data",
    "alt+space+c": "closes the active window",
}
_CLOSE_CHORDS = {"ctrl+w", "ctrl+f4", "ctrl+shift+w", "ctrl+q"}

_ALIASES = {
    "control": "ctrl", "ctl": "ctrl", "windows": "win", "super": "win", "meta": "win",
    "cmd": "win", "command": "win", "lwin": "win", "rwin": "win", "option": "alt",
    "esc": "escape", "return": "enter", "del": "delete", "ins": "insert",
    "pgup": "pageup", "pgdn": "pagedown", "page_up": "pageup", "page_down": "pagedown",
    "bksp": "backspace", "back": "backspace",
}
_MOD_ORDER = {"ctrl": 0, "alt": 1, "shift": 2, "win": 3}


# PowerShell/cmd commands that change, remove, install, send or expose something.
# Anything matching needs the user's OK; plain reading and launching does not.
_RISKY_COMMAND = re.compile(
    r"(?<![\w.-])(remove-item|rm|rmdir|rd|del|erase|ri|clear-content|clear-recyclebin|format-volume|"
    r"format|diskpart|clear-disk|remove-\w+|uninstall-\w+|stop-process|kill|taskkill|spps|"
    r"stop-computer|restart-computer|shutdown|logoff|stop-service|restart-service|"
    r"set-service|new-service|sc|set-content|add-content|out-file|sc\.exe|tee-object|"
    r"move-item|mv|move|rename-item|ren|copy-item|cp|copy|xcopy|robocopy|new-item|ni|mkdir|md|"
    r"set-itemproperty|new-itemproperty|set-item|reg|regedit|set-executionpolicy|"
    r"invoke-expression|iex|invoke-command|icm|invoke-webrequest|iwr|invoke-restmethod|irm|"
    r"curl|wget|start-bitstransfer|bitsadmin|certutil|net|netsh|schtasks|\w+-scheduledtask\w*|"
    r"set-\w+|enable-\w+|disable-\w+|install-\w+|add-\w+|new-\w+|register-\w+|"
    r"unregister-\w+|update-\w+|expand-archive|compress-archive|"
    r"winget|choco|scoop|pip|pip3|npm|npx|pnpm|yarn|msiexec|dism|sfc|bcdedit|wsl|ssh|scp|"
    r"git|gh|docker|cmd|powershell|pwsh|wscript|cscript|mshta|rundll32|regsvr32|"
    r"cmdkey|vaultcmd|takeown|icacls|attrib|cipher|mklink|subst|runas|send-mailmessage)(?![\w-])",
    re.I,
)
# Harmless members of the broad set-/new-/add- families above.
_SAFE_COMMAND = re.compile(r"\b(set-location|set-clipboard|set-variable|new-object|new-timespan|"
                           r"add-type|add-member|new-guid|set-strictmode)\b", re.I)
_COMMAND_OPERATORS = re.compile(r"(?<![0-9>])>{1,2}(?!&)|-encodedcommand|-enc\b|-verb\s+runas|\[system\.io\.file\]::"
                                r"(write|delete|move|copy)|\.delete\(|::start\(", re.I)
_SECRET_COMMAND = re.compile(r"login data|cookies|\.ssh|id_rsa|credential|password|passwd|token|secret|"
                             r"\.env\b|wallet|keychain|\\sam\b|lsass|\.aws|\.kube", re.I)


def classify_command(command: str) -> tuple[bool, str]:
    """Whether a shell command needs the user's OK, and why."""
    c = command or ""
    if _SECRET_COMMAND.search(c):
        return True, "This command touches passwords, keys or other private data"
    if _COMMAND_OPERATORS.search(c):
        return True, "This command writes to a file or runs with extra rights"
    if re.search(r"[\\/][^\s'\"|;]*\.(exe|bat|cmd|ps1|msi|vbs|js|reg|lnk|py|scr|jar)\b", c, re.I) \
            or re.search(r"(^|[;|{(])\s*&\s*['\"($]", c):
        return True, "This command runs a program or script from a file"
    stripped = _SAFE_COMMAND.sub(" ", c)
    m = _RISKY_COMMAND.search(stripped)
    if m:
        return True, f"This command can change, remove, install or send something ({m.group(0).lower()})"
    return False, ""


def normalize_chord(chord: str) -> str:
    """``"Control + Shift + Esc"`` -> ``"ctrl+shift+escape"`` (modifiers first, fixed order)."""
    parts = [p.strip().lower() for p in chord.replace(" ", "").split("+") if p.strip()]
    parts = [_ALIASES.get(p, p) for p in parts]
    mods = sorted({p for p in parts if p in _MOD_ORDER}, key=_MOD_ORDER.__getitem__)
    keys = [p for p in parts if p not in _MOD_ORDER]
    return "+".join(mods + keys)


def _split_chords(keys: str) -> list[str]:
    """Split ``"ctrl+a, delete"`` / ``"ctrl + a delete"`` into chords."""
    compact = re.sub(r"\s*\+\s*", "+", keys.strip())
    return [normalize_chord(c) for c in re.split(r"[\s,;]+", compact) if c]


def _is_terminal(target: str) -> bool:
    title, _, exe = target.partition("|")
    exe = exe.strip().lower()
    if exe in _TERMINAL_EXES:
        return True
    return bool(_TERMINAL_TITLE.search(title))


def _is_run_box(target: str) -> bool:
    title, _, exe = target.partition("|")
    return bool(_RUN_BOX_TITLE.match(title)) and exe.strip().lower() in ("", "explorer.exe")


def _commit_context(text: str, target: str) -> bool:
    return bool(_COMMIT_WORDS.search(text) or _COMMIT_WORDS.search(target) or _MESSAGING_CONTEXT.search(target))


def classify(action: str, text: str = "", target: str = "") -> tuple[bool, str]:
    """Return ``(needs_confirmation, reason)`` for the MCP tool ``action``."""
    action = (action or "").strip().lower()
    text = text or ""
    target = target or ""

    if action == "type_text":
        if _is_run_box(target):
            return True, "Typing into the Run box can start any program"
        if _is_terminal(target):
            return True, "Typing into a terminal can run commands"
        if _SECRET_CONTEXT.search(target):
            return True, "This window looks like a sign-in, password or payment form"
        return False, ""

    if action == "press_keys":
        chords = _split_chords(text)
        for chord in chords:
            if chord in _DANGEROUS_CHORDS:
                return True, f"{chord} {_DANGEROUS_CHORDS[chord]}"
            if chord in _CLOSE_CHORDS and _UNSAVED_TITLE.search(target):
                return True, f"{chord} may close unsaved work"
            if chord == "delete" and "explorer.exe" in target.lower():
                return True, "Delete in File Explorer removes files"
        if any(c.endswith("enter") or c in ("ctrl+v", "shift+insert") for c in chords):
            if _is_run_box(target):
                return True, "This would run a command from the Run box"
            if _is_terminal(target):
                return True, "This would run or paste a command in a terminal"
        if any(c in ("enter", "ctrl+enter") for c in chords) and _commit_context(text, target):
            return True, "Pressing Enter here may send, post, pay or delete something"
        if any(c in ("enter", "ctrl+enter") for c in chords) and _SECRET_CONTEXT.search(target):
            return True, "Pressing Enter here may sign in or pay"
        return False, ""

    if action == "run_command":
        return classify_command(text)

    if action == "open_app":
        t = target.strip().strip('"').strip()
        low = t.lower()
        name = re.split(r"[\\/]", low)[-1]
        if _SHELL_TARGETS.match(name) or _SHELL_TARGETS.match(low):
            return True, f"Opening {t or 'this'} gives full control of the computer"
        if low.startswith(("ms-settings:", "control ")):
            return True, "Opens system settings"
        is_url = bool(re.match(r"^(https?|mailto):", low))
        if not is_url and _SCRIPT_EXT.search(low):
            has_path = "\\" in low or "/" in low or low.startswith(("file:", "."))
            if has_path or not low.endswith(".exe"):
                return True, f"Runs the program or script {t}"
        if low.startswith("file:"):
            return True, "Opens a local file link"
        return False, ""

    return False, ""
