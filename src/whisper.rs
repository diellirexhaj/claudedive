//! Better dictation with Whisper, as an optional download.
//!
//! The Windows recogniser finds the wake word and shows live text; Whisper
//! then listens to the same few seconds again and writes the final text. It
//! runs on this PC as a separate program (whisper.cpp), and the recording is
//! handed over in memory. Without it, the Windows text is used.

use crate::config::data_dir;
use crate::win::process::{Job, hide_console};
use anyhow::{Context as _, Result, bail};
use std::io::{Read, Write};
use std::net::{Ipv4Addr, TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};

struct Download {
    file: &'static str,
    url: &'static str,
    megabytes: u32,
    sha256: &'static str,
}

/// Fixed versions with their checksums: a changed file is refused.
const PROGRAM: Download = Download {
    file: "whisper-bin-x64.zip",
    url: "https://github.com/ggml-org/whisper.cpp/releases/download/b5907/whisper-bin-x64.zip",
    megabytes: 9,
    sha256: "ecca07b277d943e9b9f4712856a144b857271a6b333104e511e1988e80db582b",
};
const MODEL: Download = Download {
    file: "ggml-small.en-q5_1.bin",
    url: "https://huggingface.co/ggerganov/whisper.cpp/resolve/5359861c739e955e79d9a303bcbc70fb988958b1/ggml-small.en-q5_1.bin",
    megabytes: 190,
    sha256: "bfdff4894dcb76bbf647d56263ea2a96645423f1669176f4844a1bf8e478ad30",
};

const ANSWER_LIMIT: Duration = Duration::from_secs(8);

fn folder() -> PathBuf {
    data_dir().join("whisper")
}

fn find_server(dir: &Path, depth: u8) -> Option<PathBuf> {
    let entries: Vec<PathBuf> = std::fs::read_dir(dir).ok()?.flatten().map(|e| e.path()).collect();
    entries
        .iter()
        .find(|p| p.file_name().is_some_and(|n| n.eq_ignore_ascii_case("whisper-server.exe")))
        .cloned()
        .or_else(|| {
            entries.iter().filter(|p| depth > 0 && p.is_dir()).find_map(|p| find_server(p, depth - 1))
        })
}

fn installed_at(dir: &Path) -> Option<(PathBuf, PathBuf)> {
    let model = dir.join(MODEL.file);
    Some((find_server(&dir.join("program"), 3)?, model.is_file().then_some(model)?))
}

pub fn installed() -> bool {
    installed_at(&folder()).is_some()
}

fn sha256(path: &Path) -> Result<String> {
    use windows::Win32::Security::Cryptography::{BCRYPT_SHA256_ALG_HANDLE, BCryptHash};
    let bytes = std::fs::read(path)?;
    let mut hash = [0u8; 32];
    unsafe { BCryptHash(BCRYPT_SHA256_ALG_HANDLE, None, &bytes, &mut hash) }.ok()?;
    Ok(hash.iter().map(|b| format!("{b:02x}")).collect())
}

/// Tools that are part of Windows, by full path, so that nothing else with the
/// same name can take their place.
fn system_tool(name: &str) -> PathBuf {
    let root = std::env::var_os("SystemRoot").map_or_else(|| PathBuf::from(r"C:\Windows"), PathBuf::from);
    root.join("System32").join(name)
}

fn download(what: &Download, dir: &Path) -> Result<PathBuf> {
    let target = dir.join(what.file);
    if target.is_file() && sha256(&target)? == what.sha256 {
        return Ok(target);
    }
    println!("Downloading {} ({} MB) from {}", what.file, what.megabytes, what.url);
    let partial = dir.join(format!("{}.part", what.file));
    let fine = Command::new(system_tool("curl.exe"))
        .args(["--fail", "--location", "--proto", "=https", "--progress-bar", "--output"])
        .arg(&partial)
        .arg(what.url)
        .status()
        .context("could not start the downloader that comes with Windows")?
        .success();
    if !fine {
        let _ = std::fs::remove_file(&partial);
        bail!("the download of {} did not finish", what.file);
    }
    let found = sha256(&partial)?;
    if found != what.sha256 {
        let _ = std::fs::remove_file(&partial);
        bail!("{} is not the expected file (checksum {found}), so it was deleted", what.file);
    }
    std::fs::rename(&partial, &target)?;
    Ok(target)
}

pub fn install() -> Result<()> {
    let dir = folder();
    std::fs::create_dir_all(&dir)?;
    let archive = download(&PROGRAM, &dir)?;
    let program = dir.join("program");
    if find_server(&program, 3).is_none() {
        std::fs::create_dir_all(&program)?;
        let unpacked =
            Command::new(system_tool("tar.exe")).arg("-xf").arg(&archive).arg("-C").arg(&program).status()?;
        if !unpacked.success() || find_server(&program, 3).is_none() {
            bail!("the program could not be unpacked into {}", program.display());
        }
    }
    download(&MODEL, &dir)?;
    let start = Instant::now();
    Whisper::start()?;
    println!(
        "Whisper works ({:.1} s to load). ClaudeDive uses it from its next start on.",
        start.elapsed().as_secs_f64()
    );
    Ok(())
}

pub fn remove() -> Result<()> {
    if folder().exists() {
        std::fs::remove_dir_all(folder())?;
    }
    Ok(())
}

pub struct Whisper {
    child: Child,
    port: u16,
    path: String,
    _job: Job,
}

impl Whisper {
    /// Loads the model. Takes a second or two, so do it before it is needed.
    pub fn start() -> Result<Whisper> {
        let (server, model) = installed_at(&folder()).context("Whisper is not installed")?;
        // Free at this moment; whisper-server cannot pick a port itself.
        let port = TcpListener::bind((Ipv4Addr::LOCALHOST, 0))?.local_addr()?.port();
        // Other programs on this PC could reach the port but do not know the path.
        let path = format!("/{}", crate::host::new_token()?);
        let threads = std::thread::available_parallelism().map_or(4, |n| (n.get() / 2).clamp(2, 8));
        let mut command = Command::new(&server);
        command
            .current_dir(server.parent().context("no program folder")?)
            .arg("-m")
            .arg(&model)
            .args(["--host", "127.0.0.1", "--port", &port.to_string(), "--request-path", &path])
            .args(["-t", &threads.to_string(), "-l", "en", "-nt", "-sns", "-bs", "1", "-bo", "1"])
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null());
        hide_console(&mut command);
        let child = command.spawn().context("whisper-server does not start")?;
        let job = Job::containing(&child)?;
        let mut whisper = Whisper { child, port, path, _job: job };
        let start = Instant::now();
        while TcpStream::connect((Ipv4Addr::LOCALHOST, port)).is_err() {
            if let Some(status) = whisper.child.try_wait()? {
                bail!("whisper-server ended right away ({status})");
            }
            if start.elapsed() > Duration::from_secs(30) {
                bail!("whisper-server does not answer");
            }
            std::thread::sleep(Duration::from_millis(50));
        }
        Ok(whisper)
    }

    /// `prompt` shows the model how words are spelled, above all the wake word.
    pub fn transcribe(&self, wav: &[u8], prompt: &str) -> Result<String> {
        const EDGE: &str = "claudedive-form-boundary";
        let mut body = Vec::with_capacity(wav.len() + 1024);
        for (name, value) in [("response_format", "text"), ("temperature", "0.0"), ("prompt", prompt)] {
            write!(body, "--{EDGE}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{value}\r\n")?;
        }
        write!(
            body,
            "--{EDGE}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"speech.wav\"\r\nContent-Type: audio/wav\r\n\r\n"
        )?;
        body.extend_from_slice(wav);
        write!(body, "\r\n--{EDGE}--\r\n")?;

        let mut stream = TcpStream::connect((Ipv4Addr::LOCALHOST, self.port))?;
        stream.set_read_timeout(Some(ANSWER_LIMIT))?;
        write!(
            stream,
            "POST {}/inference HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\nContent-Type: multipart/form-data; boundary={EDGE}\r\nContent-Length: {}\r\n\r\n",
            self.path,
            body.len()
        )?;
        stream.write_all(&body)?;
        let mut answer = Vec::new();
        stream.read_to_end(&mut answer)?;
        answer_text(&answer)
    }
}

impl Drop for Whisper {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

/// The text of an HTTP answer, without marks such as "[BLANK_AUDIO]".
fn answer_text(answer: &[u8]) -> Result<String> {
    let answer = String::from_utf8_lossy(answer);
    let (head, body) = answer.split_once("\r\n\r\n").context("Whisper gave no answer")?;
    if !head.lines().next().is_some_and(|l| l.contains(" 200")) {
        bail!("Whisper answered: {}", head.lines().next().unwrap_or(""));
    }
    let mut text = String::new();
    let mut depth = 0u32;
    for c in body.chars() {
        match c {
            '[' | '(' => depth += 1,
            ']' | ')' => depth = depth.saturating_sub(1),
            _ if depth == 0 => text.push(c),
            _ => {}
        }
    }
    Ok(text.split_whitespace().collect::<Vec<_>>().join(" "))
}

/// Wraps raw 16-bit sound into a wave file in memory.
pub fn wave(samples: &[u8], channels: u16, rate: u32) -> Vec<u8> {
    let block = channels * 2;
    let mut out = Vec::with_capacity(samples.len() + 44);
    out.extend(b"RIFF");
    out.extend((36 + samples.len() as u32).to_le_bytes());
    out.extend(b"WAVEfmt ");
    out.extend(16u32.to_le_bytes());
    out.extend(1u16.to_le_bytes());
    out.extend(channels.to_le_bytes());
    out.extend(rate.to_le_bytes());
    out.extend((rate * u32::from(block)).to_le_bytes());
    out.extend(block.to_le_bytes());
    out.extend(16u16.to_le_bytes());
    out.extend(b"data");
    out.extend((samples.len() as u32).to_le_bytes());
    out.extend(samples);
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn answers_are_cleaned() {
        let ok = b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n\r\n Claude, open\n my downloads. [BLANK_AUDIO] (music)\n";
        assert_eq!(answer_text(ok).unwrap(), "Claude, open my downloads.");
        assert!(answer_text(b"HTTP/1.1 404 Not Found\r\n\r\n").is_err());
        assert!(answer_text(b"").is_err());
    }

    #[test]
    fn a_wave_file_has_a_correct_header() {
        let file = wave(&[0; 320], 1, 16000);
        assert_eq!(file.len(), 364);
        assert_eq!(&file[..4], b"RIFF");
        assert_eq!(u32::from_le_bytes(file[4..8].try_into().unwrap()), 356);
        assert_eq!(u32::from_le_bytes(file[28..32].try_into().unwrap()), 32000);
    }

    #[test]
    fn the_checksum_is_sha256() {
        let path = std::env::temp_dir().join(format!("claudedive-sum-{}", std::process::id()));
        std::fs::write(&path, "abc").unwrap();
        assert_eq!(
            sha256(&path).unwrap(),
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
        );
        std::fs::remove_file(path).unwrap();
    }
}
