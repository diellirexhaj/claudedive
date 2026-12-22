//! Everything that talks to Windows.

pub mod input;
pub mod process;
pub mod screen;
pub mod shell;
pub mod uia;
pub mod window;

use windows::core::PCWSTR;

/// A zero-terminated UTF-16 string that lives as long as the call needs it.
pub struct Wide(Vec<u16>);

impl Wide {
    pub fn new(text: &str) -> Self {
        // An inner NUL would silently cut the text short for Windows.
        Wide(text.encode_utf16().filter(|c| *c != 0).chain([0]).collect())
    }

    pub fn ptr(&self) -> PCWSTR {
        PCWSTR(self.0.as_ptr())
    }
}

pub fn from_wide(buffer: &[u16]) -> String {
    let end = buffer.iter().position(|c| *c == 0).unwrap_or(buffer.len());
    String::from_utf16_lossy(&buffer[..end])
}

/// Makes coordinates mean real pixels on every display. Call before any window exists.
pub fn enable_dpi_awareness() {
    use windows::Win32::UI::HiDpi::{
        DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2, SetProcessDpiAwarenessContext,
    };
    // Fails only when it was already set, for example by a manifest.
    let _ = unsafe { SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2) };
}
