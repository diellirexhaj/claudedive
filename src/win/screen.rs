//! Screenshots. They stay in memory and are never written to disk.
//!
//! ClaudeDive's own windows are excluded from capture by Windows itself
//! (`WDA_EXCLUDEFROMCAPTURE`), so the model never sees them.

use anyhow::{Context as _, Result, bail};
use windows::Win32::Foundation::{LPARAM, RECT};
use windows::Win32::Graphics::Gdi::*;
use windows::core::BOOL;

const JPEG_QUALITY: u8 = 65;

#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct Rect {
    pub left: i32,
    pub top: i32,
    pub width: i32,
    pub height: i32,
}

impl Rect {
    pub fn from_win(r: RECT) -> Self {
        Rect { left: r.left, top: r.top, width: r.right - r.left, height: r.bottom - r.top }
    }

    pub fn contains(&self, x: i32, y: i32) -> bool {
        x >= self.left && y >= self.top && x < self.left + self.width && y < self.top + self.height
    }

    pub fn center(&self) -> (i32, i32) {
        (self.left + self.width / 2, self.top + self.height / 2)
    }
}

/// How the pixels of a screenshot map to the real screen.
#[derive(Clone, Copy, Debug)]
pub struct Frame {
    pub area: Rect,
    pub width: u32,
    pub height: u32,
}

impl Frame {
    /// Screenshot pixel to the real pixel in the middle of it.
    pub fn to_real(self, x: f64, y: f64) -> Option<(i32, i32)> {
        let (w, h) = (f64::from(self.width), f64::from(self.height));
        if !(0.0..=w).contains(&x) || !(0.0..=h).contains(&y) {
            return None;
        }
        let map = |v: f64, shown: f64, real: i32| {
            (((v.min(shown - 1.0) + 0.5) * f64::from(real) / shown) as i32).clamp(0, real - 1)
        };
        Some((self.area.left + map(x, w, self.area.width), self.area.top + map(y, h, self.area.height)))
    }
}

pub struct Shot {
    pub jpeg: Vec<u8>,
    pub frame: Frame,
}

/// All displays, the primary one first.
pub fn displays() -> Vec<Rect> {
    unsafe extern "system" fn each(monitor: HMONITOR, _: HDC, _: *mut RECT, data: LPARAM) -> BOOL {
        let list = unsafe { &mut *(data.0 as *mut Vec<(bool, Rect)>) };
        let mut info = MONITORINFO { cbSize: size_of::<MONITORINFO>() as u32, ..Default::default() };
        if unsafe { GetMonitorInfoW(monitor, &mut info) }.as_bool() {
            // MONITORINFOF_PRIMARY is bit 0.
            list.push((info.dwFlags & 1 != 0, Rect::from_win(info.rcMonitor)));
        }
        true.into()
    }
    let mut list: Vec<(bool, Rect)> = Vec::new();
    let _ = unsafe { EnumDisplayMonitors(None, None, Some(each), LPARAM(&raw mut list as isize)) };
    list.sort_by_key(|(primary, r)| (!primary, r.left, r.top));
    list.into_iter().map(|(_, r)| r).collect()
}

/// Copies an area of the screen as rows of BGRX pixels.
fn grab(area: Rect) -> Result<Vec<u8>> {
    if area.width <= 0 || area.height <= 0 {
        bail!("nothing to capture");
    }
    unsafe {
        let screen = GetDC(None);
        if screen.is_invalid() {
            bail!("the screen is not available (is the PC locked?)");
        }
        let memory = CreateCompatibleDC(Some(screen));
        let bitmap = CreateCompatibleBitmap(screen, area.width, area.height);
        let previous = SelectObject(memory, bitmap.into());
        let copied = BitBlt(
            memory,
            0,
            0,
            area.width,
            area.height,
            Some(screen),
            area.left,
            area.top,
            SRCCOPY | CAPTUREBLT,
        );
        SelectObject(memory, previous);
        let mut info = BITMAPINFO::default();
        info.bmiHeader.biSize = size_of::<BITMAPINFOHEADER>() as u32;
        info.bmiHeader.biWidth = area.width;
        info.bmiHeader.biHeight = -area.height; // top-down rows
        info.bmiHeader.biPlanes = 1;
        info.bmiHeader.biBitCount = 32;
        let mut pixels = vec![0u8; area.width as usize * area.height as usize * 4];
        let rows = GetDIBits(
            memory,
            bitmap,
            0,
            area.height as u32,
            Some(pixels.as_mut_ptr().cast()),
            &mut info,
            DIB_RGB_COLORS,
        );
        let _ = DeleteObject(bitmap.into());
        let _ = DeleteDC(memory);
        ReleaseDC(None, screen);
        copied.context("the screen could not be captured (is the PC locked?)")?;
        if rows == 0 {
            bail!("the screen could not be read");
        }
        Ok(pixels)
    }
}

fn shrink(pixels: &[u8], from: (u32, u32), to: (u32, u32), smooth: bool) -> Result<Vec<u8>> {
    use fast_image_resize::images::{Image, ImageRef};
    use fast_image_resize::{FilterType, PixelType, ResizeAlg, ResizeOptions, Resizer};
    let source = ImageRef::new(from.0, from.1, pixels, PixelType::U8x4)?;
    let mut target = Image::new(to.0, to.1, PixelType::U8x4);
    let filter = if smooth { FilterType::Lanczos3 } else { FilterType::Box };
    let options = ResizeOptions::new().resize_alg(ResizeAlg::Convolution(filter)).use_alpha(false);
    Resizer::new().resize(&source, &mut target, &options)?;
    Ok(target.into_vec())
}

pub fn capture(area: Rect, max_width: u32) -> Result<Shot> {
    let mut pixels = grab(area)?;
    let (real_w, real_h) = (area.width as u32, area.height as u32);
    let (mut width, mut height) = (real_w, real_h);
    if real_w > max_width {
        width = max_width;
        height = ((u64::from(real_h) * u64::from(max_width) / u64::from(real_w)) as u32).max(1);
        pixels = shrink(&pixels, (real_w, real_h), (width, height), true)?;
    }
    let mut jpeg = Vec::new();
    jpeg_encoder::Encoder::new(&mut jpeg, JPEG_QUALITY).encode(
        &pixels,
        u16::try_from(width)?,
        u16::try_from(height)?,
        jpeg_encoder::ColorType::Bgra,
    )?;
    Ok(Shot { jpeg, frame: Frame { area, width, height } })
}

/// A tiny copy used to notice when the screen stops changing.
pub fn thumbnail(area: Rect) -> Result<Vec<u8>> {
    let pixels = grab(area)?;
    let small = shrink(&pixels, (area.width as u32, area.height as u32), (160, 90), false)?;
    // Coarse steps, so a blinking text cursor does not count as a change.
    Ok(small.as_chunks::<4>().0.iter().map(|p| p[1] >> 3).collect())
}

pub fn same(a: &[u8], b: &[u8]) -> bool {
    a.len() == b.len() && a.iter().zip(b).filter(|(x, y)| x != y).count() <= a.len() / 1000
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn coordinates_round_trip_on_a_second_display() {
        let frame = Frame {
            area: Rect { left: -2560, top: 200, width: 2560, height: 1440 },
            width: 1280,
            height: 720,
        };
        assert_eq!(frame.to_real(0.0, 0.0), Some((-2559, 201)));
        let (x, y) = frame.to_real(1280.0, 720.0).unwrap();
        assert!(frame.area.contains(x, y), "the far edge stays inside the display");
        assert_eq!(frame.to_real(1281.0, 0.0), None);
        assert_eq!(frame.to_real(f64::NAN, 0.0), None);
        for (x, y) in [(10.0, 10.0), (640.0, 360.0), (1279.0, 719.0)] {
            let (rx, ry) = frame.to_real(x, y).unwrap();
            // The real display has twice as many pixels in each direction.
            assert_eq!(((rx + 2560) / 2, (ry - 200) / 2), (x as i32, y as i32));
        }
    }

    #[test]
    fn small_changes_are_ignored() {
        let a = vec![5u8; 14400];
        let mut b = a.clone();
        b[..10].fill(9);
        assert!(same(&a, &b));
        b[..200].fill(9);
        assert!(!same(&a, &b));
    }
}
