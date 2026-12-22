//! Drives Claude Code: one `claude -p` process with streaming JSON both ways.
//!
//! The process stays open between tasks, so a task starts without waiting for
//! Claude Code to load, and a message sent while it works changes the running
//! task. Claude Code runs with its built-in tools, settings, hooks and other
//! MCP servers switched off; it can use the ClaudeDive tools and nothing else.

use crate::config::{Settings, home_dir};
use anyhow::{Context as _, Result, bail};
use serde_json::{Value, json};
use std::collections::VecDeque;
use std::io::{BufRead, BufReader, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::{Arc, Mutex};

pub const PORT_VAR: &str = "CLAUDEDIVE_PORT";
pub const TOKEN_VAR: &str = "CLAUDEDIVE_TOKEN";

pub const SIGN_IN_HINT: &str =
    "Claude Code is not signed in. Open a terminal, run claude, use /login, then try again.";

#[derive(Clone, Debug, PartialEq)]
pub enum Event {
    /// The model wrote something before it was finished.
    Text(String),
    /// A tool call starts: tool name and arguments.
    Tool(String, Value),
    /// How long the model itself took, in seconds, without this PC's share.
    Took(f64),
    Done(String),
    Failed(String),
    /// The process ended; no more events follow.
    Closed(String),
}

pub fn find(settings: &Settings) -> Option<PathBuf> {
    let configured = settings.claude_path.trim().trim_matches('"');
    if !configured.is_empty() {
        let path = PathBuf::from(configured);
        return path.is_file().then_some(path);
    }
    let names: &[&str] = if cfg!(windows) { &["claude.exe", "claude.cmd"] } else { &["claude"] };
    let on_path =
        std::env::var_os("PATH").into_iter().flat_map(|p| std::env::split_paths(&p).collect::<Vec<_>>());
    let usual = [home_dir().join(".local").join("bin")]
        .into_iter()
        .chain(std::env::var_os("APPDATA").map(|d| PathBuf::from(d).join("npm")));
    on_path
        .chain(usual)
        .filter(|dir| dir.is_absolute())
        .flat_map(|dir| names.iter().map(move |n| dir.join(n)))
        .find(|p| p.is_file())
}

/// Variables of a surrounding Claude Code session would make the child think
/// it runs inside that session.
fn is_host_variable(name: &str) -> bool {
    matches!(name, "CLAUDECODE" | "CLAUDE_PID")
        || ["CLAUDE_CODE_", "CLAUDE_AGENT_SDK_"].iter().any(|p| name.starts_with(p))
            && !matches!(
                name,
                "CLAUDE_CODE_USE_BEDROCK"
                    | "CLAUDE_CODE_USE_VERTEX"
                    | "CLAUDE_CODE_USE_FOUNDRY"
                    | "CLAUDE_CODE_OAUTH_TOKEN"
                    | "CLAUDE_CODE_GIT_BASH_PATH"
            )
}

/// The tool server entry. The token goes through the environment: a command
/// line can be read by other programs and a file would stay on disk.
fn mcp_config(exe: &Path) -> String {
    let mut env = serde_json::Map::new();
    for name in [PORT_VAR, TOKEN_VAR] {
        env.insert(name.into(), format!("${{{name}}}").into());
    }
    json!({"mcpServers": {crate::mcp::NAME: {
        "type": "stdio",
        "command": exe.to_string_lossy(),
        "args": ["mcp"],
        "env": env,
    }}})
    .to_string()
}

pub fn arguments(settings: &Settings, exe: &Path, resume: Option<&str>) -> Vec<String> {
    let mut args: Vec<String> = [
        "-p",
        "--input-format",
        "stream-json",
        "--output-format",
        "stream-json",
        "--verbose",
        "--strict-mcp-config",
        "--tools",
        "",
        "--allowedTools",
        "mcp__claudedive__*",
        "--permission-mode",
        "dontAsk",
        "--setting-sources",
        "",
        "--disable-slash-commands",
        "--no-chrome",
    ]
    .map(String::from)
    .to_vec();
    let mut pair = |key: &str, value: String| args.extend([key.to_string(), value]);
    pair("--model", settings.model.clone());
    pair("--mcp-config", mcp_config(exe));
    pair("--system-prompt", crate::prompt::SYSTEM.to_string());
    if !settings.effort.is_empty() {
        pair("--effort", settings.effort.clone());
    }
    if let Some(id) = resume {
        pair("--resume", id.to_string());
    }
    args
}

/// Turns stream-json lines into events.
#[derive(Default)]
pub struct Parser {
    pub session_id: Option<String>,
    auth_error: bool,
}

impl Parser {
    pub fn feed(&mut self, line: &str) -> Vec<Event> {
        let Ok(message) = serde_json::from_str::<Value>(line.trim()) else {
            return Vec::new();
        };
        if let Some(id) = message["session_id"].as_str().filter(|s| !s.is_empty()) {
            self.session_id = Some(id.to_string());
        }
        match message["type"].as_str() {
            Some("system") => self.system(&message),
            Some("assistant") => self.assistant(&message),
            Some("result") => {
                let took = message["duration_api_ms"].as_f64().map(|ms| Event::Took(ms / 1000.0));
                took.into_iter().chain([self.result(&message)]).collect()
            }
            _ => Vec::new(),
        }
    }

    fn system(&mut self, message: &Value) -> Vec<Event> {
        if message["subtype"] == "api_retry" && message["error_status"] == 401 {
            self.auth_error = true;
        }
        let failed = message["subtype"] == "init"
            && message["mcp_servers"].as_array().is_some_and(|servers| {
                servers.iter().any(|s| s["name"] == crate::mcp::NAME && s["status"] == "failed")
            });
        if failed {
            vec![Event::Failed("The ClaudeDive tool server did not start.".into())]
        } else {
            Vec::new()
        }
    }

    fn assistant(&mut self, message: &Value) -> Vec<Event> {
        if let Some(error) = message["error"].as_str() {
            // The result line that follows reports it.
            self.auth_error |= error == "authentication_failed";
            return Vec::new();
        }
        let Some(blocks) = message["message"]["content"].as_array() else {
            return Vec::new();
        };
        blocks
            .iter()
            .filter_map(|block| match block["type"].as_str() {
                Some("text") => {
                    let text = block["text"].as_str().unwrap_or("").trim();
                    (!text.is_empty()).then(|| Event::Text(text.to_string()))
                }
                Some("tool_use") => {
                    let name = block["name"].as_str().unwrap_or("");
                    let short = name.strip_prefix("mcp__claudedive__").unwrap_or(name);
                    Some(Event::Tool(short.to_string(), block["input"].clone()))
                }
                _ => None,
            })
            .collect()
    }

    fn result(&mut self, message: &Value) -> Event {
        let mut text = message["result"].as_str().unwrap_or("").trim().to_string();
        let subtype = message["subtype"].as_str().unwrap_or("");
        if message["is_error"] != true && !subtype.starts_with("error") {
            return Event::Done(text);
        }
        if self.auth_error || message["api_error_status"] == 401 || looks_like_sign_in_problem(&text) {
            self.auth_error = false;
            return Event::Failed(SIGN_IN_HINT.into());
        }
        if text.is_empty() {
            let errors: Vec<&str> =
                message["errors"].as_array().into_iter().flatten().filter_map(Value::as_str).collect();
            text = if errors.is_empty() {
                format!("Claude Code stopped with an error ({subtype}).")
            } else {
                errors.join("; ")
            };
        }
        Event::Failed(text)
    }
}

fn looks_like_sign_in_problem(text: &str) -> bool {
    let low = text.to_lowercase();
    [
        "failed to authenticate",
        "authentication_error",
        "oauth access token has expired",
        "not logged in",
        "please run /login",
    ]
    .iter()
    .any(|s| low.contains(s))
}

pub fn looks_like_lost_session(text: &str) -> bool {
    let low = text.to_lowercase();
    low.contains("no conversation found") || (low.contains("session") && low.contains("not found"))
}

/// A running Claude Code process.
pub struct Session {
    child: Child,
    stdin: ChildStdin,
    session_id: Arc<Mutex<Option<String>>>,
    #[cfg(windows)]
    _job: crate::win::process::Job,
}

impl Session {
    /// Starts Claude Code. `on_event` is called from a reader thread.
    pub fn start(
        settings: &Settings,
        port: u16,
        token: &str,
        resume: Option<&str>,
        on_event: impl Fn(Event) + Send + 'static,
    ) -> Result<Session> {
        let Some(claude) = find(settings) else {
            bail!(
                "Claude Code was not found. Install it from https://claude.com/claude-code, then try again."
            );
        };
        let exe = std::env::current_exe().context("could not find the ClaudeDive program file")?;
        // An empty folder of our own: no CLAUDE.md or project files get picked up.
        let work = crate::config::data_dir().join("work");
        std::fs::create_dir_all(&work)?;

        let mut command = Command::new(&claude);
        command
            .args(arguments(settings, &exe, resume))
            .current_dir(&work)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        for (name, _) in std::env::vars_os() {
            if name.to_str().is_some_and(is_host_variable) {
                command.env_remove(name);
            }
        }
        command
            .env(PORT_VAR, port.to_string())
            .env(TOKEN_VAR, token)
            .env("ENABLE_CLAUDEAI_MCP_SERVERS", "false")
            // Have the tools ready before the first model turn.
            .env("MCP_CONNECTION_NONBLOCKING", "false")
            // Allowing or denying a step can take a minute, and act runs many steps.
            .env("MCP_TOOL_TIMEOUT", "600000")
            // A busy PC can take long to start a second process.
            .env("MCP_TIMEOUT", "90000");
        crate::win::process::hide_console(&mut command);

        let mut child = command.spawn().with_context(|| format!("could not start {}", claude.display()))?;
        #[cfg(windows)]
        let job = crate::win::process::Job::containing(&child)?;
        let (Some(stdin), Some(stdout), Some(stderr)) =
            (child.stdin.take(), child.stdout.take(), child.stderr.take())
        else {
            bail!("could not connect to Claude Code");
        };

        let tail = Arc::new(Mutex::new(VecDeque::<String>::new()));
        let tail_writer = Arc::clone(&tail);
        let errors = std::thread::spawn(move || {
            for line in BufReader::new(stderr).lines().map_while(Result::ok) {
                let mut tail = tail_writer.lock().unwrap_or_else(|e| e.into_inner());
                if tail.len() == 20 {
                    tail.pop_front();
                }
                tail.push_back(line);
            }
        });

        let session_id = Arc::new(Mutex::new(None));
        let id_writer = Arc::clone(&session_id);
        std::thread::spawn(move || {
            let mut parser = Parser::default();
            let mut reader = BufReader::new(stdout);
            let mut line = Vec::new();
            while matches!(reader.read_until(b'\n', &mut line), Ok(n) if n > 0) {
                let events = parser.feed(&String::from_utf8_lossy(&line));
                line.clear();
                *id_writer.lock().unwrap_or_else(|e| e.into_inner()) = parser.session_id.clone();
                events.into_iter().for_each(&on_event);
            }
            let _ = errors.join();
            let tail = tail.lock().unwrap_or_else(|e| e.into_inner());
            let last = tail.iter().rev().find(|l| !l.trim().is_empty()).cloned().unwrap_or_default();
            on_event(Event::Closed(if looks_like_sign_in_problem(&last) {
                SIGN_IN_HINT.into()
            } else {
                last
            }));
        });

        Ok(Session {
            child,
            stdin,
            session_id,
            #[cfg(windows)]
            _job: job,
        })
    }

    pub fn session_id(&self) -> Option<String> {
        self.session_id.lock().unwrap_or_else(|e| e.into_inner()).clone()
    }

    pub fn alive(&mut self) -> bool {
        matches!(self.child.try_wait(), Ok(None))
    }

    fn write(&mut self, message: &Value) -> bool {
        writeln!(self.stdin, "{message}").and_then(|()| self.stdin.flush()).is_ok()
    }

    /// Sends a user message: a new task, or a change to the running one.
    pub fn send(&mut self, text: &str) -> bool {
        self.write(&json!({
            "type": "user",
            "message": {"role": "user", "content": [{"type": "text", "text": text}]},
        }))
    }

    /// Asks Claude Code to stop the current turn but stay open.
    pub fn interrupt(&mut self) -> bool {
        self.write(&json!({
            "type": "control_request",
            "request_id": "claudedive-stop",
            "request": {"subtype": "interrupt"},
        }))
    }

    pub fn kill(mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
        // Dropping the job ends everything Claude Code started, too.
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn feed(lines: &[&str]) -> Vec<Event> {
        let mut parser = Parser::default();
        lines.iter().flat_map(|l| parser.feed(l)).collect()
    }

    #[test]
    fn a_normal_run() {
        let events = feed(&[
            r#"{"type":"system","subtype":"init","session_id":"abc","mcp_servers":[{"name":"claudedive","status":"connected"}]}"#,
            r#"{"type":"assistant","message":{"content":[{"type":"thinking","thinking":"x"},{"type":"tool_use","name":"mcp__claudedive__open","input":{"target":"notepad"}}]}}"#,
            r#"{"type":"user","message":{"content":[]}}"#,
            "not json",
            r#"{"type":"result","subtype":"success","is_error":false,"result":"Opened Notepad."}"#,
        ]);
        assert_eq!(
            events,
            [Event::Tool("open".into(), json!({"target": "notepad"})), Event::Done("Opened Notepad.".into())]
        );
    }

    #[test]
    fn sign_in_problems_give_the_hint() {
        let events = feed(&[
            r#"{"type":"assistant","error":"authentication_failed","message":{"content":[{"type":"text","text":"x"}]}}"#,
            r#"{"type":"result","subtype":"success","is_error":true,"result":"Failed"}"#,
        ]);
        assert_eq!(events, [Event::Failed(SIGN_IN_HINT.into())]);
    }

    #[test]
    fn errors_without_text_name_the_reason() {
        assert_eq!(
            feed(&[r#"{"type":"result","subtype":"error_max_turns","is_error":true}"#]),
            [Event::Failed("Claude Code stopped with an error (error_max_turns).".into())]
        );
        assert_eq!(
            feed(&[
                r#"{"type":"result","subtype":"error_during_execution","is_error":true,"errors":["a","b"]}"#
            ]),
            [Event::Failed("a; b".into())]
        );
        assert!(matches!(
            feed(&[
                r#"{"type":"system","subtype":"init","mcp_servers":[{"name":"claudedive","status":"failed"}]}"#
            ])[..],
            [Event::Failed(_)]
        ));
    }

    #[test]
    fn only_our_tools_and_no_secret_on_the_command_line() {
        let args = arguments(&Settings::default(), Path::new("C:\\x\\claudedive.exe"), Some("id-1"));
        let value = |key: &str| args.iter().position(|a| a == key).map(|i| args[i + 1].as_str());
        assert_eq!(value("--tools"), Some(""));
        assert_eq!(value("--allowedTools"), Some("mcp__claudedive__*"));
        assert_eq!(value("--setting-sources"), Some(""));
        assert_eq!(value("--resume"), Some("id-1"));
        assert!(args.iter().any(|a| a == "--strict-mcp-config"));
        let config: Value = serde_json::from_str(value("--mcp-config").unwrap()).unwrap();
        assert_eq!(config["mcpServers"]["claudedive"]["env"][TOKEN_VAR], "${CLAUDEDIVE_TOKEN}");
    }

    #[test]
    fn variables_of_a_surrounding_session_are_dropped() {
        assert!(is_host_variable("CLAUDECODE") && is_host_variable("CLAUDE_CODE_SESSION_ID"));
        assert!(!is_host_variable("CLAUDE_CODE_USE_BEDROCK") && !is_host_variable("PATH"));
        assert!(!is_host_variable("ANTHROPIC_API_KEY") && !is_host_variable("CLAUDE_CONFIG_DIR"));
    }
}
