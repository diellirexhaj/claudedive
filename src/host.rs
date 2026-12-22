//! Connects Claude Code to the engine.
//!
//! Claude Code starts `claudedive mcp` as its tool server. Inside a ClaudeDive
//! task that process only passes lines on to the running app over a local
//! connection, guarded by a random token that exists only in memory and in the
//! environment of those two processes. Started by a normal Claude Code session,
//! without that token, the same command does the work itself.

use crate::claude::{PORT_VAR, TOKEN_VAR};
use crate::mcp::{self, Handler};
use crate::tools::{Front, Tools};
use anyhow::{Context as _, Result, bail};
use serde_json::Value;
use std::io::{BufRead, BufReader, Read, Write};
use std::net::{Ipv4Addr, Shutdown, TcpListener, TcpStream};
use std::sync::mpsc::{self, Sender};
use std::time::Duration;

const MAX_LINE: u64 = 4 * 1024 * 1024;

pub struct Job {
    line: String,
    reply: Sender<Option<Value>>,
}

/// The one thread that touches the desktop. Steps can never overlap.
pub fn engine<F: Front + Send + 'static>(front: F) -> Sender<Job> {
    let (jobs, inbox) = mpsc::channel::<Job>();
    std::thread::Builder::new()
        .name("engine".into())
        .spawn(move || {
            let mut tools = Tools::new(front);
            for job in inbox {
                let handler: &mut dyn Handler = &mut tools;
                let _ = job.reply.send(mcp::handle(&job.line, handler));
            }
        })
        .ok();
    jobs
}

fn ask(jobs: &Sender<Job>, line: String) -> Result<Option<Value>> {
    let (reply, wait) = mpsc::channel();
    jobs.send(Job { line, reply }).ok().context("the engine has ended")?;
    wait.recv().context("the engine has ended")
}

/// Answers requests line by line until the other side closes.
pub fn serve(input: impl Read, mut output: impl Write, jobs: &Sender<Job>) -> Result<()> {
    let mut input = BufReader::new(input);
    let mut line = Vec::new();
    loop {
        line.clear();
        if input.by_ref().take(MAX_LINE).read_until(b'\n', &mut line)? == 0 {
            return Ok(());
        }
        if line.len() as u64 >= MAX_LINE {
            bail!("message too long");
        }
        let text = String::from_utf8_lossy(&line);
        if text.trim().is_empty() {
            continue;
        }
        if let Some(response) = ask(jobs, text.trim().to_string())? {
            let mut bytes = serde_json::to_vec(&response)?;
            bytes.push(b'\n');
            output.write_all(&bytes)?;
            output.flush()?;
        }
    }
}

pub fn new_token() -> Result<String> {
    use windows::Win32::Security::Cryptography::{BCRYPT_USE_SYSTEM_PREFERRED_RNG, BCryptGenRandom};
    let mut bytes = [0u8; 32];
    unsafe { BCryptGenRandom(None, &mut bytes, BCRYPT_USE_SYSTEM_PREFERRED_RNG) }
        .ok()
        .context("Windows gave no random numbers")?;
    Ok(bytes.iter().map(|b| format!("{b:02x}")).collect())
}

/// Accepts relays on this PC only. Returns the port.
pub fn listen(token: String, jobs: Sender<Job>) -> Result<u16> {
    let listener =
        TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).context("could not open a local connection")?;
    let port = listener.local_addr()?.port();
    std::thread::Builder::new().name("relay".into()).spawn(move || {
        for stream in listener.incoming().flatten() {
            let (token, jobs) = (token.clone(), jobs.clone());
            std::thread::spawn(move || {
                let _ = welcome(&stream, &token).and_then(|()| serve(&stream, &stream, &jobs));
                let _ = stream.shutdown(Shutdown::Both);
            });
        }
    })?;
    Ok(port)
}

/// The first line has to be the token. Anything else is cut off.
fn welcome(mut stream: &TcpStream, token: &str) -> Result<()> {
    stream.set_nodelay(true)?;
    stream.set_read_timeout(Some(Duration::from_secs(5)))?;
    let mut sent = vec![0u8; token.len() + 1];
    stream.read_exact(&mut sent)?;
    // Compares everything, so the time it takes says nothing about the token.
    let wrong = sent.iter().zip(token.bytes().chain(*b"\n")).fold(0, |acc, (a, b)| acc | (a ^ b));
    if wrong != 0 {
        bail!("wrong token");
    }
    stream.set_read_timeout(None)?;
    Ok(())
}

/// Port and token of the app that started us, if one did.
pub fn relay_target() -> Option<(u16, String)> {
    let port = std::env::var(PORT_VAR).ok()?.parse().ok()?;
    let token = std::env::var(TOKEN_VAR).ok().filter(|t| t.len() == 64)?;
    Some((port, token))
}

/// Passes standard input and output on to the app.
pub fn relay(port: u16, token: &str) -> Result<()> {
    let mut stream = TcpStream::connect((Ipv4Addr::LOCALHOST, port)).context("ClaudeDive is not running")?;
    stream.set_nodelay(true)?;
    writeln!(stream, "{token}")?;
    let mut to_app = stream.try_clone()?;
    std::thread::spawn(move || {
        let _ = std::io::copy(&mut std::io::stdin().lock(), &mut to_app);
        let _ = to_app.shutdown(Shutdown::Write);
    });
    // Line by line: the standard output of Rust is line buffered, and Claude
    // Code waits for every answer.
    std::io::copy(&mut stream, &mut std::io::stdout().lock())?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn fake_engine() -> Sender<Job> {
        let (jobs, inbox) = mpsc::channel::<Job>();
        std::thread::spawn(move || {
            for job in inbox {
                let _ = job.reply.send(Some(serde_json::json!({"echo": job.line})));
            }
        });
        jobs
    }

    #[test]
    fn only_the_right_token_gets_an_answer() {
        let token = new_token().unwrap();
        assert_eq!(token.len(), 64);
        assert_ne!(token, new_token().unwrap());
        let port = listen(token.clone(), fake_engine()).unwrap();
        let talk = |first: &str| {
            let mut stream = TcpStream::connect((Ipv4Addr::LOCALHOST, port)).unwrap();
            stream.set_read_timeout(Some(Duration::from_secs(5))).unwrap();
            let _ = write!(stream, "{first}\nhello\n");
            let mut answer = String::new();
            let _ = BufReader::new(stream).read_line(&mut answer);
            answer
        };
        assert_eq!(talk(&token), "{\"echo\":\"hello\"}\n");
        assert_eq!(talk(&"0".repeat(64)), "");
        assert_eq!(talk(""), "");
    }
}
