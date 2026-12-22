//! Two plain text files the user can read, edit and delete:
//! `memory.md` with preferences, and `history.jsonl` with what was done.

use crate::config::data_dir;
use anyhow::Result;
use std::io::{Read, Seek, SeekFrom, Write};
use std::path::Path;
use std::time::{SystemTime, UNIX_EPOCH};

const HISTORY_LIMIT: u64 = 2 * 1024 * 1024;

pub fn read() -> String {
    std::fs::read_to_string(data_dir().join("memory.md")).unwrap_or_default()
}

pub fn add(fact: &str) -> Result<()> {
    add_to(&data_dir().join("memory.md"), fact)
}

fn add_to(path: &Path, fact: &str) -> Result<()> {
    let mut text = std::fs::read_to_string(path).unwrap_or_default();
    let line = format!("- {fact}");
    if text.lines().any(|l| l == line) {
        return Ok(());
    }
    if !text.is_empty() && !text.ends_with('\n') {
        text.push('\n');
    }
    text += &line;
    text.push('\n');
    crate::config::write_atomic(path, &text)
}

/// Notes one step. Typed text and screenshots never get in here.
pub fn log(tool: &str, what: &str, result: &str) {
    let time = SystemTime::now().duration_since(UNIX_EPOCH).map_or(0, |d| d.as_secs());
    let line = serde_json::json!({"time": time, "tool": tool, "what": what, "result": result});
    // Failing to write the history must not fail the step.
    let _ = append(&data_dir().join("history.jsonl"), &format!("{line}\n"));
}

fn append(path: &Path, line: &str) -> std::io::Result<()> {
    if let Some(dir) = path.parent() {
        std::fs::create_dir_all(dir)?;
    }
    if std::fs::metadata(path).is_ok_and(|m| m.len() > HISTORY_LIMIT) {
        std::fs::rename(path, path.with_extension("old.jsonl"))?;
    }
    std::fs::OpenOptions::new().create(true).append(true).open(path)?.write_all(line.as_bytes())
}

/// The last `count` lines of the history, oldest first.
pub fn history(count: usize) -> Vec<serde_json::Value> {
    let Ok(mut file) = std::fs::File::open(data_dir().join("history.jsonl")) else {
        return Vec::new();
    };
    let start = file.metadata().map_or(0, |m| m.len()).saturating_sub(256 * 1024);
    let mut bytes = Vec::new();
    if file.seek(SeekFrom::Start(start)).is_err() || file.read_to_end(&mut bytes).is_err() {
        return Vec::new();
    }
    let text = String::from_utf8_lossy(&bytes);
    let mut lines: Vec<_> = text.lines().filter_map(|l| serde_json::from_str(l).ok()).collect();
    lines.split_off(lines.len().saturating_sub(count))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn facts_are_added_once() {
        let dir = std::env::temp_dir().join(format!("claudedive-mem-{}", std::process::id()));
        let path = dir.join("memory.md");
        crate::config::write_atomic(&path, "- I use Firefox").unwrap();
        add_to(&path, "Reply in German").unwrap();
        add_to(&path, "Reply in German").unwrap();
        assert_eq!(std::fs::read_to_string(&path).unwrap(), "- I use Firefox\n- Reply in German\n");
        std::fs::remove_dir_all(dir).unwrap();
    }
}
