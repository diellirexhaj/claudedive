//! Mouse and keyboard through `SendInput`, in real screen pixels.
//!
//! Every event carries [`TAG`], so the input watcher can tell the agent's
//! input from the user's. The user's pointer goes back where it was.

use anyhow::{Result, bail};
use std::thread::sleep;
use std::time::Duration;
use windows::Win32::Foundation::POINT;
use windows::Win32::UI::Input::KeyboardAndMouse::*;
use windows::Win32::UI::WindowsAndMessaging::{
    GetCursorPos, GetSystemMetrics, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN, SM_XVIRTUALSCREEN,
    SM_YVIRTUALSCREEN,
};

/// "CLDV", in `dwExtraInfo` of every injected event.
pub const TAG: usize = 0x434C_4456;
const STEP: Duration = Duration::from_millis(25);
const WHEEL: i32 = 120;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Button {
    Left,
    Right,
    Middle,
}

fn send(events: &[INPUT]) -> Result<()> {
    let sent = unsafe { SendInput(events, size_of::<INPUT>() as i32) };
    if sent as usize != events.len() {
        bail!("Windows blocked the input. The window may be running as administrator");
    }
    Ok(())
}

fn mouse(flags: MOUSE_EVENT_FLAGS, dx: i32, dy: i32, data: i32) -> INPUT {
    INPUT {
        r#type: INPUT_MOUSE,
        Anonymous: INPUT_0 {
            mi: MOUSEINPUT { dx, dy, mouseData: data as u32, dwFlags: flags, time: 0, dwExtraInfo: TAG },
        },
    }
}

fn move_to(x: i32, y: i32) -> INPUT {
    let (left, top, w, h) = unsafe {
        (
            GetSystemMetrics(SM_XVIRTUALSCREEN),
            GetSystemMetrics(SM_YVIRTUALSCREEN),
            GetSystemMetrics(SM_CXVIRTUALSCREEN).max(2),
            GetSystemMetrics(SM_CYVIRTUALSCREEN).max(2),
        )
    };
    let (nx, ny) = (absolute(x, left, w), absolute(y, top, h));
    mouse(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, nx, ny, 0)
}

/// Pixel to the 0..=65535 range of `SendInput`. Windows maps back by
/// truncation, so aim at the middle of the pixel.
fn absolute(value: i32, origin: i32, size: i32) -> i32 {
    let offset = i64::from(value - origin).clamp(0, i64::from(size - 1));
    ((offset * 65536 + 32768) / i64::from(size)).min(65535) as i32
}

fn key(vk: u16, up: bool) -> INPUT {
    let extended = matches!(vk, 0x21..=0x28 | 0x2C..=0x2E | 0x5B | 0x5D | 0xAD..=0xB3);
    let mut flags = KEYBD_EVENT_FLAGS(0);
    if up {
        flags |= KEYEVENTF_KEYUP;
    }
    if extended {
        flags |= KEYEVENTF_EXTENDEDKEY;
    }
    let scan = unsafe { MapVirtualKeyW(u32::from(vk), MAPVK_VK_TO_VSC) } as u16;
    keyboard(VIRTUAL_KEY(vk), scan, flags)
}

fn keyboard(vk: VIRTUAL_KEY, scan: u16, flags: KEYBD_EVENT_FLAGS) -> INPUT {
    INPUT {
        r#type: INPUT_KEYBOARD,
        Anonymous: INPUT_0 {
            ki: KEYBDINPUT { wVk: vk, wScan: scan, dwFlags: flags, time: 0, dwExtraInfo: TAG },
        },
    }
}

fn cursor() -> (i32, i32) {
    let mut p = POINT::default();
    let _ = unsafe { GetCursorPos(&mut p) };
    (p.x, p.y)
}

/// Runs `action` with the pointer at a place, then puts the pointer back.
fn at(x: i32, y: i32, action: impl FnOnce() -> Result<()>) -> Result<()> {
    let home = cursor();
    send(&[move_to(x, y)])?;
    sleep(STEP);
    let result = action();
    sleep(STEP);
    send(&[move_to(home.0, home.1)])?;
    result
}

pub fn click(x: i32, y: i32, button: Button, count: usize) -> Result<()> {
    let (down, up) = match button {
        Button::Left => (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
        Button::Right => (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
        Button::Middle => (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
    };
    at(x, y, || send(&[mouse(down, 0, 0, 0), mouse(up, 0, 0, 0)].repeat(count.clamp(1, 3))))
}

pub fn drag(from: (i32, i32), to: (i32, i32)) -> Result<()> {
    const STEPS: i32 = 12;
    at(from.0, from.1, || {
        send(&[mouse(MOUSEEVENTF_LEFTDOWN, 0, 0, 0)])?;
        sleep(Duration::from_millis(80));
        let path = (1..=STEPS).try_for_each(|i| {
            let along = |a: i32, b: i32| a + (b - a) * i / STEPS;
            send(&[move_to(along(from.0, to.0), along(from.1, to.1))])?;
            sleep(Duration::from_millis(15));
            Ok(())
        });
        sleep(Duration::from_millis(80));
        // Always let go of the button, also when a step failed.
        send(&[mouse(MOUSEEVENTF_LEFTUP, 0, 0, 0)])?;
        path
    })
}

/// Positive `down` scrolls down, positive `right` scrolls right, in notches.
pub fn scroll(x: i32, y: i32, down: i32, right: i32) -> Result<()> {
    at(x, y, || {
        for _ in 0..down.abs() {
            send(&[mouse(MOUSEEVENTF_WHEEL, 0, 0, -WHEEL * down.signum())])?;
            sleep(Duration::from_millis(15));
        }
        for _ in 0..right.abs() {
            send(&[mouse(MOUSEEVENTF_HWHEEL, 0, 0, WHEEL * right.signum())])?;
            sleep(Duration::from_millis(15));
        }
        Ok(())
    })
}

/// Types any Unicode text, a few characters at a time. `keep_going` is asked
/// between groups, so a stop takes effect in the middle of a long text.
/// Returns false when it was stopped.
pub fn type_text(text: &str, mut keep_going: impl FnMut() -> bool) -> Result<bool> {
    let text = text.replace("\r\n", "\n").replace('\r', "\n");
    let chars: Vec<char> = text.chars().collect();
    for group in chars.chunks(8) {
        if !keep_going() {
            return Ok(false);
        }
        let mut events = Vec::with_capacity(group.len() * 4);
        for c in group {
            match c {
                '\n' => events.extend([key(0x0D, false), key(0x0D, true)]),
                '\t' => events.extend([key(0x09, false), key(0x09, true)]),
                c => {
                    for unit in c.encode_utf16(&mut [0; 2]) {
                        events.push(keyboard(VIRTUAL_KEY(0), *unit, KEYEVENTF_UNICODE));
                        events.push(keyboard(VIRTUAL_KEY(0), *unit, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP));
                    }
                }
            }
        }
        send(&events)?;
        sleep(Duration::from_millis(12));
    }
    Ok(true)
}

/// Presses a normalised chord such as `ctrl+shift+s`.
pub fn press(chord: &str) -> Result<()> {
    let codes = crate::keys::codes(chord);
    if codes.is_empty() {
        bail!("No keys given");
    }
    let down: Vec<INPUT> = codes.iter().map(|c| key(*c, false)).collect();
    let up: Vec<INPUT> = codes.iter().rev().map(|c| key(*c, true)).collect();
    let pressed = send(&down);
    sleep(Duration::from_millis(15));
    // Never leave a modifier held down.
    send(&up)?;
    pressed
}

#[cfg(test)]
mod tests {
    use super::absolute;

    /// How Windows turns the normalised value back into a pixel.
    fn back(n: i32, origin: i32, size: i32) -> i32 {
        origin + ((i64::from(n) * i64::from(size)) / 65536) as i32
    }

    #[test]
    fn every_pixel_survives_the_round_trip() {
        for (origin, size) in [(0, 1920), (-2560, 4480), (0, 1080), (-300, 7680)] {
            for x in origin..origin + size {
                assert_eq!(back(absolute(x, origin, size), origin, size), x);
            }
        }
    }

    #[test]
    fn places_outside_the_desktop_are_clamped() {
        assert_eq!(back(absolute(-50, 0, 1920), 0, 1920), 0);
        assert_eq!(back(absolute(9999, 0, 1920), 0, 1920), 1919);
    }
}
