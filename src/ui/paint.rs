//! Drawing: shapes with tiny-skia, text with GDI.
//!
//! GDI picks a font for every script by itself, so names of windows and files
//! in any language stay readable and no font has to be shipped.

use crate::win::Wide;
use tiny_skia::{
    FillRule, LineCap, LineJoin, Paint, Path, PathBuilder, Pixmap, PremultipliedColorU8, Stroke, Transform,
};
use windows::Win32::Foundation::{COLORREF, RECT};
use windows::Win32::Graphics::Gdi::*;

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Color(pub u8, pub u8, pub u8, pub u8);

pub const SURFACE: Color = Color(0x18, 0x19, 0x1B, 255);
pub const RAISED: Color = Color(0x2A, 0x2C, 0x30, 255);
pub const LINE: Color = Color(0x3A, 0x3C, 0x41, 255);
pub const TEXT: Color = Color(0xF3, 0xF3, 0xF1, 255);
pub const MUTED: Color = Color(0xA9, 0xAB, 0xB0, 255);
pub const ACCENT: Color = Color(0xFF, 0x6B, 0x3D, 255);
pub const ON_ACCENT: Color = Color(0x1C, 0x0D, 0x06, 255);
pub const WHITE: Color = Color(255, 255, 255, 255);
pub const SHADE: Color = Color(0, 0, 0, 110);

impl Color {
    pub fn colorref(self) -> COLORREF {
        COLORREF(u32::from(self.0) | u32::from(self.1) << 8 | u32::from(self.2) << 16)
    }
}

#[derive(Clone, Copy, Debug)]
pub struct Font {
    /// Height in pixels.
    pub size: f32,
    pub bold: bool,
    pub mono: bool,
}

/// A laid-out piece of text: how much of each pixel it covers.
pub struct Block {
    pub width: i32,
    pub height: i32,
    /// The text did not fit and was cut.
    pub cut: bool,
    coverage: Vec<u8>,
}

/// Characters that hide or reorder text could make a command on the Allow card
/// look harmless, so they are made visible.
pub fn plain(text: &str) -> String {
    text.chars()
        .map(|c| match c {
            '\t' => ' ',
            '\n' => '\n',
            '\u{200B}'..='\u{200F}' | '\u{202A}'..='\u{202E}' | '\u{2060}'..='\u{2069}' | '\u{FEFF}' => {
                '\u{FFFD}'
            }
            c if c.is_control() => '\u{FFFD}',
            c => c,
        })
        .collect()
}

pub fn font_handle(font: Font) -> HFONT {
    let name = Wide::new(if font.mono { "Consolas" } else { "Segoe UI" });
    unsafe {
        CreateFontW(
            -(font.size.round() as i32),
            0,
            0,
            0,
            if font.bold { FW_SEMIBOLD.0 as i32 } else { FW_NORMAL.0 as i32 },
            0,
            0,
            0,
            DEFAULT_CHARSET,
            OUT_DEFAULT_PRECIS,
            CLIP_DEFAULT_PRECIS,
            // Greyscale, because ClearType colours do not work on see-through windows.
            ANTIALIASED_QUALITY,
            0,
            name.ptr(),
        )
    }
}

/// Lays text out in at most `lines` lines of `width` pixels.
pub fn block(text: &str, font: Font, width: i32, lines: i32) -> Block {
    let empty = Block { width: 0, height: 0, cut: false, coverage: Vec::new() };
    let mut utf16: Vec<u16> = plain(text).encode_utf16().collect();
    if utf16.is_empty() || width <= 0 || lines <= 0 {
        return empty;
    }
    unsafe {
        let dc = CreateCompatibleDC(None);
        let handle = font_handle(font);
        let old_font = SelectObject(dc, handle.into());
        let mut metrics = TEXTMETRICW::default();
        let _ = GetTextMetricsW(dc, &mut metrics);
        let line = (metrics.tmHeight + metrics.tmExternalLeading).max(1);
        let base = DT_NOPREFIX | DT_WORDBREAK | DT_EDITCONTROL;
        let mut area = RECT { left: 0, top: 0, right: width, bottom: 0 };
        DrawTextW(dc, &mut utf16, &mut area, base | DT_CALCRECT);
        let cut = area.bottom > line * lines;
        let (w, h) = (area.right.clamp(1, width), area.bottom.clamp(1, line * lines));

        let mut info = BITMAPINFO::default();
        info.bmiHeader.biSize = size_of::<BITMAPINFOHEADER>() as u32;
        info.bmiHeader.biWidth = w;
        info.bmiHeader.biHeight = -h;
        info.bmiHeader.biPlanes = 1;
        info.bmiHeader.biBitCount = 32;
        let mut bits = std::ptr::null_mut();
        let mut out = empty;
        if let Ok(bitmap) = CreateDIBSection(Some(dc), &info, DIB_RGB_COLORS, &mut bits, None, 0) {
            let old_bitmap = SelectObject(dc, bitmap.into());
            SetBkMode(dc, TRANSPARENT);
            SetTextColor(dc, COLORREF(0x00FF_FFFF));
            let mut area = RECT { left: 0, top: 0, right: w, bottom: h };
            // With an ellipsis flag DrawText may write behind the text, so give it room.
            utf16.extend([0; 4]);
            let end = utf16.len() - 4;
            let flags = if cut { base | DT_END_ELLIPSIS } else { base };
            DrawTextW(dc, &mut utf16[..end], &mut area, flags);
            let _ = GdiFlush();
            let pixels = std::slice::from_raw_parts(bits.cast::<u8>(), (w * h * 4) as usize);
            out = Block {
                width: w,
                height: h,
                cut,
                coverage: pixels.as_chunks::<4>().0.iter().map(|p| p[1]).collect(),
            };
            SelectObject(dc, old_bitmap);
            let _ = DeleteObject(bitmap.into());
        }
        SelectObject(dc, old_font);
        let _ = DeleteObject(handle.into());
        let _ = DeleteDC(dc);
        out
    }
}

pub struct Canvas {
    pub map: Pixmap,
}

fn paint(color: Color) -> Paint<'static> {
    let mut paint = Paint::default();
    paint.set_color_rgba8(color.0, color.1, color.2, color.3);
    paint.anti_alias = true;
    paint
}

fn rounded(x: f32, y: f32, w: f32, h: f32, r: f32) -> Option<Path> {
    let r = r.min(w / 2.0).min(h / 2.0).max(0.0);
    // Distance of the control points that makes a cubic look like a quarter circle.
    let k = r * 0.447_715_24;
    let mut p = PathBuilder::new();
    p.move_to(x + r, y);
    p.line_to(x + w - r, y);
    p.cubic_to(x + w - k, y, x + w, y + k, x + w, y + r);
    p.line_to(x + w, y + h - r);
    p.cubic_to(x + w, y + h - k, x + w - k, y + h, x + w - r, y + h);
    p.line_to(x + r, y + h);
    p.cubic_to(x + k, y + h, x, y + h - k, x, y + h - r);
    p.line_to(x, y + r);
    p.cubic_to(x, y + k, x + k, y, x + r, y);
    p.close();
    p.finish()
}

fn polygon(points: &[(f32, f32)]) -> Option<Path> {
    let mut p = PathBuilder::new();
    for (i, (x, y)) in points.iter().enumerate() {
        if i == 0 { p.move_to(*x, *y) } else { p.line_to(*x, *y) }
    }
    p.close();
    p.finish()
}

impl Canvas {
    pub fn new(width: i32, height: i32) -> Self {
        let side = |v: i32| v.clamp(1, 16384) as u32;
        // The size is valid by construction; 1x1 always works.
        let map = Pixmap::new(side(width), side(height))
            .unwrap_or_else(|| Pixmap::new(1, 1).expect("a 1x1 image can always be made"));
        Canvas { map }
    }

    pub fn width(&self) -> i32 {
        self.map.width() as i32
    }

    pub fn height(&self) -> i32 {
        self.map.height() as i32
    }

    fn fill(&mut self, path: Option<Path>, color: Color) {
        if let Some(path) = path {
            self.map.fill_path(&path, &paint(color), FillRule::Winding, Transform::identity(), None);
        }
    }

    fn stroke(&mut self, path: Option<Path>, width: f32, color: Color) {
        if let Some(path) = path {
            let stroke =
                Stroke { width, line_cap: LineCap::Round, line_join: LineJoin::Round, ..Stroke::default() };
            self.map.stroke_path(&path, &paint(color), &stroke, Transform::identity(), None);
        }
    }

    pub fn clear(&mut self, color: Color) {
        self.map.fill(tiny_skia::Color::from_rgba8(color.0, color.1, color.2, color.3));
    }

    pub fn round_rect(&mut self, (x, y, w, h): (f32, f32, f32, f32), radius: f32, color: Color) {
        self.fill(rounded(x, y, w, h, radius), color);
    }

    pub fn round_outline(
        &mut self,
        (x, y, w, h): (f32, f32, f32, f32),
        radius: f32,
        width: f32,
        color: Color,
    ) {
        self.stroke(rounded(x, y, w, h, radius), width, color);
    }

    pub fn ring(&mut self, (x, y, w, h): (f32, f32, f32, f32), width: f32, color: Color) {
        let path = tiny_skia::Rect::from_xywh(x, y, w, h).and_then(PathBuilder::from_oval);
        self.stroke(path, width, color);
    }

    pub fn disc(&mut self, x: f32, y: f32, radius: f32, color: Color) {
        self.fill(PathBuilder::from_circle(x, y, radius), color);
    }

    pub fn polygon(&mut self, points: &[(f32, f32)], color: Color) {
        self.fill(polygon(points), color);
    }

    pub fn polygon_outline(&mut self, points: &[(f32, f32)], width: f32, color: Color) {
        self.stroke(polygon(points), width, color);
    }

    pub fn line(&mut self, from: (f32, f32), to: (f32, f32), width: f32, color: Color) {
        let mut p = PathBuilder::new();
        p.move_to(from.0, from.1);
        p.line_to(to.0, to.1);
        self.stroke(p.finish(), width, color);
    }

    pub fn text(&mut self, block: &Block, x: i32, y: i32, color: Color) {
        let (w, h) = (self.width(), self.height());
        let pixels = self.map.pixels_mut();
        for row in 0..block.height {
            for col in 0..block.width {
                let (px, py) = (x + col, y + row);
                let cover = u32::from(block.coverage[(row * block.width + col) as usize]);
                if cover == 0 || px < 0 || py < 0 || px >= w || py >= h {
                    continue;
                }
                let alpha = cover * u32::from(color.3) / 255;
                let pixel = &mut pixels[(py * w + px) as usize];
                let mix = |new: u8, old: u8| {
                    ((u32::from(new) * alpha + u32::from(old) * (255 - alpha)) / 255) as u8
                };
                let a = mix(255, pixel.alpha());
                let part = |new: u8, old: u8| mix(new, old).min(a);
                if let Some(mixed) = PremultipliedColorU8::from_rgba(
                    part(color.0, pixel.red()),
                    part(color.1, pixel.green()),
                    part(color.2, pixel.blue()),
                    a,
                ) {
                    *pixel = mixed;
                }
            }
        }
    }

    /// The ClaudeDive sign: a parachute, reduced to a canopy, two lines and a dot.
    pub fn sign(&mut self, x: f32, y: f32, size: f32, color: Color) {
        let s = size / 24.0;
        let at = |px: f32, py: f32| (x + px * s, y + py * s);
        let mut p = PathBuilder::new();
        let (sx, sy) = at(2.0, 11.0);
        p.move_to(sx, sy);
        let curve = |p: &mut PathBuilder, a: (f32, f32), b: (f32, f32), c: (f32, f32)| {
            let (a, b, c) = (at(a.0, a.1), at(b.0, b.1), at(c.0, c.1));
            p.cubic_to(a.0, a.1, b.0, b.1, c.0, c.1);
        };
        curve(&mut p, (2.0, 5.5), (6.5, 2.0), (12.0, 2.0));
        curve(&mut p, (17.5, 2.0), (22.0, 5.5), (22.0, 11.0));
        // The lower edge has two soft scallops.
        curve(&mut p, (19.5, 9.2), (14.5, 9.2), (12.0, 11.0));
        curve(&mut p, (9.5, 9.2), (4.5, 9.2), (2.0, 11.0));
        p.close();
        self.fill(p.finish(), color);
        self.line(at(3.6, 12.2), at(10.4, 18.2), 1.5 * s, color);
        self.line(at(20.4, 12.2), at(13.6, 18.2), 1.5 * s, color);
        self.disc(at(12.0, 20.0).0, at(12.0, 20.0).1, 2.3 * s, color);
    }

    /// Rows of blue, green, red, alpha, as Windows wants them.
    pub fn bgra(&self) -> Vec<u8> {
        let mut out = self.map.data().to_vec();
        for p in out.as_chunks_mut::<4>().0 {
            p.swap(0, 2);
        }
        out
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const FONT: Font = Font { size: 16.0, bold: false, mono: false };

    #[test]
    fn text_wraps_and_reports_when_it_was_cut() {
        let long = "one two three four five six seven eight nine ten";
        let free = block(long, FONT, 120, 20);
        assert!(!free.cut && free.width <= 120 && free.height > 40);
        let short = block(long, FONT, 120, 1);
        assert!(short.cut && short.height < free.height);
        assert!(short.coverage.iter().any(|c| *c > 200), "something was drawn");
    }

    #[test]
    fn a_word_longer_than_the_line_still_fits() {
        assert!(block(&"C:\\very\\long".repeat(20), FONT, 100, 50).width <= 100);
    }

    #[test]
    fn hidden_characters_become_visible() {
        assert_eq!(plain("rm\u{202E}txt.\u{200B}a\tb\u{7}"), "rm\u{FFFD}txt.\u{FFFD}a b\u{FFFD}");
    }

    #[test]
    fn text_on_nothing_keeps_valid_colours() {
        let mut c = Canvas::new(60, 30);
        c.text(&block("Hi", FONT, 60, 1), 0, 0, ACCENT);
        assert!(c.map.pixels().iter().all(|p| p.red() <= p.alpha() && p.green() <= p.alpha()));
        assert!(c.map.pixels().iter().any(|p| p.alpha() > 200));
    }
}
