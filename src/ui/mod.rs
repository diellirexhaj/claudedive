//! Everything ClaudeDive shows: the bar, the pointer, marks, the Allow card
//! and the tray icon. All of it lives on one thread.
//!
//! Window procedures only note what happened; the work is done afterwards in
//! the message loop. That way Windows calling back into us can never meet
//! half-changed state. Timers run only while something moves or is about to
//! disappear, so an idle ClaudeDive uses no processor time.

mod layer;
pub mod paint;
pub mod views;

use crate::config::{MODELS, model_label};
use crate::hooks;
use crate::tools::{Gesture, Mark};
use crate::win::input::TAG;
use crate::win::screen::Rect;
use crate::win::{Wide, from_wide};
use anyhow::{Context as _, Result, anyhow};
use layer::Layer;
use std::cell::{Cell, RefCell};
use std::sync::atomic::{AtomicIsize, Ordering};
use std::sync::mpsc::{self, Receiver, Sender};
use std::sync::{Arc, OnceLock};
use std::time::{Duration, Instant};
pub use views::Bar;
use views::Hover;
use windows::Win32::Foundation::*;
use windows::Win32::Graphics::Dwm::{DWMWA_WINDOW_CORNER_PREFERENCE, DWMWCP_ROUND, DwmSetWindowAttribute};
use windows::Win32::Graphics::Gdi::*;
use windows::Win32::System::LibraryLoader::GetModuleHandleW;
use windows::Win32::UI::HiDpi::{GetDpiForMonitor, MDT_EFFECTIVE_DPI};
use windows::Win32::UI::Input::KeyboardAndMouse::*;
use windows::Win32::UI::Shell::*;
use windows::Win32::UI::WindowsAndMessaging::*;
use windows::core::w;

/// What the user did on screen.
#[derive(Clone, Debug, PartialEq)]
pub enum UserEvent {
    Hotkey,
    Submit(String),
    Stop,
    /// Closed the bar without an answer.
    Dismissed,
    ToggleListening,
    /// A model id picked in the menu.
    Model(String),
    OpenSettings,
    OpenHistory,
    Quit,
}

enum Command {
    Bar(Bar),
    Level(f32),
    Pointer((i32, i32), Gesture, Option<Sender<()>>),
    Mark(Mark),
    ClearMarks,
    Confirm { question: String, details: Vec<String>, at: Option<(i32, i32)>, answer: Sender<bool> },
    CancelConfirm,
    Listening(Option<bool>),
    Model(String),
    HideBar(Duration),
    Quit,
}

#[derive(Clone, Debug)]
pub struct Options {
    /// "ctrl+shift+space"; empty for none.
    pub hotkey: String,
    pub tray: bool,
    pub pointer_speed: f64,
    pub caption_seconds: f64,
    pub annotation_seconds: f64,
    pub visible_in_recordings: bool,
    pub model: String,
}

/// How other threads talk to the UI thread.
#[derive(Clone)]
pub struct Ui {
    commands: Sender<Command>,
    window: Arc<AtomicIsize>,
}

pub const CONFIRM_SECONDS: u64 = 60;
/// Part of the controls header, which nothing else here needs.
const WM_MOUSELEAVE: u32 = 0x02A3;
const WAKE: u32 = WM_APP + 1;
const TRAY: u32 = WM_APP + 2;
const HOTKEY_ID: i32 = 1;
const TIMER_ID: usize = 1;
const MODEL_BASE: usize = 100;
const FRAME_MS: u32 = 15;
const SLOW_MS: u32 = 200;

impl Ui {
    fn send(&self, command: Command) {
        if self.commands.send(command).is_ok() {
            let window = HWND(self.window.load(Ordering::Relaxed) as *mut _);
            let _ = unsafe { PostMessageW(Some(window), WAKE, WPARAM(0), LPARAM(0)) };
        }
    }

    pub fn bar(&self, bar: Bar) {
        self.send(Command::Bar(bar));
    }

    /// Loudness of the microphone, 0 to 1.
    pub fn level(&self, level: f32) {
        self.send(Command::Level(level));
    }

    /// Moves the pointer. For a press this returns when it has arrived, so the
    /// user sees where something happens before it does.
    pub fn pointer(&self, at: (i32, i32), gesture: Gesture) {
        if gesture == Gesture::Point {
            return self.send(Command::Pointer(at, gesture, None));
        }
        let (arrived, wait) = mpsc::channel();
        self.send(Command::Pointer(at, gesture, Some(arrived)));
        let _ = wait.recv_timeout(Duration::from_millis(600));
    }

    pub fn mark(&self, mark: Mark) {
        self.send(Command::Mark(mark));
    }

    pub fn clear_marks(&self) {
        self.send(Command::ClearMarks);
    }

    /// Asks the user. No answer in time, a stop, or a closed UI all mean no.
    pub fn confirm(
        &self,
        question: &str,
        details: &[String],
        at: Option<(i32, i32)>,
        stopped: impl Fn() -> bool,
    ) -> bool {
        let (answer, wait) = mpsc::channel();
        self.send(Command::Confirm { question: question.into(), details: details.to_vec(), at, answer });
        let end = Instant::now() + Duration::from_secs(CONFIRM_SECONDS + 2);
        while Instant::now() < end && !stopped() {
            match wait.recv_timeout(Duration::from_millis(50)) {
                Ok(allowed) => return allowed && !stopped(),
                Err(mpsc::RecvTimeoutError::Timeout) => {}
                Err(mpsc::RecvTimeoutError::Disconnected) => return false,
            }
        }
        self.send(Command::CancelConfirm);
        false
    }

    /// Microphone state for the tray menu; `None` when there is no voice.
    pub fn listening(&self, on: Option<bool>) {
        self.send(Command::Listening(on));
    }

    pub fn model(&self, id: &str) {
        self.send(Command::Model(id.into()));
    }

    /// Hides the bar after a while, unless something new is shown.
    pub fn hide_bar_in(&self, time: Duration) {
        self.send(Command::HideBar(time));
    }

    pub fn quit(&self) {
        self.send(Command::Quit);
    }
}

/// Whether the Allow card can show this text from start to end.
pub fn fits_on_card(text: &str) -> bool {
    text.chars().count() < 4000 && !views::detail(text, 1.0).cut
}

/// Starts the UI thread. Returns once its windows exist, with a note when the
/// hotkey is taken by another program.
pub fn start(
    options: Options,
    on_event: impl Fn(UserEvent) + Send + 'static,
) -> Result<(Ui, Option<String>)> {
    let (commands, inbox) = mpsc::channel();
    let window = Arc::new(AtomicIsize::new(0));
    let (ready, wait) = mpsc::channel();
    let shared = Arc::clone(&window);
    std::thread::Builder::new().name("ui".into()).spawn(move || {
        match State::new(options, inbox, Box::new(on_event)) {
            Ok((mut state, warning)) => {
                shared.store(state.main.0 as isize, Ordering::Relaxed);
                let _ = ready.send(Ok(warning));
                state.run();
            }
            Err(e) => {
                let _ = ready.send(Err(e));
            }
        }
    })?;
    let warning = wait.recv().map_err(|_| anyhow!("the window thread ended early"))??;
    Ok((Ui { commands, window }, warning))
}

// ------------------------------------------------------------------ messages

#[derive(Clone, Copy, Debug)]
enum Note {
    Wake,
    Hotkey,
    Timer,
    Submit,
    Escape,
    BarClick(i32, i32),
    BarInactive,
    CardMove(i32, i32),
    CardLeave,
    CardClick(i32, i32, bool),
    TrayClick,
    TrayMenu,
    ExplorerRestarted,
}

thread_local! {
    static NOTES: RefCell<Vec<Note>> = const { RefCell::new(Vec::new()) };
    static BAR_IMAGE: RefCell<(Vec<u8>, i32, i32)> = const { RefCell::new((Vec::new(), 0, 0)) };
    static BAR: Cell<isize> = const { Cell::new(0) };
    static CARD: Cell<isize> = const { Cell::new(0) };
}

fn note(n: Note) {
    NOTES.with_borrow_mut(|notes| notes.push(n));
}

fn explorer_message() -> u32 {
    static ID: OnceLock<u32> = OnceLock::new();
    *ID.get_or_init(|| unsafe { RegisterWindowMessageW(w!("TaskbarCreated")) })
}

fn field_brush() -> HBRUSH {
    static BRUSH: OnceLock<isize> = OnceLock::new();
    HBRUSH(*BRUSH.get_or_init(|| unsafe { CreateSolidBrush(paint::SURFACE.colorref()) }.0 as isize) as *mut _)
}

unsafe extern "system" fn procedure(hwnd: HWND, message: u32, wparam: WPARAM, lparam: LPARAM) -> LRESULT {
    let id = hwnd.0 as isize;
    let (is_bar, is_card) = (BAR.get() == id && id != 0, CARD.get() == id && id != 0);
    let point = || ((lparam.0 & 0xFFFF) as i16 as i32, ((lparam.0 >> 16) & 0xFFFF) as i16 as i32);
    // Clicks that ClaudeDive sends itself must never press its own buttons.
    let real = || unsafe { GetMessageExtraInfo() }.0 as usize != TAG;
    match message {
        WAKE => note(Note::Wake),
        WM_HOTKEY => note(Note::Hotkey),
        WM_TIMER => note(Note::Timer),
        TRAY => match lparam.0 as u32 {
            WM_LBUTTONUP => note(Note::TrayClick),
            WM_RBUTTONUP | WM_CONTEXTMENU => note(Note::TrayMenu),
            _ => {}
        },
        WM_MOUSEACTIVATE if is_card => return LRESULT(MA_NOACTIVATE as isize),
        WM_ACTIVATE if is_bar && (wparam.0 & 0xFFFF) as u32 == WA_INACTIVE => note(Note::BarInactive),
        WM_LBUTTONUP if is_bar && real() => {
            let (x, y) = point();
            note(Note::BarClick(x, y));
        }
        WM_LBUTTONUP if is_card => {
            let (x, y) = point();
            note(Note::CardClick(x, y, real()));
        }
        WM_MOUSEMOVE if is_card => {
            let mut track = TRACKMOUSEEVENT {
                cbSize: size_of::<TRACKMOUSEEVENT>() as u32,
                dwFlags: TME_LEAVE,
                hwndTrack: hwnd,
                dwHoverTime: 0,
            };
            let _ = unsafe { TrackMouseEvent(&mut track) };
            let (x, y) = point();
            note(Note::CardMove(x, y));
        }
        WM_MOUSELEAVE if is_card => note(Note::CardLeave),
        WM_CTLCOLOREDIT => unsafe {
            let dc = HDC(wparam.0 as *mut _);
            SetTextColor(dc, paint::TEXT.colorref());
            SetBkColor(dc, paint::SURFACE.colorref());
            return LRESULT(field_brush().0 as isize);
        },
        WM_ERASEBKGND if is_bar => return LRESULT(1),
        WM_PAINT if is_bar => unsafe {
            let mut ps = PAINTSTRUCT::default();
            let dc = BeginPaint(hwnd, &mut ps);
            BAR_IMAGE.with_borrow(|(pixels, w, h)| {
                if !pixels.is_empty() {
                    let mut info = BITMAPINFO::default();
                    info.bmiHeader.biSize = size_of::<BITMAPINFOHEADER>() as u32;
                    info.bmiHeader.biWidth = *w;
                    info.bmiHeader.biHeight = -*h;
                    info.bmiHeader.biPlanes = 1;
                    info.bmiHeader.biBitCount = 32;
                    let (uw, uh) = (*w as u32, *h as u32);
                    SetDIBitsToDevice(
                        dc,
                        0,
                        0,
                        uw,
                        uh,
                        0,
                        0,
                        0,
                        uh,
                        pixels.as_ptr().cast(),
                        &info,
                        DIB_RGB_COLORS,
                    );
                }
            });
            let _ = EndPaint(hwnd, &ps);
            return LRESULT(0);
        },
        m if m == explorer_message() && m != 0 => note(Note::ExplorerRestarted),
        _ => {}
    }
    unsafe { DefWindowProcW(hwnd, message, wparam, lparam) }
}

// --------------------------------------------------------------------- state

struct Card {
    layer: Layer,
    question: String,
    details: Vec<String>,
    answer: Sender<bool>,
    allow: Rect,
    deny: Rect,
    hover: Hover,
    scale: f32,
    at: (i32, i32),
    shown: Instant,
}

struct Glide {
    from: (f32, f32),
    to: (f32, f32),
    start: Instant,
    time: Duration,
    press: bool,
    arrived: Option<Sender<()>>,
}

struct State {
    options: Options,
    inbox: Receiver<Command>,
    on_event: Box<dyn Fn(UserEvent)>,
    class: Wide,
    main: HWND,
    bar_window: HWND,
    field: HWND,
    field_font: HFONT,
    bar: Bar,
    bar_scale: f32,
    /// Bottom centre of the bar, chosen when it appears.
    bar_at: (i32, i32),
    bar_until: Option<Instant>,
    button: Option<Rect>,
    /// The window the user was in before the bar took the keyboard.
    previous: HWND,
    level: f32,
    begun: Instant,
    pointer: Layer,
    pointer_at: Option<(f32, f32)>,
    pointer_scale: f32,
    glide: Option<Glide>,
    press: Option<Instant>,
    pointer_until: Option<Instant>,
    marks: Vec<(Layer, Instant)>,
    card: Option<Card>,
    listening: Option<bool>,
    icon: Option<HICON>,
    timer: u32,
    motion: bool,
    quit: bool,
}

fn monitor(at: (i32, i32)) -> (Rect, Rect, f32) {
    unsafe {
        let handle = MonitorFromPoint(POINT { x: at.0, y: at.1 }, MONITOR_DEFAULTTONEAREST);
        let mut info = MONITORINFO { cbSize: size_of::<MONITORINFO>() as u32, ..Default::default() };
        let _ = GetMonitorInfoW(handle, &mut info);
        let (mut x, mut y) = (96, 96);
        let _ = GetDpiForMonitor(handle, MDT_EFFECTIVE_DPI, &mut x, &mut y);
        (Rect::from_win(info.rcMonitor), Rect::from_win(info.rcWork), x as f32 / 96.0)
    }
}

fn cursor() -> (i32, i32) {
    let mut p = POINT::default();
    let _ = unsafe { GetCursorPos(&mut p) };
    (p.x, p.y)
}

/// Windows has a switch for people who do not want moving things.
fn animations_enabled() -> bool {
    let mut on = BOOL(1);
    let read = unsafe {
        SystemParametersInfoW(
            SPI_GETCLIENTAREAANIMATION,
            0,
            Some((&raw mut on).cast()),
            SYSTEM_PARAMETERS_INFO_UPDATE_FLAGS(0),
        )
    };
    read.is_err() || on.as_bool()
}

use windows::core::BOOL;

fn make_icon(canvas: &paint::Canvas) -> Option<HICON> {
    let (w, h) = (canvas.width(), canvas.height());
    let mut straight = canvas.bgra();
    for p in straight.as_chunks_mut::<4>().0 {
        let a = u32::from(p[3]).max(1);
        for c in &mut p[..3] {
            *c = (u32::from(*c) * 255 / a).min(255) as u8;
        }
    }
    unsafe {
        let color = CreateBitmap(w, h, 1, 32, Some(straight.as_ptr().cast()));
        let zeros = vec![0u8; (((w + 15) / 16) * 2 * h) as usize];
        let mask = CreateBitmap(w, h, 1, 1, Some(zeros.as_ptr().cast()));
        let info = ICONINFO { fIcon: true.into(), xHotspot: 0, yHotspot: 0, hbmMask: mask, hbmColor: color };
        let icon = CreateIconIndirect(&info).ok();
        let _ = DeleteObject(color.into());
        let _ = DeleteObject(mask.into());
        icon
    }
}

impl State {
    fn new(
        options: Options,
        inbox: Receiver<Command>,
        on_event: Box<dyn Fn(UserEvent)>,
    ) -> Result<(State, Option<String>)> {
        unsafe {
            let module: HINSTANCE = GetModuleHandleW(None)?.into();
            let class = Wide::new("ClaudeDiveWindow");
            let definition = WNDCLASSW {
                lpfnWndProc: Some(procedure),
                hInstance: module,
                lpszClassName: class.ptr(),
                hCursor: LoadCursorW(None, IDC_ARROW)?,
                ..Default::default()
            };
            RegisterClassW(&definition);
            let window = |style_ex, title: &str| {
                CreateWindowExW(
                    style_ex,
                    class.ptr(),
                    Wide::new(title).ptr(),
                    WS_POPUP,
                    0,
                    0,
                    1,
                    1,
                    None,
                    None,
                    Some(module),
                    None,
                )
            };
            let main = window(WS_EX_TOOLWINDOW, "ClaudeDive").context("could not create a window")?;
            let bar_window = window(WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE, "ClaudeDive")?;
            BAR.set(bar_window.0 as isize);
            layer::hide_from_capture(bar_window, options.visible_in_recordings);
            let corner = DWMWCP_ROUND;
            // Only Windows 11 knows this one.
            let _ = DwmSetWindowAttribute(
                bar_window,
                DWMWA_WINDOW_CORNER_PREFERENCE,
                (&raw const corner).cast(),
                size_of_val(&corner) as u32,
            );
            let field = CreateWindowExW(
                WINDOW_EX_STYLE(0),
                w!("EDIT"),
                w!(""),
                WS_CHILD | WINDOW_STYLE(ES_AUTOHSCROLL as u32),
                0,
                0,
                10,
                10,
                Some(bar_window),
                None,
                Some(module),
                None,
            )?;
            let pointer = Layer::new(&class, "ClaudeDive pointer", true, options.visible_in_recordings)?;

            let mut warning = None;
            if !options.hotkey.is_empty() {
                let result =
                    crate::keys::hotkey(&options.hotkey).map_err(|e| e.to_string()).and_then(|(mods, vk)| {
                        let mut flags = MOD_NOREPEAT;
                        for m in mods {
                            flags |= match m {
                                "ctrl" => MOD_CONTROL,
                                "alt" => MOD_ALT,
                                "shift" => MOD_SHIFT,
                                _ => MOD_WIN,
                            };
                        }
                        RegisterHotKey(Some(main), HOTKEY_ID, flags, u32::from(vk)).map_err(|_| {
                            format!(
                                "Another program already uses {}. Change hotkey in the settings.",
                                options.hotkey
                            )
                        })
                    });
                warning = result.err();
            }

            let mut state = State {
                options,
                inbox,
                on_event,
                class,
                main,
                bar_window,
                field,
                field_font: HFONT::default(),
                bar: Bar::Hidden,
                bar_scale: 1.0,
                bar_at: (0, 0),
                bar_until: None,
                button: None,
                previous: HWND::default(),
                level: 0.0,
                begun: Instant::now(),
                pointer,
                pointer_at: None,
                pointer_scale: 1.0,
                glide: None,
                press: None,
                pointer_until: None,
                marks: Vec::new(),
                card: None,
                listening: None,
                icon: None,
                timer: 0,
                motion: animations_enabled(),
                quit: false,
            };
            state.add_tray();
            Ok((state, warning))
        }
    }

    fn run(&mut self) {
        let mut message = MSG::default();
        while unsafe { GetMessageW(&mut message, None, 0, 0) }.as_bool() {
            let mut handled = false;
            if message.hwnd == self.field && message.message == WM_KEYDOWN {
                match VIRTUAL_KEY(message.wParam.0 as u16) {
                    VK_RETURN => {
                        note(Note::Submit);
                        handled = true;
                    }
                    VK_ESCAPE => {
                        note(Note::Escape);
                        handled = true;
                    }
                    _ => {}
                }
            }
            if !handled {
                unsafe {
                    let _ = TranslateMessage(&message);
                    DispatchMessageW(&message);
                }
            }
            loop {
                let notes = NOTES.take();
                if notes.is_empty() {
                    break;
                }
                for n in notes {
                    self.handle(n);
                }
            }
            if self.quit {
                break;
            }
            self.schedule();
        }
        self.remove_tray();
    }

    fn handle(&mut self, n: Note) {
        match n {
            Note::Wake => {
                while let Ok(command) = self.inbox.try_recv() {
                    self.command(command);
                }
            }
            Note::Hotkey | Note::TrayClick => (self.on_event)(UserEvent::Hotkey),
            Note::Timer => self.tick(),
            Note::Submit => {
                let text = self.field_text();
                if !text.trim().is_empty() {
                    (self.on_event)(UserEvent::Submit(text.trim().to_string()));
                }
            }
            Note::Escape => (self.on_event)(UserEvent::Dismissed),
            Note::BarInactive => {
                // Clicking elsewhere closes an empty bar; typed text is kept.
                if self.bar == Bar::Input && self.field_text().trim().is_empty() {
                    (self.on_event)(UserEvent::Dismissed);
                }
            }
            Note::BarClick(x, y) => {
                if self.button.is_some_and(|b| b.contains(x, y)) {
                    if self.bar == Bar::Input {
                        self.model_menu();
                    } else {
                        (self.on_event)(UserEvent::Stop);
                    }
                } else if matches!(self.bar, Bar::Done(_) | Bar::Failed(_)) {
                    self.show_bar(Bar::Hidden);
                }
            }
            Note::CardMove(x, y) => {
                let hover = self.card.as_ref().map_or(Hover::None, |c| match () {
                    () if c.allow.contains(x, y) => Hover::Allow,
                    () if c.deny.contains(x, y) => Hover::Deny,
                    () => Hover::None,
                });
                self.hover(hover);
            }
            Note::CardLeave => self.hover(Hover::None),
            Note::CardClick(x, y, real) => {
                let Some(card) = &self.card else { return };
                if card.deny.contains(x, y) {
                    self.answer(false);
                } else if card.allow.contains(x, y)
                    && real
                    && hooks::user_clicked_just_now()
                    // A click that was already on its way when the card appeared.
                    && card.shown.elapsed() > Duration::from_millis(500)
                {
                    self.answer(true);
                }
            }
            Note::TrayMenu => self.tray_menu(),
            Note::ExplorerRestarted => self.add_tray(),
        }
    }

    fn command(&mut self, command: Command) {
        match command {
            Command::Bar(bar) => self.show_bar(bar),
            Command::Level(level) => self.level = self.level * 0.6 + level * 0.4,
            Command::Pointer(at, gesture, arrived) => self.point(at, gesture == Gesture::Press, arrived),
            Command::Mark(mark) => self.add_mark(&mark),
            Command::ClearMarks => self.marks.clear(),
            Command::Confirm { question, details, at, answer } => self.ask(question, details, at, answer),
            Command::CancelConfirm => self.answer(false),
            Command::Listening(on) => self.listening = on,
            Command::Model(id) => {
                self.options.model = id;
                if self.bar == Bar::Input {
                    self.draw_bar();
                }
            }
            Command::HideBar(time) => self.bar_until = Some(Instant::now() + time),
            Command::Quit => self.quit = true,
        }
    }

    // ----------------------------------------------------------------- timer

    fn schedule(&mut self) {
        let moving = self.glide.is_some()
            || self.press.is_some()
            || (self.motion && matches!(self.bar, Bar::Working(_) | Bar::Listening(_)));
        let waiting = self.bar_until.is_some()
            || self.pointer_until.is_some()
            || !self.marks.is_empty()
            || self.card.is_some();
        let wanted = if moving {
            FRAME_MS
        } else if waiting {
            SLOW_MS
        } else {
            0
        };
        if wanted != self.timer {
            unsafe {
                if wanted == 0 {
                    let _ = KillTimer(Some(self.main), TIMER_ID);
                } else {
                    SetTimer(Some(self.main), TIMER_ID, wanted, None);
                }
            }
            self.timer = wanted;
        }
    }

    fn tick(&mut self) {
        let now = Instant::now();
        self.move_pointer(now);
        if self.motion && matches!(self.bar, Bar::Working(_) | Bar::Listening(_)) {
            self.draw_bar();
        }
        if self.bar_until.is_some_and(|t| now >= t) {
            self.show_bar(Bar::Hidden);
        }
        self.marks.retain(|(_, until)| now < *until);
        if let Some(card) = &self.card {
            if card.shown.elapsed() >= Duration::from_secs(CONFIRM_SECONDS) {
                self.answer(false);
            } else {
                self.draw_card();
            }
        }
    }

    // ------------------------------------------------------------------- bar

    fn field_text(&self) -> String {
        let mut buffer = vec![0u16; unsafe { GetWindowTextLengthW(self.field) }.max(0) as usize + 1];
        unsafe { GetWindowTextW(self.field, &mut buffer) };
        from_wide(&buffer)
    }

    fn show_bar(&mut self, bar: Bar) {
        let was = std::mem::replace(&mut self.bar, bar);
        self.bar_until = None;
        if self.bar == Bar::Input && was != Bar::Input {
            self.previous = unsafe { GetForegroundWindow() };
        } else if was == Bar::Input
            && self.bar != Bar::Input
            && unsafe { GetForegroundWindow() } == self.bar_window
        {
            let _ = unsafe { SetForegroundWindow(self.previous) };
        }
        if self.bar == Bar::Hidden {
            let _ = unsafe { ShowWindow(self.bar_window, SW_HIDE) };
            return;
        }
        if was == Bar::Hidden {
            let (_, work, scale) = monitor(cursor());
            self.bar_scale = scale;
            self.bar_at = (work.left + work.width / 2, work.top + work.height - (28.0 * scale) as i32);
            self.begun = Instant::now();
            unsafe {
                let old = self.field_font;
                self.field_font =
                    paint::font_handle(paint::Font { size: 17.0 * scale, bold: false, mono: false });
                SendMessageW(
                    self.field,
                    WM_SETFONT,
                    Some(WPARAM(self.field_font.0 as usize)),
                    Some(LPARAM(1)),
                );
                if !old.is_invalid() {
                    let _ = DeleteObject(old.into());
                }
            }
        }
        if let Bar::Done(text) | Bar::Failed(text) = &self.bar {
            // Long enough to read: about 15 characters a second.
            let read = text.chars().count() as f64 / 15.0;
            self.bar_until =
                Some(Instant::now() + Duration::from_secs_f64(self.options.caption_seconds.max(read)));
        }
        let typing = self.bar == Bar::Input;
        unsafe {
            let style = GetWindowLongW(self.bar_window, GWL_EXSTYLE);
            // Only the text field may take the keyboard away from the user's app.
            let quiet = WS_EX_NOACTIVATE.0 as i32;
            let wanted = if typing { style & !quiet } else { style | quiet };
            SetWindowLongW(self.bar_window, GWL_EXSTYLE, wanted);
            let _ = ShowWindow(self.field, if typing { SW_SHOW } else { SW_HIDE });
        }
        self.draw_bar();
        let flags = SWP_NOMOVE
            | SWP_NOSIZE
            | SWP_SHOWWINDOW
            | if typing { SET_WINDOW_POS_FLAGS(0) } else { SWP_NOACTIVATE };
        let _ = unsafe { SetWindowPos(self.bar_window, Some(HWND_TOPMOST), 0, 0, 0, 0, flags) };
        if typing && was != Bar::Input {
            unsafe {
                let _ = SetWindowTextW(self.field, w!(""));
                let _ = SetForegroundWindow(self.bar_window);
                let _ = SetFocus(Some(self.field));
            }
        }
    }

    fn draw_bar(&mut self) {
        let phase = (self.begun.elapsed().as_secs_f32() / 1.8).fract();
        let view = views::bar(&self.bar, model_label(&self.options.model), self.bar_scale, phase, self.level);
        let (w, h) = (view.canvas.width(), view.canvas.height());
        self.button = view.button;
        let resized = BAR_IMAGE.with_borrow_mut(|image| {
            let resized = (image.1, image.2) != (w, h);
            *image = (view.canvas.bgra(), w, h);
            resized
        });
        unsafe {
            if resized || self.timer == 0 {
                let (x, y) = (self.bar_at.0 - w / 2, self.bar_at.1 - h);
                let _ = SetWindowPos(self.bar_window, None, x, y, w, h, SWP_NOACTIVATE | SWP_NOZORDER);
                let f = view.field;
                let _ = SetWindowPos(
                    self.field,
                    None,
                    f.left,
                    f.top,
                    f.width,
                    f.height,
                    SWP_NOACTIVATE | SWP_NOZORDER,
                );
            }
            let _ = InvalidateRect(Some(self.bar_window), None, false);
        }
    }

    // --------------------------------------------------------------- pointer

    fn point(&mut self, at: (i32, i32), press: bool, arrived: Option<Sender<()>>) {
        let from = self.pointer_at.filter(|_| self.pointer.is_shown()).unwrap_or_else(|| {
            let (x, y) = cursor();
            (x as f32, y as f32)
        });
        let to = (at.0 as f32, at.1 as f32);
        let distance = (to.0 - from.0).hypot(to.1 - from.1);
        let speed = self.options.pointer_speed.max(0.1) as f32;
        let ms = if self.motion { (300.0 + distance * 0.45).min(1000.0) / speed } else { 0.0 };
        self.pointer_scale = monitor(at).2;
        self.press = None;
        self.pointer_until = None;
        self.glide = Some(Glide {
            from,
            to,
            start: Instant::now(),
            time: Duration::from_secs_f32(ms.min(450.0) / 1000.0),
            press,
            arrived,
        });
        self.pointer_at = Some(from);
        self.draw_pointer();
        self.move_pointer(Instant::now());
    }

    fn pointer_corner(&self) -> (i32, i32) {
        let (x, y) = self.pointer_at.unwrap_or_default();
        let tip = views::POINTER_TIP * self.pointer_scale;
        ((x - tip).round() as i32, (y - tip).round() as i32)
    }

    fn draw_pointer(&mut self) {
        const RIPPLE: f32 = 0.35;
        let press = self.press.map(|t| t.elapsed().as_secs_f32() / RIPPLE).filter(|t| *t < 1.0);
        if press.is_none() {
            self.press = None;
        }
        let (x, y) = self.pointer_corner();
        let canvas = views::pointer(self.pointer_scale, press);
        self.pointer.show(&canvas, x, y, 255);
    }

    fn move_pointer(&mut self, now: Instant) {
        if let Some(glide) = &mut self.glide {
            let t = if glide.time.is_zero() {
                1.0
            } else {
                (now - glide.start).as_secs_f32() / glide.time.as_secs_f32()
            };
            let eased = 1.0 - (1.0 - t.clamp(0.0, 1.0)).powi(3);
            let along = |a: f32, b: f32| a + (b - a) * eased;
            self.pointer_at = Some((along(glide.from.0, glide.to.0), along(glide.from.1, glide.to.1)));
            if t >= 1.0 {
                if let Some(arrived) = glide.arrived.take() {
                    let _ = arrived.send(());
                }
                if glide.press {
                    self.press = Some(now);
                }
                self.glide = None;
                self.pointer_until = Some(now + Duration::from_secs(3));
            }
            let (x, y) = self.pointer_corner();
            self.pointer.move_to(x, y);
        } else if self.press.is_some() {
            self.draw_pointer();
        } else if self.pointer_until.is_some_and(|t| now >= t) {
            self.pointer.hide();
            self.pointer_until = None;
        }
    }

    // ----------------------------------------------------------------- marks

    fn add_mark(&mut self, mark: &Mark) {
        let (screen, _, scale) = monitor(mark.area.center());
        let (canvas, x, y) = views::mark(&mark.shape, mark.area, &mark.text, scale, screen);
        if let Ok(mut layer) =
            Layer::new(&self.class, "ClaudeDive mark", true, self.options.visible_in_recordings)
        {
            layer.show(&canvas, x, y, 255);
            let until = Instant::now() + Duration::from_secs_f64(self.options.annotation_seconds);
            self.marks.push((layer, until));
        }
    }

    // ------------------------------------------------------------------ card

    fn ask(&mut self, question: String, details: Vec<String>, at: Option<(i32, i32)>, answer: Sender<bool>) {
        self.answer(false);
        let anchor = at.unwrap_or_else(cursor);
        let (_, work, scale) = monitor(anchor);
        let Ok(layer) =
            Layer::new(&self.class, "ClaudeDive question", false, self.options.visible_in_recordings)
        else {
            let _ = answer.send(false);
            return;
        };
        CARD.set(layer.hwnd.0 as isize);
        let size = views::card(&question, &details, scale, Hover::None, 1.0);
        let (w, h) = (size.canvas.width(), size.canvas.height());
        if size.cut || h > work.height + (40.0 * scale) as i32 {
            // Nobody can agree to something they cannot see.
            let _ = answer.send(false);
            return;
        }
        // Beside the control it is about, or above the bar. Never right under
        // the user's own pointer, where a click may already be on its way.
        let (x, y) = match at {
            Some((x, y)) if x + 40 + w <= work.left + work.width => (x + 40, y - h / 2),
            Some((x, y)) => (x - 40 - w, y - h / 2),
            None => (work.left + (work.width - w) / 2, work.top + work.height - h - (110.0 * scale) as i32),
        };
        let x = x.clamp(work.left, (work.left + work.width - w).max(work.left));
        let y = y.clamp(work.top, (work.top + work.height - h).max(work.top));
        self.card = Some(Card {
            layer,
            question,
            details,
            answer,
            allow: size.allow,
            deny: size.deny,
            hover: Hover::None,
            scale,
            at: (x, y),
            shown: Instant::now(),
        });
        self.draw_card();
    }

    fn draw_card(&mut self) {
        if let Some(card) = &mut self.card {
            let left = 1.0 - card.shown.elapsed().as_secs_f32() / CONFIRM_SECONDS as f32;
            let view = views::card(&card.question, &card.details, card.scale, card.hover, left);
            card.layer.show(&view.canvas, card.at.0, card.at.1, 255);
        }
    }

    fn hover(&mut self, hover: Hover) {
        if let Some(card) = &mut self.card
            && card.hover != hover
        {
            card.hover = hover;
            self.draw_card();
        }
    }

    fn answer(&mut self, allowed: bool) {
        if let Some(card) = self.card.take() {
            let _ = card.answer.send(allowed);
            CARD.set(0);
        }
    }

    // ------------------------------------------------------------------ tray

    fn tray_data(&self) -> NOTIFYICONDATAW {
        let mut data = NOTIFYICONDATAW {
            cbSize: size_of::<NOTIFYICONDATAW>() as u32,
            hWnd: self.main,
            uID: 1,
            uFlags: NIF_ICON | NIF_MESSAGE | NIF_TIP,
            uCallbackMessage: TRAY,
            hIcon: self.icon.unwrap_or_default(),
            ..Default::default()
        };
        for (to, from) in data.szTip.iter_mut().zip("ClaudeDive".encode_utf16()) {
            *to = from;
        }
        data
    }

    fn add_tray(&mut self) {
        if !self.options.tray {
            return;
        }
        if self.icon.is_none() {
            let size = unsafe { GetSystemMetrics(SM_CXSMICON) }.max(16);
            self.icon = make_icon(&views::icon(size));
        }
        let _ = unsafe { Shell_NotifyIconW(NIM_ADD, &self.tray_data()) };
    }

    fn remove_tray(&mut self) {
        if self.options.tray {
            let _ = unsafe { Shell_NotifyIconW(NIM_DELETE, &self.tray_data()) };
        }
    }

    /// The models as menu entries, numbered from `MODEL_BASE`.
    fn models(&self) -> Vec<(String, String)> {
        let mut all: Vec<_> =
            MODELS.iter().map(|(id, label, _)| (id.to_string(), label.to_string())).collect();
        if !all.iter().any(|(id, _)| *id == self.options.model) {
            all.push((self.options.model.clone(), self.options.model.clone()));
        }
        all
    }

    fn add_models(&self, menu: HMENU) {
        for (i, (id, label)) in self.models().iter().enumerate() {
            let flags = if *id == self.options.model { MF_STRING | MF_CHECKED } else { MF_STRING };
            let _ = unsafe { AppendMenuW(menu, flags, MODEL_BASE + i, Wide::new(label).ptr()) };
        }
    }

    fn picked_model(&self, chosen: usize) {
        if let Some((id, _)) = chosen.checked_sub(MODEL_BASE).and_then(|i| self.models().into_iter().nth(i)) {
            (self.on_event)(UserEvent::Model(id));
        }
    }

    /// From the model name in the input bar.
    fn model_menu(&mut self) {
        let Some(button) = self.button else { return };
        let mut corner = POINT { x: button.left, y: button.top };
        let chosen = unsafe {
            let Ok(menu) = CreatePopupMenu() else { return };
            self.add_models(menu);
            let _ = ClientToScreen(self.bar_window, &mut corner);
            let flags = TPM_RETURNCMD | TPM_NONOTIFY | TPM_BOTTOMALIGN;
            let chosen = TrackPopupMenu(menu, flags, corner.x, corner.y, None, self.bar_window, None);
            let _ = DestroyMenu(menu);
            let _ = SetFocus(Some(self.field));
            chosen.0 as usize
        };
        self.picked_model(chosen);
    }

    fn tray_menu(&mut self) {
        const ASK: usize = 1;
        const LISTEN: usize = 2;
        const SETTINGS: usize = 3;
        const HISTORY: usize = 4;
        const QUIT: usize = 5;
        let chosen = unsafe {
            let Ok(menu) = CreatePopupMenu() else { return };
            let add = |id: usize, text: &str, flags: MENU_ITEM_FLAGS| {
                let _ = AppendMenuW(menu, MF_STRING | flags, id, Wide::new(text).ptr());
            };
            let none = MENU_ITEM_FLAGS(0);
            let ask = if self.options.hotkey.is_empty() {
                "Ask Claude".into()
            } else {
                format!("Ask Claude\t{}", self.options.hotkey)
            };
            add(ASK, &ask, none);
            if let Some(on) = self.listening {
                add(LISTEN, "Listen for the wake word", if on { MF_CHECKED } else { none });
            }
            if let Ok(models) = CreatePopupMenu() {
                self.add_models(models);
                let title = format!("Model\t{}", model_label(&self.options.model));
                let _ = AppendMenuW(menu, MF_POPUP, models.0 as usize, Wide::new(&title).ptr());
            }
            let _ = AppendMenuW(menu, MF_SEPARATOR, 0, None);
            add(SETTINGS, "Settings", none);
            add(HISTORY, "What Claude did", none);
            let _ = AppendMenuW(menu, MF_SEPARATOR, 0, None);
            add(QUIT, "Quit", none);
            let (x, y) = cursor();
            // Needed so that the menu closes when the user clicks elsewhere.
            let _ = SetForegroundWindow(self.main);
            let chosen = TrackPopupMenu(menu, TPM_RETURNCMD | TPM_NONOTIFY, x, y, None, self.main, None);
            let _ = DestroyMenu(menu);
            chosen.0 as usize
        };
        let event = match chosen {
            ASK => UserEvent::Hotkey,
            LISTEN => UserEvent::ToggleListening,
            SETTINGS => UserEvent::OpenSettings,
            HISTORY => UserEvent::OpenHistory,
            QUIT => UserEvent::Quit,
            _ => return self.picked_model(chosen),
        };
        (self.on_event)(event);
    }
}
