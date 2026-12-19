# Contributing to ClaudeDive

Thanks for helping. ClaudeDive is small and experimental, so issues, bug fixes,
tests and documentation improvements are all welcome.

## Development setup

You need Windows 10/11, Python 3.11+ and the Claude Code CLI (signed in) to run
the app. The tests run without Claude Code, a microphone or a visible display.

```powershell
git clone https://github.com/diellirexhaj/claudedive.git
cd claudedive
python -m venv .venv
.venv\Scripts\activate
pip install -e ".[dev]"
claudedive doctor
```

## Tests

```powershell
$env:QT_QPA_PLATFORM = "offscreen"
python -m pytest
```

CI runs the same tests on Windows with Python 3.12 and 3.13, plus the
repository safety check. Please add or update tests for behaviour you change,
especially anything in `claudedive/safety.py`, `claudedive/ipc.py` or the MCP
tools.

Tests must never move the real mouse, type on the real keyboard, open the
microphone, or call Claude Code. Use fakes or monkeypatching.

## Before you push: never commit

- API keys, tokens, passwords, `.env` files, private keys or certificates
- **screenshots of your own desktop** (they can show names, e-mails, files,
  chats and other windows)
- **audio recordings** of any kind
- the downloaded speech model, logs, `runtime.json`, `settings.json` or anything
  from `%USERPROFILE%\.claudedive`
- absolute paths containing your user name, or your personal e-mail address
  (use the GitHub `users.noreply.github.com` address for commits)

Run the safety check before every push:

```powershell
python scripts/check_repo_safety.py
```

It scans every file git would publish and fails on key-like strings, e-mail
addresses, user paths, large files and binary/media files outside `docs/img`
and `claudedive/ui/assets`. If it reports a false positive, rewrite the line if
you can; otherwise add the marker `# safety: allow` to that line and explain why
in the pull request.

You can make it a git pre-push hook:

```powershell
Set-Content .git/hooks/pre-push "#!/bin/sh`npython scripts/check_repo_safety.py --quiet"
```

Images for the documentation go in `docs/img/` and must be made from synthetic
or staged content, never a capture of your real screen.

## Style

- Python 3.11+, type hints on public functions, standard library first.
- Four-space indentation, UTF-8, LF line endings (see `.editorconfig`).
- Keep modules to the contract in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md);
  if you change a contract name, update that document in the same pull request.
- Plain, clear user-facing text. No new network calls, telemetry or data
  storage without discussion; see [docs/PRIVACY.md](docs/PRIVACY.md).
- Changes that weaken a safety measure need a clear reason and an update to
  [docs/SAFETY.md](docs/SAFETY.md).

## Pull requests

- One topic per pull request, with a short description and how you tested it.
- Note user-visible changes in [CHANGELOG.md](CHANGELOG.md).
- Security problems: do not open a pull request or issue; follow
  [SECURITY.md](SECURITY.md).

By contributing you agree that your contribution is licensed under the
[MIT licence](LICENSE).
