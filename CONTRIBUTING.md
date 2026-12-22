# Contributing

Bug reports, fixes, tests and better wording are welcome. For something larger, please open an issue
first.

## Setup

You need Windows and a [Rust toolchain](https://rustup.rs) with the MSVC build tools. The tests need
neither Claude Code nor a microphone.

```powershell
git clone https://github.com/diellirexhaj/claudedive
cd claudedive
cargo test
cargo run -- doctor
```

To try a change without touching your own settings, set `CLAUDEDIVE_HOME` to an empty folder. To have a
harmless window to work on:

```powershell
powershell -ExecutionPolicy Bypass -File tests/form.ps1 result.json
```

## Before you send a pull request

```powershell
cargo fmt --check
cargo clippy --all-targets -- -D warnings
cargo test
```

- Tests must not move the mouse, press keys, use the microphone or call a model.
- A change in `src/safety.rs` needs cases in its tests, both for what has to ask and for what should not.
- What weakens a safety measure needs a reason, and an update of [docs/SAFETY.md](docs/SAFETY.md).
- What captures, stores or sends something new needs an update of [docs/PRIVACY.md](docs/PRIVACY.md).
- Add a line to [CHANGELOG.md](CHANGELOG.md) when users notice the change.

The pictures in `docs/img` are drawn by the program itself, never screenshots of somebody's desktop:

```powershell
cargo test pictures -- --ignored
```

Never commit keys, recordings, screenshots of your desktop, or files from `.claudedive`.

Security problems: please do not open an issue, see [SECURITY.md](SECURITY.md).

Your contribution is licensed under the [MIT licence](LICENSE).
