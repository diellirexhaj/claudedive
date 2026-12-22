//! User settings in `~/.claudedive/settings.json`.
//!
//! A hand-edited file must never stop the app from starting, so every field is
//! read on its own: a wrong type falls back to that field's default and unknown
//! keys (including those of the old Python version) are kept when saving.

use serde_json::{Map, Value, json};
use std::path::{Path, PathBuf};

/// The models offered in the menu: id, name, short name for the command line.
/// Any other id works, too, when it is written into the settings file.
pub const MODELS: [(&str, &str, &str); 4] = [
    ("claude-opus-5-6", "Opus 5.6", "opus"),
    ("claude-sonnet-5-6", "Sonnet 5.6", "sonnet"),
    ("claude-haiku-5-5", "Haiku 5.5", "haiku"),
    ("claude-fable-5-2", "Fable 5.2", "fable"),
];

/// "sonnet", "Sonnet 5.6" or a full id to the id.
pub fn model_id(name: &str) -> String {
    let wanted = name.trim();
    MODELS
        .iter()
        .find(|(id, label, short)| [id, label, short].iter().any(|n| n.eq_ignore_ascii_case(wanted)))
        .map_or_else(|| wanted.to_string(), |(id, ..)| id.to_string())
}

pub fn model_label(id: &str) -> &str {
    MODELS.iter().find(|(known, ..)| *known == id).map_or(id, |(_, label, _)| label)
}

#[derive(Clone, Debug, PartialEq)]
pub struct Settings {
    pub model: String,
    /// Claude Code effort level; empty means Claude Code's own default.
    pub effort: String,
    pub claude_path: String,
    pub custom_instructions: String,
    pub hotkey: String,
    pub wake_word: String,
    pub always_listen: bool,
    pub listen_during_tasks: bool,
    pub conversation_seconds: f64,
    /// "auto" speaks replies to spoken requests, "always", or "never".
    pub speak_replies: String,
    pub confirm_risky: bool,
    pub allow_commands: bool,
    pub command_timeout: f64,
    pub pointer_speed: f64,
    pub caption_seconds: f64,
    pub annotation_seconds: f64,
    pub max_screenshot_width: u32,
    pub keep_history: bool,
    /// Show ClaudeDive's own windows in screenshots and screen recordings, to
    /// film a demo. Claude then sees them, too.
    pub visible_in_recordings: bool,
}

impl Default for Settings {
    fn default() -> Self {
        Self {
            model: "claude-opus-5-6".into(),
            effort: "low".into(),
            claude_path: String::new(),
            custom_instructions: String::new(),
            hotkey: "ctrl+shift+space".into(),
            wake_word: "claude".into(),
            always_listen: true,
            listen_during_tasks: true,
            conversation_seconds: 20.0,
            speak_replies: "auto".into(),
            confirm_risky: true,
            allow_commands: true,
            command_timeout: 30.0,
            pointer_speed: 2.5,
            caption_seconds: 6.0,
            annotation_seconds: 12.0,
            max_screenshot_width: 1280,
            keep_history: true,
            visible_in_recordings: false,
        }
    }
}

pub fn data_dir() -> PathBuf {
    if let Some(dir) = std::env::var_os("CLAUDEDIVE_HOME") {
        return PathBuf::from(dir);
    }
    home_dir().join(".claudedive")
}

pub fn home_dir() -> PathBuf {
    std::env::var_os("USERPROFILE")
        .or_else(|| std::env::var_os("HOME"))
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("."))
}

pub fn settings_path() -> PathBuf {
    data_dir().join("settings.json")
}

fn string(map: &Map<String, Value>, key: &str, out: &mut String) {
    if let Some(Value::String(s)) = map.get(key) {
        *out = s.trim().to_string();
    }
}

fn boolean(map: &Map<String, Value>, key: &str, out: &mut bool) {
    if let Some(Value::Bool(b)) = map.get(key) {
        *out = *b;
    }
}

fn number(map: &Map<String, Value>, key: &str, min: f64, max: f64, out: &mut f64) {
    if let Some(n) = map.get(key).and_then(Value::as_f64) {
        *out = n.clamp(min, max);
    }
}

impl Settings {
    pub fn from_map(map: &Map<String, Value>) -> Self {
        let defaults = Self::default();
        let mut s = defaults.clone();
        string(map, "model", &mut s.model);
        string(map, "effort", &mut s.effort);
        string(map, "claude_path", &mut s.claude_path);
        string(map, "custom_instructions", &mut s.custom_instructions);
        string(map, "hotkey", &mut s.hotkey);
        string(map, "wake_word", &mut s.wake_word);
        string(map, "speak_replies", &mut s.speak_replies);
        boolean(map, "always_listen", &mut s.always_listen);
        boolean(map, "listen_during_tasks", &mut s.listen_during_tasks);
        boolean(map, "confirm_risky", &mut s.confirm_risky);
        boolean(map, "allow_commands", &mut s.allow_commands);
        boolean(map, "keep_history", &mut s.keep_history);
        boolean(map, "visible_in_recordings", &mut s.visible_in_recordings);
        number(map, "conversation_seconds", 0.0, 300.0, &mut s.conversation_seconds);
        number(map, "command_timeout", 2.0, 300.0, &mut s.command_timeout);
        number(map, "pointer_speed", 0.25, 4.0, &mut s.pointer_speed);
        number(map, "caption_seconds", 1.0, 60.0, &mut s.caption_seconds);
        number(map, "annotation_seconds", 2.0, 600.0, &mut s.annotation_seconds);
        let mut width = f64::from(s.max_screenshot_width);
        number(map, "max_screenshot_width", 640.0, 3840.0, &mut width);
        s.max_screenshot_width = width as u32;

        if s.model.is_empty() {
            s.model = defaults.model;
        }
        if s.wake_word.is_empty() {
            s.wake_word = defaults.wake_word;
        }
        if s.hotkey.is_empty() {
            s.hotkey = defaults.hotkey;
        }
        if !matches!(s.speak_replies.as_str(), "auto" | "always" | "never") {
            s.speak_replies = defaults.speak_replies;
        }
        if !matches!(s.effort.as_str(), "" | "low" | "medium" | "high" | "xhigh" | "max") {
            s.effort = defaults.effort;
        }
        s
    }

    pub fn load() -> Self {
        Self::load_from(&settings_path())
    }

    pub fn load_from(path: &Path) -> Self {
        Self::from_map(&read_map(path))
    }

    fn to_map(&self) -> Map<String, Value> {
        let value = json!({
            "model": self.model,
            "effort": self.effort,
            "claude_path": self.claude_path,
            "custom_instructions": self.custom_instructions,
            "hotkey": self.hotkey,
            "wake_word": self.wake_word,
            "always_listen": self.always_listen,
            "listen_during_tasks": self.listen_during_tasks,
            "conversation_seconds": self.conversation_seconds,
            "speak_replies": self.speak_replies,
            "confirm_risky": self.confirm_risky,
            "allow_commands": self.allow_commands,
            "command_timeout": self.command_timeout,
            "pointer_speed": self.pointer_speed,
            "caption_seconds": self.caption_seconds,
            "annotation_seconds": self.annotation_seconds,
            "max_screenshot_width": self.max_screenshot_width,
            "keep_history": self.keep_history,
            "visible_in_recordings": self.visible_in_recordings,
        });
        match value {
            Value::Object(map) => map,
            _ => Map::new(),
        }
    }

    /// Writes the settings, keeping keys this version does not know.
    pub fn save_to(&self, path: &Path) -> anyhow::Result<()> {
        let mut map = read_map(path);
        map.extend(self.to_map());
        write_atomic(path, &(serde_json::to_string_pretty(&map)? + "\n"))
    }

    pub fn save(&self) -> anyhow::Result<()> {
        self.save_to(&settings_path())
    }
}

fn read_map(path: &Path) -> Map<String, Value> {
    std::fs::read_to_string(path)
        .ok()
        .and_then(|text| serde_json::from_str::<Value>(text.trim_start_matches('\u{feff}')).ok())
        .and_then(|value| match value {
            Value::Object(map) => Some(map),
            _ => None,
        })
        .unwrap_or_default()
}

pub fn write_atomic(path: &Path, text: &str) -> anyhow::Result<()> {
    if let Some(parent) = path.parent() {
        std::fs::create_dir_all(parent)?;
    }
    let tmp = path.with_extension(format!("tmp{}", std::process::id()));
    std::fs::write(&tmp, text)?;
    if let Err(err) = std::fs::rename(&tmp, path) {
        let _ = std::fs::remove_file(&tmp);
        return Err(err.into());
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn parse(text: &str) -> Settings {
        match serde_json::from_str(text).unwrap() {
            Value::Object(map) => Settings::from_map(&map),
            _ => panic!("not an object"),
        }
    }

    #[test]
    fn models_can_be_named_in_short() {
        for name in ["sonnet", "Sonnet 5.6", "claude-sonnet-5-6", " SONNET "] {
            assert_eq!(model_id(name), "claude-sonnet-5-6");
        }
        assert_eq!(model_id("claude-something-new"), "claude-something-new");
        assert_eq!(model_label("claude-opus-5-6"), "Opus 5.6");
        assert_eq!(model_label("custom"), "custom");
    }

    #[test]
    fn bad_values_fall_back_one_by_one() {
        let s = parse(
            r#"{"model": 5, "confirm_risky": "no", "pointer_speed": 99, "hotkey": "", "effort": "turbo"}"#,
        );
        let d = Settings::default();
        assert_eq!(s.model, d.model);
        assert!(s.confirm_risky, "a non-boolean must not switch confirmation off");
        assert_eq!(s.pointer_speed, 4.0);
        assert_eq!(s.hotkey, d.hotkey);
        assert_eq!(s.effort, d.effort);
    }

    #[test]
    fn missing_or_broken_file_gives_defaults() {
        assert_eq!(Settings::load_from(Path::new("does/not/exist.json")), Settings::default());
    }

    #[test]
    fn saving_keeps_unknown_keys_of_the_python_version() {
        let dir = std::env::temp_dir().join(format!("claudedive-cfg-{}", std::process::id()));
        let path = dir.join("settings.json");
        write_atomic(&path, r#"{"whisper_model": "small.en", "model": "claude-sonnet-5-5"}"#).unwrap();
        let mut s = Settings::load_from(&path);
        assert_eq!(s.model, "claude-sonnet-5-5");
        s.always_listen = false;
        s.save_to(&path).unwrap();
        let text = std::fs::read_to_string(&path).unwrap();
        assert!(text.contains("small.en"));
        assert!(!Settings::load_from(&path).always_listen);
        std::fs::remove_dir_all(dir).unwrap();
    }
}
