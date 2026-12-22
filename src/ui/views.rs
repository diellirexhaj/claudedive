//! What each piece looks like. Pure drawing, no windows, so it can be tested
//! and rendered for the documentation.

use super::paint::*;
use crate::tools::Shape;
use crate::win::screen::Rect;

/// What the bar at the bottom of the screen shows.
#[derive(Clone, Debug, Default, PartialEq)]
pub enum Bar {
    #[default]
    Hidden,
    /// Waiting for typed text.
    Input,
    /// The microphone is open; the text is what was understood so far.
    Listening(String),
    Working(String),
    Done(String),
    Failed(String),
}

pub const BAR_WIDTH: f32 = 560.0;
const PAD: f32 = 16.0;
const SIGN: f32 = 22.0;

fn font(size: f32, scale: f32) -> Font {
    Font { size: size * scale, bold: false, mono: false }
}

pub struct BarView {
    pub canvas: Canvas,
    /// The Stop button, or the model name while typing; in pixels of the canvas.
    pub button: Option<Rect>,
    /// Where the text field goes.
    pub field: Rect,
}

/// `phase` runs from 0 to 1 while something is going on, `level` is the microphone.
pub fn bar(state: &Bar, model: &str, scale: f32, phase: f32, level: f32) -> BarView {
    let px = |v: f32| (v * scale).round() as i32;
    let width = px(BAR_WIDTH);
    let left = px(PAD + SIGN + 14.0);
    let (text, color, button) = match state {
        Bar::Hidden | Bar::Input => ("", TEXT, false),
        Bar::Listening(heard) if heard.is_empty() => ("Listening", MUTED, false),
        Bar::Listening(heard) => (heard.as_str(), TEXT, false),
        Bar::Working(text) => (text.as_str(), TEXT, true),
        Bar::Done(text) | Bar::Failed(text) => (text.as_str(), TEXT, false),
    };
    let button_width = if button { px(74.0) } else { 0 };
    let room = width - left - px(PAD) - if button { button_width + px(12.0) } else { 0 };
    let lines = if matches!(state, Bar::Done(_) | Bar::Failed(_)) { 6 } else { 2 };
    let words = block(text, font(16.0, scale), room, lines);
    let height = px(56.0).max(words.height + px(PAD * 2.0));
    let mut canvas = Canvas::new(width, height);
    canvas.clear(SURFACE);

    let sign_at = (PAD * scale, (height as f32 - SIGN * scale) / 2.0);
    let sign_color = if matches!(state, Bar::Failed(_)) { MUTED } else { ACCENT };
    if matches!(state, Bar::Listening(_)) {
        // Three bars that follow the voice.
        for i in 0..3 {
            let swing = (phase * std::f32::consts::TAU + i as f32 * 1.3).sin() * 0.5 + 0.5;
            let tall = (6.0 + 16.0 * level.clamp(0.0, 1.0) * (0.55 + 0.45 * swing)) * scale;
            let x = sign_at.0 + (2.0 + 7.0 * i as f32) * scale;
            let y = (height as f32 - tall) / 2.0;
            canvas.round_rect((x, y, 4.0 * scale, tall), 2.0 * scale, ACCENT);
        }
    } else {
        canvas.sign(sign_at.0, sign_at.1, SIGN * scale, sign_color);
    }
    canvas.text(&words, left, (height - words.height) / 2, color);

    let mut place = None;
    if button {
        let area = Rect {
            left: width - px(PAD) - button_width,
            top: (height - px(32.0)) / 2,
            width: button_width,
            height: px(32.0),
        };
        let shape = (area.left as f32, area.top as f32, area.width as f32, area.height as f32);
        canvas.round_rect(shape, 6.0 * scale, RAISED);
        let label = block("Stop", Font { bold: true, ..font(14.0, scale) }, area.width, 1);
        canvas.text(
            &label,
            area.left + (area.width - label.width) / 2,
            area.top + (area.height - label.height) / 2,
            TEXT,
        );
        place = Some(area);
        // A thin line that travels along the lower edge while Claude works.
        let run = 120.0 * scale;
        let x = -run + (width as f32 + run) * phase;
        canvas.round_rect((x, height as f32 - 2.0 * scale, run, 2.0 * scale), 0.0, ACCENT);
    }
    let mut field =
        Rect { left, top: (height - px(26.0)) / 2, width: width - left - px(PAD), height: px(26.0) };
    if *state == Bar::Input {
        let label = block(model, font(13.0, scale), px(160.0), 1);
        let area = Rect {
            left: width - px(PAD) - label.width - px(20.0),
            top: (height - px(28.0)) / 2,
            width: label.width + px(20.0),
            height: px(28.0),
        };
        let shape = (area.left as f32, area.top as f32, area.width as f32, area.height as f32);
        canvas.round_rect(shape, 6.0 * scale, RAISED);
        canvas.text(&label, area.left + px(10.0), area.top + (area.height - label.height) / 2, MUTED);
        field.width = area.left - left - px(12.0);
        place = Some(area);
    }
    BarView { canvas, button: place, field }
}

pub struct CardView {
    pub canvas: Canvas,
    /// Some text did not fit. Such a card must not be shown.
    pub cut: bool,
    pub allow: Rect,
    pub deny: Rect,
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum Hover {
    #[default]
    None,
    Allow,
    Deny,
}

const CARD_WIDTH: f32 = 480.0;
/// Fits on a 1080 pixel screen at 150 %.
const DETAIL_LINES: i32 = 18;

/// One entry of the grey box on the card.
pub fn detail(text: &str, scale: f32) -> Block {
    block(text, font(14.0, scale), ((CARD_WIDTH - 64.0) * scale).round() as i32, DETAIL_LINES)
}

/// The question before a risky step. `left` is the share of time that is left.
pub fn card(question: &str, details: &[String], scale: f32, hover: Hover, left: f32) -> CardView {
    let px = |v: f32| (v * scale).round() as i32;
    let shadow = px(18.0);
    let width = px(CARD_WIDTH);
    let inner = width - px(40.0);
    let title = block(question, Font { bold: true, ..font(17.0, scale) }, inner, 4);
    let blocks: Vec<Block> = details.iter().map(|d| detail(d, scale)).collect();
    let cut = title.cut || blocks.iter().any(|b| b.cut);
    let list =
        blocks.iter().map(|b| b.height).sum::<i32>() + px(8.0) * (blocks.len().max(1) as i32 - 1) + px(20.0);
    let list = if blocks.is_empty() { 0 } else { list };
    let buttons = px(38.0);
    let height = px(20.0) + title.height + px(14.0) + list + px(18.0) + buttons + px(20.0);

    let mut canvas = Canvas::new(width + shadow * 2, height + shadow * 2);
    let (x, y) = (shadow as f32, shadow as f32);
    let (w, h) = (width as f32, height as f32);
    for i in (1..=6).rev() {
        let grow = i as f32 * 2.6 * scale;
        let area = (x - grow, y - grow + 4.0 * scale, w + grow * 2.0, h + grow * 2.0);
        canvas.round_rect(area, 12.0 * scale + grow, Color(0, 0, 0, 14));
    }
    canvas.round_rect((x, y, w, h), 12.0 * scale, SURFACE);
    canvas.round_outline((x + 0.5, y + 0.5, w - 1.0, h - 1.0), 12.0 * scale, 1.0, LINE);

    let edge = shadow + px(20.0);
    let mut line = shadow + px(20.0);
    canvas.text(&title, edge, line, TEXT);
    line += title.height + px(14.0);
    if !blocks.is_empty() {
        canvas.round_rect((edge as f32, line as f32, inner as f32, list as f32), 7.0 * scale, RAISED);
        line += px(10.0);
        for b in &blocks {
            canvas.text(b, edge + px(12.0), line, TEXT);
            line += b.height + px(8.0);
        }
        line += px(2.0);
    }
    line += px(18.0);

    let half = (inner - px(10.0)) / 2;
    let deny = Rect { left: edge, top: line, width: half, height: buttons };
    let allow = Rect { left: edge + half + px(10.0), top: line, width: half, height: buttons };
    let bold = Font { bold: true, ..font(15.0, scale) };
    let mut button = |area: Rect, label: &str, back: Color, front: Color| {
        let shape = (area.left as f32, area.top as f32, area.width as f32, area.height as f32);
        canvas.round_rect(shape, 7.0 * scale, back);
        let label = block(label, bold, area.width, 1);
        canvas.text(
            &label,
            area.left + (area.width - label.width) / 2,
            area.top + (area.height - label.height) / 2,
            front,
        );
    };
    button(deny, "Deny", if hover == Hover::Deny { LINE } else { RAISED }, TEXT);
    button(
        allow,
        "Allow",
        if hover == Hover::Allow { Color(0xFF, 0x85, 0x5E, 255) } else { ACCENT },
        ON_ACCENT,
    );
    // The time left, as a line that gets shorter. At the end the answer is no.
    let run = (w - 24.0 * scale) * left.clamp(0.0, 1.0);
    canvas.round_rect((x + 12.0 * scale, y + h - 3.0 * scale, run, 2.0 * scale), scale, LINE);
    CardView { canvas, cut, allow, deny }
}

/// The pointer; its tip is at `POINTER_TIP` times the scale.
pub const POINTER_SIZE: f32 = 72.0;
pub const POINTER_TIP: f32 = 28.0;

pub fn pointer(scale: f32, press: Option<f32>) -> Canvas {
    let side = (POINTER_SIZE * scale).round() as i32;
    let mut canvas = Canvas::new(side, side);
    let tip = POINTER_TIP * scale;
    if let Some(t) = press {
        let radius = (6.0 + 18.0 * t) * scale;
        let alpha = ((1.0 - t) * 230.0) as u8;
        let area = (tip - radius, tip - radius, radius * 2.0, radius * 2.0);
        canvas.ring(area, 3.0 * scale, Color(ACCENT.0, ACCENT.1, ACCENT.2, alpha));
    }
    let shape: Vec<(f32, f32)> =
        [(0.0, 0.0), (0.0, 23.0), (6.2, 17.6), (10.2, 26.4), (14.4, 24.5), (10.5, 15.9), (18.4, 15.4)]
            .iter()
            .map(|(x, y)| (tip + x * scale, tip + y * scale))
            .collect();
    let shifted: Vec<_> = shape.iter().map(|(x, y)| (x + scale, y + 1.5 * scale)).collect();
    canvas.polygon_outline(&shifted, 4.0 * scale, Color(0, 0, 0, 60));
    canvas.polygon_outline(&shape, 3.6 * scale, WHITE);
    canvas.polygon(&shape, ACCENT);
    canvas
}

/// Marks that point something out. Returns the picture and where its corner goes.
pub fn mark(shape: &Shape, area: Rect, text: &str, scale: f32, screen: Rect) -> (Canvas, i32, i32) {
    let px = |v: f32| (v * scale).round() as i32;
    let gap = px(8.0);
    let label =
        (!text.is_empty()).then(|| block(text, Font { bold: true, ..font(15.0, scale) }, px(300.0), 4));
    let (label_w, label_h) = label.as_ref().map_or((0, 0), |b| (b.width + px(24.0), b.height + px(14.0)));

    // The shape itself, in screen pixels.
    let ring = Rect {
        left: area.left - gap,
        top: area.top - gap,
        width: area.width + gap * 2,
        height: area.height + gap * 2,
    };
    let (cx, cy) = area.center();
    let body = match shape {
        Shape::Circle | Shape::Box => ring,
        Shape::Label => Rect { left: cx, top: cy, width: 1, height: 1 },
        Shape::Arrow { from } => Rect {
            left: from.0.min(cx),
            top: from.1.min(cy),
            width: (from.0 - cx).abs().max(1),
            height: (from.1 - cy).abs().max(1),
        },
    };
    // Below the shape when there is room, else above; always inside the screen.
    let below = body.top + body.height + px(10.0);
    let label_top = match shape {
        Shape::Arrow { from } if from.1 <= cy => from.1 - label_h - px(6.0),
        Shape::Arrow { from } => from.1 + px(6.0),
        _ if below + label_h <= screen.top + screen.height => below,
        _ => body.top - label_h - px(10.0),
    };
    let label_mid = if let Shape::Arrow { from } = shape { from.0 } else { cx };
    let label_left =
        (label_mid - label_w / 2).clamp(screen.left, (screen.left + screen.width - label_w).max(screen.left));
    let label_top = label_top.clamp(screen.top, (screen.top + screen.height - label_h).max(screen.top));

    let margin = px(14.0);
    let (mut l, mut t) = (body.left, body.top);
    let (mut r, mut b) = (body.left + body.width, body.top + body.height);
    if label.is_some() {
        (l, t) = (l.min(label_left), t.min(label_top));
        (r, b) = (r.max(label_left + label_w), b.max(label_top + label_h));
    }
    // Never larger than the screen it is on.
    l = (l - margin).max(screen.left - margin);
    t = (t - margin).max(screen.top - margin);
    r = (r + margin).min(screen.left + screen.width + margin);
    b = (b + margin).min(screen.top + screen.height + margin);
    let mut canvas = Canvas::new(r - l, b - t);
    let local = |x: i32, y: i32| ((x - l) as f32, (y - t) as f32);

    let (x, y) = local(ring.left, ring.top);
    let shape_area = (x, y, ring.width as f32, ring.height as f32);
    match shape {
        Shape::Circle => {
            canvas.ring(shape_area, 7.0 * scale, SHADE);
            canvas.ring(shape_area, 4.0 * scale, ACCENT);
        }
        Shape::Box => {
            canvas.round_outline(shape_area, 8.0 * scale, 7.0 * scale, SHADE);
            canvas.round_outline(shape_area, 8.0 * scale, 4.0 * scale, ACCENT);
        }
        Shape::Arrow { from } => {
            let (from, to) = (local(from.0, from.1), local(cx, cy));
            let (dx, dy) = (to.0 - from.0, to.1 - from.1);
            let len = dx.hypot(dy).max(1.0);
            let (ux, uy) = (dx / len, dy / len);
            let head = 18.0 * scale;
            let neck = (to.0 - ux * head * 0.8, to.1 - uy * head * 0.8);
            let wing = |side: f32| {
                (to.0 - ux * head - uy * side * head * 0.6, to.1 - uy * head + ux * side * head * 0.6)
            };
            let tip = [to, wing(1.0), wing(-1.0)];
            canvas.line(from, neck, 8.0 * scale, SHADE);
            canvas.polygon_outline(&tip, 4.0 * scale, SHADE);
            canvas.line(from, neck, 5.0 * scale, ACCENT);
            canvas.polygon(&tip, ACCENT);
        }
        Shape::Label => {}
    }
    if let Some(words) = label {
        let (x, y) = local(label_left, label_top);
        canvas.round_rect((x, y, label_w as f32, label_h as f32), 7.0 * scale, SURFACE);
        canvas.round_outline((x, y, label_w as f32, label_h as f32), 7.0 * scale, scale, LINE);
        canvas.text(&words, x as i32 + px(12.0), y as i32 + px(7.0), TEXT);
    }
    (canvas, l, t)
}

/// Tray and program icon.
pub fn icon(size: i32) -> Canvas {
    let mut canvas = Canvas::new(size, size);
    let s = size as f32;
    canvas.round_rect((0.0, 0.0, s, s), s * 0.24, SURFACE);
    canvas.sign(s * 0.14, s * 0.12, s * 0.72, ACCENT);
    canvas
}

#[cfg(test)]
mod tests {
    use super::*;

    const SCREEN: Rect = Rect { left: 0, top: 0, width: 1920, height: 1080 };

    #[test]
    fn a_command_is_shown_in_full_or_not_at_all() {
        let one = "Remove-Item 'C:\\Users\\me\\Documents\\some folder' -Recurse; ";
        let small = card("Run this command?", &["Get-Date".into()], 1.0, Hover::None, 1.0);
        for scale in [1.0, 1.25, 1.5, 2.0] {
            let view = card("Run this command?", &[one.repeat(9)], scale, Hover::None, 1.0);
            assert!(!view.cut && view.canvas.height() > small.canvas.height() + 100, "scale {scale}");
        }
        assert!(card("Run this command?", &[one.repeat(40)], 1.0, Hover::None, 1.0).cut);
        // Many empty lines must not push the end out of sight unnoticed.
        assert!(card("Run?", &[format!("dir{}del x", "\n".repeat(60))], 1.0, Hover::None, 1.0).cut);
    }

    #[test]
    fn buttons_are_inside_the_card_and_apart() {
        for scale in [1.0, 1.5, 2.25] {
            let view = card("Send it?", &["Press ctrl+enter".into()], scale, Hover::Allow, 0.5);
            assert!(view.allow.left > view.deny.left + view.deny.width);
            assert!(view.allow.left + view.allow.width < view.canvas.width());
            assert!(view.allow.top + view.allow.height < view.canvas.height());
        }
    }

    #[test]
    fn marks_near_the_edge_keep_their_label_on_the_screen() {
        for (x, y) in [(0, 0), (1900, 0), (0, 1060), (1900, 1060)] {
            let area = Rect { left: x, top: y, width: 20, height: 20 };
            for shape in [Shape::Circle, Shape::Box, Shape::Label, Shape::Arrow { from: (x - 200, y - 50) }] {
                let (canvas, left, top) = mark(&shape, area, "Click here to open the settings", 1.0, SCREEN);
                assert!(left >= -14 && top >= -14, "{shape:?} at {x},{y}: {left},{top}");
                assert!(left + canvas.width() <= 1920 + 14 && top + canvas.height() <= 1080 + 14);
            }
        }
    }

    #[test]
    fn only_a_running_task_has_a_stop_button() {
        assert!(bar(&Bar::Working("Opening Notepad".into()), "Opus 5.6", 1.0, 0.3, 0.0).button.is_some());
        assert!(bar(&Bar::Done("Done.".into()), "Opus 5.6", 1.0, 0.0, 0.0).button.is_none());
    }

    /// Renders the pictures for the README: `cargo test pictures -- --ignored`.
    #[test]
    #[ignore = "writes docs/img"]
    fn pictures() {
        let dir = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("docs").join("img");
        std::fs::create_dir_all(&dir).unwrap();
        let save = |name: &str, canvas: &Canvas| {
            let mut map = canvas.map.clone();
            // Windows rounds the corners of the bar on the screen.
            if name.starts_with("bar") {
                let (w, h) = (map.width() as f32, map.height() as f32);
                let mut shape = Canvas::new(w as i32, h as i32);
                shape.round_rect((0.0, 0.0, w, h), 16.0, TEXT);
                let shape = tiny_skia::Mask::from_pixmap(shape.map.as_ref(), tiny_skia::MaskType::Alpha);
                map.apply_mask(&shape);
            }
            map.save_png(dir.join(name)).unwrap();
        };
        let mut input = bar(&Bar::Input, "Opus 5.6", 2.0, 0.0, 0.0).canvas;
        // The real field is a control of Windows.
        let typed = block("Rename the photos on my desktop by date", font(16.0, 2.0), 800, 1);
        input.text(&typed, 124, (input.height() - typed.height) / 2, TEXT);
        save("bar-input.png", &input);
        save(
            "bar-working.png",
            &bar(&Bar::Working("Click button \"Export\"".into()), "Opus 5.6", 2.0, 0.55, 0.0).canvas,
        );
        save(
            "bar-listening.png",
            &bar(&Bar::Listening("open my downloads and".into()), "Opus 5.6", 2.0, 0.2, 0.8).canvas,
        );
        save(
            "bar-done.png",
            &bar(
                &Bar::Done("I put the 14 screenshots into a new folder called Trip.".into()),
                "Opus 5.6",
                2.0,
                0.0,
                0.0,
            )
            .canvas,
        );
        let details = [
            "Remove-Item 'C:\\Users\\me\\Downloads\\*.tmp'".to_string(),
            "Claude says: Deletes 31 temporary files".into(),
            "This command can delete files".into(),
        ];
        save("card.png", &card("Run this command?", &details, 2.0, Hover::None, 0.7).canvas);
        let area = Rect { left: 700, top: 500, width: 140, height: 40 };
        save("mark.png", &mark(&Shape::Circle, area, "Export is here", 2.0, SCREEN).0);
        save("pointer.png", &pointer(2.0, Some(0.4)));
        save("icon.png", &icon(256));
    }
}
