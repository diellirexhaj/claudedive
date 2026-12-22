//! The command line.

use crate::config::{MODELS, Settings, data_dir, model_id, model_label, settings_path};
use crate::win::Wide;
use crate::{app, claude, host, memory, voice, whisper};
use anyhow::{Context as _, Result, bail};
use clap::{Parser, Subcommand, ValueEnum};
use std::os::windows::process::CommandExt as _;
use std::process::{Command, ExitCode, Stdio};
use windows::Win32::Foundation::{ERROR_ALREADY_EXISTS, GetLastError, HANDLE};
use windows::Win32::System::Threading::{CREATE_NO_WINDOW, CreateMutexW};

#[derive(Parser)]
#[command(version, about = "A desktop agent for Windows, driven by Claude Code.", long_about = None)]
struct Arguments {
    #[command(subcommand)]
    command: Option<Action>,
}

#[derive(Subcommand)]
enum Action {
    /// Start the app in the background (the same as no command)
    Start,
    /// Do one task and print the result
    Run {
        /// What to do, in your own words
        task: Vec<String>,
        /// opus, sonnet, haiku, fable or a full model id
        #[arg(long)]
        model: Option<String>,
        /// Print the result only
        #[arg(long, short)]
        quiet: bool,
    },
    /// Show or choose the model
    Model {
        /// opus, sonnet, haiku, fable or a full model id
        name: Option<String>,
    },
    /// Be a tool server for Claude Code: claude mcp add claudedive -- claudedive mcp
    Mcp,
    /// Check that everything ClaudeDive needs is there
    Doctor,
    /// Open the settings file
    Settings,
    /// Show the last steps Claude did on this PC
    History {
        #[arg(default_value_t = 30)]
        count: usize,
    },
    /// Better speech recognition with Whisper: install (downloads about 200 MB) or remove
    Voice { action: VoiceAction },
    /// Start ClaudeDive when you sign in to Windows
    Startup { state: Option<Switch> },
    #[command(hide = true)]
    App,
}

#[derive(Clone, Copy, ValueEnum)]
enum VoiceAction {
    Install,
    Remove,
}

#[derive(Clone, Copy, ValueEnum)]
enum Switch {
    On,
    Off,
}

pub fn run() -> Result<ExitCode> {
    let arguments = Arguments::parse();
    match arguments.command.unwrap_or(Action::Start) {
        Action::Start => start()?,
        Action::App => {
            let Some(_only) = OnlyOne::claim()? else {
                bail!("ClaudeDive is already running. Its icon is next to the clock.");
            };
            app::run()?;
        }
        Action::Run { task, model, quiet } => {
            let task = task.join(" ");
            if task.trim().is_empty() {
                bail!("What should Claude do? For example: claudedive run \"open my downloads\"");
            }
            let outcome = app::run_once(&task, model.as_deref(), quiet)?;
            println!("{}", outcome.text);
            if !quiet {
                eprintln!(
                    "{:.1} s, {:.1} s of it the model, {} tool calls",
                    outcome.seconds, outcome.model_seconds, outcome.steps
                );
            }
            return Ok(if outcome.ok { ExitCode::SUCCESS } else { ExitCode::from(1) });
        }
        Action::Model { name } => model(name)?,
        Action::Mcp => match host::relay_target() {
            Some((port, token)) => host::relay(port, &token)?,
            None => app::serve_alone()?,
        },
        Action::Doctor => return Ok(doctor()),
        Action::Settings => {
            if !settings_path().exists() {
                Settings::default().save()?;
            }
            crate::win::window::open(&settings_path().to_string_lossy())?;
        }
        Action::History { count } => history(count),
        Action::Voice { action: VoiceAction::Install } => whisper::install()?,
        Action::Voice { action: VoiceAction::Remove } => {
            whisper::remove()?;
            println!("Whisper is removed. The recogniser of Windows stays.");
        }
        Action::Startup { state } => startup(state)?,
    }
    Ok(ExitCode::SUCCESS)
}

/// Starts the app without tying up the terminal.
fn start() -> Result<()> {
    if OnlyOne::claim()?.is_none() {
        println!("ClaudeDive is already running. Its icon is next to the clock.");
        return Ok(());
    }
    Command::new(std::env::current_exe()?)
        .arg("app")
        .creation_flags(CREATE_NO_WINDOW.0)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .context("could not start the app")?;
    let settings = Settings::load();
    println!("ClaudeDive is running. Press {} or say \"{}\".", settings.hotkey, settings.wake_word);
    Ok(())
}

/// Held while the app runs, so it runs once per user session.
struct OnlyOne(HANDLE);

impl OnlyOne {
    fn claim() -> Result<Option<OnlyOne>> {
        // A second data folder is a second, separate ClaudeDive.
        let mut name: u64 = 0xcbf2_9ce4_8422_2325;
        for b in data_dir().to_string_lossy().to_lowercase().bytes() {
            name = (name ^ u64::from(b)).wrapping_mul(0x100_0000_01b3);
        }
        let name = Wide::new(&format!("Local\\ClaudeDive-{name:016x}"));
        let handle = unsafe { CreateMutexW(None, false, name.ptr()) }?;
        let held = OnlyOne(handle);
        // Dropping `held` closes our handle again when another one was first.
        Ok(if unsafe { GetLastError() } == ERROR_ALREADY_EXISTS { None } else { Some(held) })
    }
}

impl Drop for OnlyOne {
    fn drop(&mut self) {
        let _ = unsafe { windows::Win32::Foundation::CloseHandle(self.0) };
    }
}

fn model(name: Option<String>) -> Result<()> {
    let mut settings = Settings::load();
    if let Some(name) = name {
        settings.model = model_id(&name);
        settings.save()?;
        println!("ClaudeDive now uses {} from the next task on.", model_label(&settings.model));
        return Ok(());
    }
    for (id, label, short) in MODELS {
        println!("{} {short:<8} {label:<12} {id}", if id == settings.model { "*" } else { " " });
    }
    if !MODELS.iter().any(|(id, ..)| *id == settings.model) {
        println!("* {}", settings.model);
    }
    Ok(())
}

fn doctor() -> ExitCode {
    let settings = Settings::load();
    let mut fine = true;
    let mut line = |ok: bool, what: &str, text: String| {
        fine &= ok;
        println!("{}  {what:<14} {text}", if ok { "ok  " } else { "FAIL" });
    };
    match claude::find(&settings) {
        Some(path) => {
            let version = Command::new(&path)
                .arg("--version")
                .stdin(Stdio::null())
                .creation_flags(CREATE_NO_WINDOW.0)
                .output()
                .ok()
                .filter(|o| o.status.success())
                .map(|o| String::from_utf8_lossy(&o.stdout).trim().to_string());
            line(
                version.is_some(),
                "Claude Code",
                version.unwrap_or_else(|| format!("{} does not run", path.display())),
            );
        }
        None => line(false, "Claude Code", "not found. Get it from https://claude.com/claude-code".into()),
    }
    line(true, "Model", format!("{} ({})", model_label(&settings.model), settings.model));
    match crate::win::uia::Uia::new() {
        Ok(_) => line(true, "Controls", "Windows UI Automation answers".into()),
        Err(e) => line(false, "Controls", format!("{e:#}")),
    }
    match crate::win::screen::displays().first().map(|d| crate::win::screen::capture(*d, 640)) {
        Some(Ok(shot)) => {
            line(true, "Screen", format!("{} by {}", shot.frame.area.width, shot.frame.area.height))
        }
        Some(Err(e)) => line(false, "Screen", format!("{e:#}")),
        None => line(false, "Screen", "no display".into()),
    }
    match crate::keys::hotkey(&settings.hotkey) {
        Ok(_) => line(true, "Hotkey", settings.hotkey.clone()),
        Err(e) => line(false, "Hotkey", e.to_string()),
    }
    match voice::available() {
        Ok(()) if whisper::installed() => {
            line(true, "Voice", "microphone, Windows recogniser and Whisper".into())
        }
        Ok(()) => {
            line(true, "Voice", "microphone and Windows recogniser. Better: claudedive voice install".into())
        }
        // Typing works without a microphone.
        Err(e) => line(true, "Voice", format!("off: {e:#}")),
    }
    line(true, "Settings", settings_path().display().to_string());
    if fine { ExitCode::SUCCESS } else { ExitCode::from(1) }
}

fn history(count: usize) {
    let entries = memory::history(count);
    if entries.is_empty() {
        println!("Nothing yet.");
    }
    let now = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map_or(0, |d| d.as_secs());
    for e in entries {
        let ago = now.saturating_sub(e["time"].as_u64().unwrap_or(now));
        let ago = match ago {
            0..=59 => format!("{ago} s ago"),
            60..=3599 => format!("{} min ago", ago / 60),
            3600..=86399 => format!("{} h ago", ago / 3600),
            _ => format!("{} d ago", ago / 86400),
        };
        let field = |k: &str| e[k].as_str().unwrap_or("").to_string();
        println!("{ago:>12}  {:<9} {:<12} {}", field("result"), field("tool"), field("what"));
    }
}

/// The per-user list of programs that start with Windows. Visible and
/// switchable in Task Manager, too.
fn startup(state: Option<Switch>) -> Result<()> {
    const KEY: &str = r"HKCU\Software\Microsoft\Windows\CurrentVersion\Run";
    let registry = |arguments: &[&str]| -> Result<bool> {
        Ok(Command::new("reg.exe")
            .args(arguments)
            .creation_flags(CREATE_NO_WINDOW.0)
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status()?
            .success())
    };
    match state {
        Some(Switch::On) => {
            let command = format!("\"{}\" start", std::env::current_exe()?.display());
            if !registry(&["add", KEY, "/v", "ClaudeDive", "/t", "REG_SZ", "/d", &command, "/f"])? {
                bail!("Windows did not accept the change");
            }
            println!("ClaudeDive starts when you sign in.");
        }
        Some(Switch::Off) => {
            registry(&["delete", KEY, "/v", "ClaudeDive", "/f"])?;
            println!("ClaudeDive no longer starts by itself.");
        }
        None => {
            let on = registry(&["query", KEY, "/v", "ClaudeDive"])?;
            println!("Start with Windows: {}", if on { "on" } else { "off" });
        }
    }
    Ok(())
}
