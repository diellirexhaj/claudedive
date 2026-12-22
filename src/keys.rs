//! Key names: `"Ctrl + Shift + Esc"` to `ctrl+shift+escape` to virtual keys.

pub const MODIFIERS: [&str; 4] = ["ctrl", "alt", "shift", "win"];
const MAX_CHORDS: usize = 20;

fn canonical(name: &str) -> &str {
    match name {
        "control" | "ctl" => "ctrl",
        "windows" | "super" | "meta" | "cmd" | "command" | "lwin" | "rwin" => "win",
        "option" => "alt",
        "esc" => "escape",
        "return" => "enter",
        "del" => "delete",
        "ins" => "insert",
        "pgup" | "page_up" => "pageup",
        "pgdn" | "page_down" => "pagedown",
        "arrowleft" => "left",
        "arrowright" => "right",
        "arrowup" => "up",
        "arrowdown" => "down",
        "bksp" | "back" => "backspace",
        "spacebar" => "space",
        "prtsc" => "printscreen",
        "context" | "menu" => "apps",
        "+" => "plus",
        "-" => "minus",
        "," => "comma",
        "." => "period",
        other => other,
    }
}

pub fn virtual_key(name: &str) -> Option<u16> {
    let code = match name {
        "backspace" => 0x08,
        "tab" => 0x09,
        "enter" => 0x0D,
        "shift" => 0x10,
        "ctrl" => 0x11,
        "alt" => 0x12,
        "pause" => 0x13,
        "capslock" => 0x14,
        "escape" => 0x1B,
        "space" => 0x20,
        "pageup" => 0x21,
        "pagedown" => 0x22,
        "end" => 0x23,
        "home" => 0x24,
        "left" => 0x25,
        "up" => 0x26,
        "right" => 0x27,
        "down" => 0x28,
        "printscreen" => 0x2C,
        "insert" => 0x2D,
        "delete" => 0x2E,
        "win" => 0x5B,
        "apps" => 0x5D,
        "volumemute" => 0xAD,
        "volumedown" => 0xAE,
        "volumeup" => 0xAF,
        "medianext" => 0xB0,
        "mediaprev" => 0xB1,
        "mediastop" => 0xB2,
        "playpause" => 0xB3,
        ";" => 0xBA,
        "=" | "plus" => 0xBB,
        "comma" => 0xBC,
        "minus" => 0xBD,
        "period" => 0xBE,
        "/" => 0xBF,
        "`" => 0xC0,
        "[" => 0xDB,
        "\\" => 0xDC,
        "]" => 0xDD,
        "'" => 0xDE,
        _ => {
            if let Some(n) = name.strip_prefix('f').and_then(|n| n.parse::<u16>().ok()) {
                return (1..=24).contains(&n).then_some(0x6F + n);
            }
            let mut chars = name.chars();
            return match (chars.next(), chars.next()) {
                (Some(c), None) if c.is_ascii_alphanumeric() => Some(c.to_ascii_uppercase() as u16),
                _ => None,
            };
        }
    };
    Some(code)
}

/// One chord with modifiers first in a fixed order, or an error naming the bad key.
pub fn normalize(chord: &str) -> Result<String, String> {
    let raw = chord.trim().to_lowercase().replace(' ', "");
    let mut parts: Vec<&str> = if raw == "+" {
        vec!["+"]
    } else if let Some(head) = raw.strip_suffix("++") {
        head.split('+').chain(["+"]).collect()
    } else {
        raw.split('+').collect()
    };
    parts.retain(|p| !p.is_empty());
    let mut mods = [false; 4];
    let mut keys = Vec::new();
    for part in parts {
        let name = canonical(part);
        if let Some(i) = MODIFIERS.iter().position(|m| *m == name) {
            mods[i] = true;
        } else if virtual_key(name).is_some() {
            keys.push(name);
        } else {
            return Err(format!("Unknown key \"{part}\" in \"{}\"", chord.trim()));
        }
    }
    let out: Vec<&str> =
        MODIFIERS.iter().zip(mods).filter_map(|(m, on)| on.then_some(*m)).chain(keys).collect();
    if out.is_empty() { Err("No keys given".into()) } else { Ok(out.join("+")) }
}

/// Splits `"ctrl + a, delete"` into normalised chords.
pub fn split(keys: &str) -> Result<Vec<String>, String> {
    let mut compact = String::new();
    let mut chars = keys.trim().chars().peekable();
    while let Some(c) = chars.next() {
        if c.is_whitespace() {
            let after_plus = compact.ends_with('+');
            while chars.peek().is_some_and(|c| c.is_whitespace()) {
                chars.next();
            }
            if after_plus || chars.peek() == Some(&'+') {
                continue;
            }
            compact.push(' ');
        } else {
            compact.push(c);
        }
    }
    let chords =
        compact.split([' ', ',']).filter(|c| !c.is_empty()).map(normalize).collect::<Result<Vec<_>, _>>()?;
    match chords.len() {
        0 => Err("No keys given".into()),
        n if n > MAX_CHORDS => Err(format!("At most {MAX_CHORDS} key chords per step")),
        _ => Ok(chords),
    }
}

/// Virtual keys of a normalised chord, modifiers first.
pub fn codes(chord: &str) -> Vec<u16> {
    chord.split('+').filter_map(virtual_key).collect()
}

/// `(modifiers, key)` for a global hotkey; it needs exactly one main key.
pub fn hotkey(text: &str) -> Result<(Vec<&'static str>, u16), String> {
    let chord = normalize(text)?;
    let mut mods = Vec::new();
    let mut key = None;
    for part in chord.split('+') {
        if let Some(m) = MODIFIERS.iter().find(|m| **m == part) {
            mods.push(*m);
        } else if key.replace(virtual_key(part).unwrap_or(0)).is_some() {
            return Err(format!("The hotkey \"{text}\" has more than one main key"));
        }
    }
    match key {
        Some(key) => Ok((mods, key)),
        None => Err(format!("The hotkey \"{text}\" needs a main key")),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn chords_are_normalised() {
        assert_eq!(normalize("Control + Shift + Esc").unwrap(), "ctrl+shift+escape");
        assert_eq!(normalize("shift+ctrl+s").unwrap(), "ctrl+shift+s");
        assert_eq!(normalize("ctrl++").unwrap(), "ctrl+plus");
        assert_eq!(normalize("+").unwrap(), "plus");
        assert!(normalize("ctrl+banana").unwrap_err().contains("banana"));
        assert!(normalize("  ").is_err());
    }

    #[test]
    fn sequences_are_split() {
        assert_eq!(split("ctrl + a, delete").unwrap(), ["ctrl+a", "delete"]);
        assert_eq!(split("ctrl+a delete enter").unwrap(), ["ctrl+a", "delete", "enter"]);
        assert!(split(&"a ".repeat(21)).is_err());
        assert!(split("").is_err());
    }

    #[test]
    fn virtual_keys() {
        assert_eq!(codes("ctrl+shift+s"), [0x11, 0x10, 0x53]);
        assert_eq!(virtual_key("f1"), Some(0x70));
        assert_eq!(virtual_key("f24"), Some(0x87));
        assert_eq!(virtual_key("f25"), None);
        assert_eq!(virtual_key("é"), None);
    }

    #[test]
    fn hotkeys_need_one_main_key() {
        assert_eq!(hotkey("ctrl+shift+space").unwrap(), (vec!["ctrl", "shift"], 0x20));
        assert!(hotkey("ctrl+shift").is_err());
        assert!(hotkey("a+b").is_err());
    }
}
