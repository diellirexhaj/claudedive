//! Open windows, and opening apps, files and web addresses.

use super::screen::Rect;
use super::{Wide, from_wide};
use anyhow::{Result, bail};
use regex::Regex;
use std::path::{Path, PathBuf};
use std::sync::LazyLock;
use std::time::{Duration, Instant};
use windows::Win32::Foundation::{CloseHandle, HWND, LPARAM, RECT};
use windows::Win32::System::Threading::{
    GetCurrentProcessId, OpenProcess, PROCESS_NAME_WIN32, PROCESS_QUERY_LIMITED_INFORMATION,
    QueryFullProcessImageNameW,
};
use windows::Win32::UI::WindowsAndMessaging::*;
use windows::core::{BOOL, PWSTR};

#[derive(Clone, Debug)]
pub struct Window {
    pub handle: isize,
    pub title: String,
    pub exe: String,
    pub minimized: bool,
    pub focused: bool,
    pub area: Rect,
}

impl Window {
    pub fn hwnd(&self) -> HWND {
        HWND(self.handle as *mut _)
    }

    pub fn label(&self) -> String {
        let title = if self.title.is_empty() { "(no title)" } else { &self.title };
        format!("{} [{}]", crate::safety::clip(title, 90), self.exe)
    }

    pub fn matches(&self, query: &str) -> bool {
        rank(query, &self.title, &self.exe).is_some()
    }
}

/// 0 is the best match, `None` is no match.
fn rank(query: &str, title: &str, exe: &str) -> Option<usize> {
    let q = query.trim().to_lowercase();
    if q.is_empty() {
        return None;
    }
    let stem = q.strip_suffix(".exe").unwrap_or(&q);
    let title = title.to_lowercase();
    let exe = exe.to_lowercase();
    let exe = exe.strip_suffix(".exe").unwrap_or(&exe);
    [title == q, exe == stem, title.contains(&q), exe.contains(stem)].iter().position(|hit| *hit)
}

fn title_of(hwnd: HWND) -> String {
    let mut buffer = [0u16; 512];
    let n = unsafe { GetWindowTextW(hwnd, &mut buffer) }.max(0) as usize;
    String::from_utf16_lossy(&buffer[..n]).trim().to_string()
}

fn exe_of(pid: u32) -> String {
    unsafe {
        let Ok(process) = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, pid) else {
            return String::new();
        };
        let mut buffer = [0u16; 1024];
        let mut size = buffer.len() as u32;
        let ok =
            QueryFullProcessImageNameW(process, PROCESS_NAME_WIN32, PWSTR(buffer.as_mut_ptr()), &mut size);
        let _ = CloseHandle(process);
        let path = if ok.is_ok() { from_wide(&buffer) } else { String::new() };
        path.rsplit('\\').next().unwrap_or("").to_string()
    }
}

fn describe(hwnd: HWND, focused: HWND) -> Window {
    let mut pid = 0;
    let mut r = RECT::default();
    unsafe {
        GetWindowThreadProcessId(hwnd, Some(&mut pid));
        let _ = GetWindowRect(hwnd, &mut r);
        Window {
            handle: hwnd.0 as isize,
            title: title_of(hwnd),
            exe: exe_of(pid),
            minimized: IsIconic(hwnd).as_bool(),
            focused: hwnd == focused,
            area: Rect::from_win(r),
        }
    }
}

pub fn focused() -> Option<Window> {
    let hwnd = unsafe { GetForegroundWindow() };
    (!hwnd.is_invalid()).then(|| describe(hwnd, hwnd))
}

/// Visible windows of other programs, front to back.
pub fn list() -> Vec<Window> {
    unsafe extern "system" fn each(hwnd: HWND, data: LPARAM) -> BOOL {
        let list = unsafe { &mut *(data.0 as *mut Vec<HWND>) };
        list.push(hwnd);
        true.into()
    }
    let mut handles: Vec<HWND> = Vec::new();
    let _ = unsafe { EnumWindows(Some(each), LPARAM(&raw mut handles as isize)) };
    let front = unsafe { GetForegroundWindow() };
    let own = unsafe { GetCurrentProcessId() };
    handles
        .into_iter()
        .filter(|hwnd| unsafe {
            let mut pid = 0;
            GetWindowThreadProcessId(*hwnd, Some(&mut pid));
            let style = WINDOW_EX_STYLE(GetWindowLongW(*hwnd, GWL_EXSTYLE) as u32);
            let helper = style.contains(WS_EX_TOOLWINDOW) && !style.contains(WS_EX_APPWINDOW);
            pid != own && IsWindowVisible(*hwnd).as_bool() && !helper && !is_cloaked(*hwnd)
        })
        .map(|hwnd| describe(hwnd, front))
        .filter(|w| {
            let big_enough = w.minimized || (w.area.width >= 40 && w.area.height >= 40);
            !w.title.is_empty() && big_enough && w.title != "Program Manager" && w.exe != "TextInputHost.exe"
        })
        .collect()
}

/// Suspended Store apps and windows on other virtual desktops count as visible
/// but are not on the screen.
fn is_cloaked(hwnd: HWND) -> bool {
    use windows::Win32::Graphics::Dwm::{DWMWA_CLOAKED, DwmGetWindowAttribute};
    let mut cloaked = 0u32;
    let size = size_of::<u32>() as u32;
    unsafe { DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, (&raw mut cloaked).cast(), size) }.is_ok()
        && cloaked != 0
}

/// Menus, drop-down lists and similar that belong to a window but live in a
/// window of their own in front of it.
pub fn popups(of: &Window) -> Vec<HWND> {
    unsafe extern "system" fn each(hwnd: HWND, data: LPARAM) -> BOOL {
        let (stop_at, list) = unsafe { &mut *(data.0 as *mut (HWND, Vec<HWND>)) };
        // Enumeration goes front to back; what is behind the window is not its popup.
        if hwnd == *stop_at {
            return false.into();
        }
        list.push(hwnd);
        true.into()
    }
    let mut found: (HWND, Vec<HWND>) = (of.hwnd(), Vec::new());
    let _ = unsafe { EnumWindows(Some(each), LPARAM(&raw mut found as isize)) };
    let mut owner = 0;
    unsafe { GetWindowThreadProcessId(of.hwnd(), Some(&mut owner)) };
    found
        .1
        .into_iter()
        .filter(|hwnd| unsafe {
            let mut pid = 0;
            GetWindowThreadProcessId(*hwnd, Some(&mut pid));
            let mut r = RECT::default();
            let _ = GetWindowRect(*hwnd, &mut r);
            pid == owner
                && IsWindowVisible(*hwnd).as_bool()
                && !is_cloaked(*hwnd)
                && WINDOW_STYLE(GetWindowLongW(*hwnd, GWL_STYLE) as u32).contains(WS_POPUP)
                && r.right - r.left > 16
                && r.bottom - r.top > 16
        })
        .take(4)
        .collect()
}

pub fn class_name(hwnd: HWND) -> String {
    let mut buffer = [0u16; 256];
    let length = unsafe { GetClassNameW(hwnd, &mut buffer) }.max(0) as usize;
    String::from_utf16_lossy(&buffer[..length])
}

pub fn find(query: &str) -> Option<Window> {
    list()
        .into_iter()
        .filter_map(|w| rank(query, &w.title, &w.exe).map(|r| (r, w)))
        .min_by_key(|(r, _)| *r)
        .map(|(_, w)| w)
}

/// Brings a window to the front and checks that it really got there.
pub fn focus(query: &str) -> Result<Window> {
    let Some(window) = find(query) else {
        bail!("No open window matches \"{query}\"");
    };
    let hwnd = window.hwnd();
    unsafe {
        if window.minimized {
            let _ = ShowWindow(hwnd, SW_RESTORE);
        }
        if !SetForegroundWindow(hwnd).as_bool() {
            // Windows lets a program hand over the focus only right after
            // input; a tap on Alt counts as that.
            let _ = super::input::press("alt");
            let _ = SetForegroundWindow(hwnd);
        }
    }
    let start = Instant::now();
    while start.elapsed() < Duration::from_millis(600) {
        if unsafe { GetForegroundWindow() } == hwnd {
            return Ok(describe(hwnd, hwnd));
        }
        std::thread::sleep(Duration::from_millis(20));
    }
    bail!("Windows did not bring \"{}\" to the front", window.label())
}

static URL: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"(?i)^(https?://|mailto:)").expect("valid"));
static DOMAIN: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"(?i)^([a-z0-9-]+\.)+[a-z]{2,}(:\d+)?(/\S*)?$").expect("valid"));
static SCHEME: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"(?i)^[a-z][a-z0-9+.-]+:").expect("valid"));
/// Links that apps register for normal use. Any other scheme can hand a
/// program arbitrary input, so it is not opened.
const ALLOWED_SCHEMES: [&str; 10] = [
    "ms-settings",
    "spotify",
    "slack",
    "msteams",
    "zoommtg",
    "discord",
    "steam",
    "vscode",
    "ms-photos",
    "ms-clock",
];

fn shell_open(target: &str) -> Result<()> {
    use windows::Win32::UI::Shell::ShellExecuteW;
    let file = Wide::new(target);
    let code =
        unsafe { ShellExecuteW(None, windows::core::w!("open"), file.ptr(), None, None, SW_SHOWNORMAL) };
    // By its contract, values up to 32 are errors.
    if code.0 as isize <= 32 {
        bail!("Windows could not open \"{target}\" (code {})", code.0 as isize);
    }
    Ok(())
}

fn start_menu_shortcut(name: &str) -> Option<PathBuf> {
    fn walk(dir: &Path, depth: usize, out: &mut Vec<PathBuf>) {
        for entry in std::fs::read_dir(dir).into_iter().flatten().flatten() {
            let path = entry.path();
            if path.is_dir() {
                if depth < 5 {
                    walk(&path, depth + 1, out);
                }
            } else if path.extension().is_some_and(|e| e.eq_ignore_ascii_case("lnk")) {
                out.push(path);
            }
        }
    }
    let mut found = Vec::new();
    for var in ["APPDATA", "PROGRAMDATA"] {
        if let Some(base) = std::env::var_os(var) {
            walk(&Path::new(&base).join(r"Microsoft\Windows\Start Menu\Programs"), 0, &mut found);
        }
    }
    let want = name.to_lowercase();
    let score = |path: &PathBuf| {
        let stem = path.file_stem()?.to_string_lossy().to_lowercase();
        if stem.contains("uninstall") {
            return None;
        }
        let rank =
            [stem == want, stem.starts_with(&want), stem.contains(&want)].iter().position(|hit| *hit)?;
        Some((rank, stem.len()))
    };
    found.into_iter().filter_map(|p| score(&p).map(|s| (s, p))).min_by_key(|(s, _)| *s).map(|(_, p)| p)
}

/// Opens a web address, a file or folder, or an app by name.
pub fn open(target: &str) -> Result<String> {
    let t = target.trim().trim_matches('"').trim();
    if t.is_empty() {
        bail!("Nothing to open");
    }
    if URL.is_match(t) {
        shell_open(t)?;
        return Ok(format!("Opened {t}"));
    }
    let path = match t.strip_prefix('~') {
        Some(rest) => crate::config::home_dir().join(rest.trim_start_matches(['\\', '/'])),
        None => PathBuf::from(t),
    };
    if path.is_absolute() {
        if !path.exists() {
            bail!("There is no file or folder at {}", path.display());
        }
        shell_open(&path.to_string_lossy())?;
        return Ok(format!("Opened {}", path.display()));
    }
    if let Some(m) = SCHEME.find(t) {
        let scheme = m.as_str().trim_end_matches(':').to_lowercase();
        if !ALLOWED_SCHEMES.contains(&scheme.as_str()) {
            bail!("Links of the type \"{scheme}:\" are not opened");
        }
        shell_open(t)?;
        return Ok(format!("Opened {t}"));
    }
    if let Some(shortcut) = start_menu_shortcut(t) {
        shell_open(&shortcut.to_string_lossy())?;
        let name = shortcut.file_stem().unwrap_or_default().to_string_lossy().into_owned();
        return Ok(format!("Started {name}"));
    }
    // "notepad.exe" also looks like a domain, so programs go first.
    if shell_open(t).is_ok() {
        return Ok(format!("Started {t}"));
    }
    if DOMAIN.is_match(t) {
        shell_open(&format!("https://{t}"))?;
        return Ok(format!("Opened https://{t}"));
    }
    bail!("Found no app, file or website called \"{t}\"")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn better_matches_rank_first() {
        assert_eq!(rank("chrome", "Inbox - Google Chrome", "chrome.exe"), Some(1));
        assert_eq!(rank("Inbox", "Inbox - Google Chrome", "chrome.exe"), Some(2));
        assert_eq!(rank("notepad.exe", "x", "Notepad.exe"), Some(1));
        assert_eq!(rank("word", "Notes", "winword.exe"), Some(3));
        assert_eq!(rank("", "x", "y"), None);
        assert_eq!(rank("firefox", "x", "y"), None);
    }

    #[test]
    fn unknown_link_types_and_missing_files_are_not_opened() {
        for t in [
            "javascript:alert(1)",
            "ms-msdt:/id",
            "search-ms:query=x",
            "file:///C:/x",
            "C:\\no\\such\\file",
            " ",
        ] {
            assert!(open(t).is_err(), "{t}");
        }
    }

    #[test]
    fn listed_windows_have_a_title() {
        assert!(list().iter().all(|w| !w.title.is_empty()));
    }
}
