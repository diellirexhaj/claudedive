//! ClaudeDive: a desktop agent for Windows, driven by Claude Code.

#[cfg(not(windows))]
compile_error!("ClaudeDive works on Windows only.");

mod app;
mod claude;
mod cli;
mod config;
mod hooks;
mod host;
mod keys;
mod mcp;
mod memory;
mod prompt;
mod safety;
mod tools;
mod ui;
mod voice;
mod whisper;
mod win;

fn main() -> std::process::ExitCode {
    win::enable_dpi_awareness();
    match cli::run() {
        Ok(code) => code,
        Err(e) => {
            eprintln!("claudedive: {e:#}");
            std::process::ExitCode::from(2)
        }
    }
}
