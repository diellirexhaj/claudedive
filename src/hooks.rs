//! Notices when the user touches the mouse or keyboard, and the double Esc.
//!
//! Nothing is recorded: the hook keeps the time of the last input and whether
//! the last key was Esc. Input that ClaudeDive sends carries a tag and is ignored.

use crate::win::input::TAG;
use std::sync::OnceLock;
use std::sync::atomic::{AtomicBool, AtomicI32, AtomicU64, Ordering::Relaxed};
use windows::Win32::Foundation::{LPARAM, LRESULT, WPARAM};
use windows::Win32::System::LibraryLoader::GetModuleHandleW;
use windows::Win32::System::SystemInformation::GetTickCount64;
use windows::Win32::UI::Input::KeyboardAndMouse::VK_ESCAPE;
use windows::Win32::UI::WindowsAndMessaging::*;

/// The user counts as active this long after the last input.
const ACTIVE_MS: u64 = 500;
const DOUBLE_ESC_MS: u64 = 1000;
/// A table that shakes moves an optical mouse by a pixel or two.
const JITTER: i32 = 6;

static RUNNING: AtomicBool = AtomicBool::new(false);
static LAST_INPUT: AtomicU64 = AtomicU64::new(0);
static LAST_CLICK: AtomicU64 = AtomicU64::new(0);
static LAST_ESC: AtomicU64 = AtomicU64::new(0);
static ESC_DOWN: AtomicBool = AtomicBool::new(false);
static REST_TIME: AtomicU64 = AtomicU64::new(0);
static REST_X: AtomicI32 = AtomicI32::new(0);
static REST_Y: AtomicI32 = AtomicI32::new(0);
static ON_DOUBLE_ESC: OnceLock<Box<dyn Fn() + Send + Sync>> = OnceLock::new();

fn now() -> u64 {
    unsafe { GetTickCount64() }
}

pub fn user_is_active() -> bool {
    now().saturating_sub(LAST_INPUT.load(Relaxed)) < ACTIVE_MS
}

/// True when the user, not a program using our tag, clicked just now. Without
/// the hook this cannot be known, and the caller has to rely on the event itself.
pub fn user_clicked_just_now() -> bool {
    !RUNNING.load(Relaxed) || now().saturating_sub(LAST_CLICK.load(Relaxed)) < 1500
}

/// Starts watching on a thread of its own, so that a busy window never delays
/// the user's input.
pub fn start(on_double_esc: impl Fn() + Send + Sync + 'static) {
    if ON_DOUBLE_ESC.set(Box::new(on_double_esc)).is_err() {
        return;
    }
    std::thread::spawn(|| unsafe {
        let module = GetModuleHandleW(None).ok().map(Into::into);
        let mouse = SetWindowsHookExW(WH_MOUSE_LL, Some(on_mouse), module, 0);
        let keys = SetWindowsHookExW(WH_KEYBOARD_LL, Some(on_key), module, 0);
        RUNNING.store(mouse.is_ok() && keys.is_ok(), Relaxed);
        let mut message = MSG::default();
        while GetMessageW(&mut message, None, 0, 0).as_bool() {}
        RUNNING.store(false, Relaxed);
    });
}

unsafe extern "system" fn on_mouse(code: i32, wparam: WPARAM, lparam: LPARAM) -> LRESULT {
    if code == HC_ACTION as i32 {
        let event = unsafe { &*(lparam.0 as *const MSLLHOOKSTRUCT) };
        if event.dwExtraInfo != TAG {
            let time = now();
            if wparam.0 as u32 == WM_MOUSEMOVE {
                if time.saturating_sub(REST_TIME.swap(time, Relaxed)) > ACTIVE_MS {
                    REST_X.store(event.pt.x, Relaxed);
                    REST_Y.store(event.pt.y, Relaxed);
                }
                let far =
                    (event.pt.x - REST_X.load(Relaxed)).abs().max((event.pt.y - REST_Y.load(Relaxed)).abs());
                if far > JITTER {
                    LAST_INPUT.store(time, Relaxed);
                }
            } else {
                LAST_INPUT.store(time, Relaxed);
                if matches!(wparam.0 as u32, WM_LBUTTONDOWN | WM_LBUTTONUP) {
                    LAST_CLICK.store(time, Relaxed);
                }
            }
        }
    }
    unsafe { CallNextHookEx(None, code, wparam, lparam) }
}

unsafe extern "system" fn on_key(code: i32, wparam: WPARAM, lparam: LPARAM) -> LRESULT {
    if code == HC_ACTION as i32 {
        let event = unsafe { &*(lparam.0 as *const KBDLLHOOKSTRUCT) };
        if event.dwExtraInfo != TAG {
            let time = now();
            LAST_INPUT.store(time, Relaxed);
            let down = matches!(wparam.0 as u32, WM_KEYDOWN | WM_SYSKEYDOWN);
            if event.vkCode == u32::from(VK_ESCAPE.0) {
                // Holding the key repeats "down" and must not count as two presses.
                if down && !ESC_DOWN.swap(true, Relaxed) {
                    if time.saturating_sub(LAST_ESC.swap(time, Relaxed)) < DOUBLE_ESC_MS {
                        LAST_ESC.store(0, Relaxed);
                        if let Some(callback) = ON_DOUBLE_ESC.get() {
                            callback();
                        }
                    }
                } else if !down {
                    ESC_DOWN.store(false, Relaxed);
                }
            } else if down {
                LAST_ESC.store(0, Relaxed);
            }
        }
    }
    unsafe { CallNextHookEx(None, code, wparam, lparam) }
}
