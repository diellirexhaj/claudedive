//! Runs one PowerShell command with a time limit and returns its text.

use super::process::{Job, hide_console};
use anyhow::{Result, bail};
use std::io::Read;
use std::process::{Command, Stdio};
use std::sync::{Arc, Mutex, mpsc};
use std::time::{Duration, Instant};

const MAX_OUTPUT: usize = 6000;
/// Reading stops here, so an endless command cannot fill the memory.
const MAX_READ: usize = 1024 * 1024;

#[derive(Debug)]
pub struct Output {
    /// `None` when the command was stopped before it ended.
    pub code: Option<i32>,
    pub text: String,
}

/// Collects a pipe in the background. The text so far can be read at any
/// time: an app started by the command may keep the pipe open for hours.
struct Collector {
    bytes: Arc<Mutex<Vec<u8>>>,
    finished: mpsc::Receiver<()>,
}

impl Collector {
    fn new(mut pipe: impl Read + Send + 'static) -> Self {
        let bytes = Arc::new(Mutex::new(Vec::new()));
        let (tx, finished) = mpsc::channel();
        let writer = Arc::clone(&bytes);
        std::thread::spawn(move || {
            let mut chunk = [0u8; 8192];
            while let Ok(n @ 1..) = pipe.read(&mut chunk) {
                let mut all = writer.lock().unwrap_or_else(|e| e.into_inner());
                let room = MAX_READ.saturating_sub(all.len());
                all.extend_from_slice(&chunk[..n.min(room)]);
            }
            let _ = tx.send(());
        });
        Collector { bytes, finished }
    }

    fn text(&self) -> String {
        let _ = self.finished.recv_timeout(Duration::from_millis(400));
        let bytes = self.bytes.lock().unwrap_or_else(|e| e.into_inner());
        String::from_utf8_lossy(&bytes).trim().to_string()
    }
}

/// `keep_going` is asked while waiting, so the user can stop a long command.
pub fn run(command: &str, timeout: Duration, mut keep_going: impl FnMut() -> bool) -> Result<Output> {
    if command.trim().is_empty() {
        bail!("No command given");
    }
    // Windows PowerShell writes the old console code page unless told otherwise.
    let script = format!(
        "[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false);$ProgressPreference='SilentlyContinue';\n{command}"
    );
    let mut cmd = Command::new("powershell.exe");
    cmd.args(["-NoLogo", "-NoProfile", "-NonInteractive", "-Command", &script])
        .current_dir(crate::config::home_dir())
        .env_remove(crate::claude::TOKEN_VAR)
        .env_remove(crate::claude::PORT_VAR)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    hide_console(&mut cmd);
    let mut child = cmd.spawn()?;
    let job = Job::containing(&child)?;
    let (Some(out), Some(err)) = (child.stdout.take(), child.stderr.take()) else {
        bail!("could not read the command's output");
    };
    let (out, err) = (Collector::new(out), Collector::new(err));

    let start = Instant::now();
    let mut note = "";
    let code = loop {
        if let Some(status) = child.try_wait()? {
            break status.code();
        }
        if start.elapsed() > timeout {
            note = "\n[stopped: it took too long]";
            break None;
        }
        if !keep_going() {
            note = "\n[stopped by the user]";
            break None;
        }
        std::thread::sleep(Duration::from_millis(15));
    };
    if note.is_empty() {
        job.release()?;
    } else {
        // Closing the job ends the command and everything it started.
        drop(job);
        let _ = child.wait();
    }

    let mut all = out.text();
    let errors = err.text();
    if !errors.is_empty() {
        all = format!("{all}\n[errors]\n{errors}");
    }
    all += note;
    let all = all.trim();
    Ok(Output { code, text: if all.is_empty() { "(no output)".into() } else { shorten(all) } })
}

fn shorten(text: &str) -> String {
    let count = text.chars().count();
    if count <= MAX_OUTPUT {
        return text.to_string();
    }
    let head: String = text.chars().take(MAX_OUTPUT * 2 / 3).collect();
    let tail: String = text.chars().skip(count - MAX_OUTPUT / 3).collect();
    format!("{head}\n... [{} characters cut] ...\n{tail}", count - MAX_OUTPUT)
}

#[cfg(test)]
mod tests {
    use super::*;

    const LONG: Duration = Duration::from_secs(20);

    #[test]
    fn output_is_utf8_and_errors_are_shown() {
        let out = run("Write-Output 'Prizren ë ç'; Write-Error 'oops'", LONG, || true).unwrap();
        assert!(out.text.contains("Prizren ë ç"), "{}", out.text);
        assert!(out.text.contains("oops"), "{}", out.text);
        assert_eq!(run("exit 3", LONG, || true).unwrap().code, Some(3));
    }

    #[test]
    fn slow_commands_are_ended() {
        let start = Instant::now();
        let out = run("Start-Sleep 30", Duration::from_secs(1), || true).unwrap();
        assert_eq!(out.code, None);
        assert!(out.text.contains("too long"));
        let out = run("Start-Sleep 30", LONG, || false).unwrap();
        assert!(out.text.contains("stopped by the user"));
        assert!(start.elapsed() < Duration::from_secs(10));
    }

    #[test]
    fn a_started_program_outlives_the_command_and_does_not_block_it() {
        let start = Instant::now();
        let script = "(Start-Process powershell -WindowStyle Hidden -PassThru \
                      -ArgumentList '-NoProfile','-Command','Start-Sleep 8').Id";
        let out = run(script, LONG, || true).unwrap();
        assert!(start.elapsed() < Duration::from_secs(7), "the command waited for the program");
        let pid: u32 = out.text.trim().parse().unwrap();
        let check = run(&format!("(Get-Process -Id {pid}).ProcessName"), LONG, || true).unwrap();
        assert!(check.text.contains("powershell"), "{}", check.text);
    }

    #[test]
    fn long_output_keeps_both_ends() {
        let text = format!("start{}end", "x".repeat(20_000));
        let short = shorten(&text);
        assert!(short.starts_with("start") && short.ends_with("end") && short.len() < 6200);
    }
}
