//! What happens when: requests, answers, stopping, follow-ups.
//!
//! One thread owns all of this and gets everything as events, so there is no
//! shared state to get out of step.

use crate::claude::{self, Session};
use crate::config::{Settings, data_dir, settings_path};
use crate::host;
use crate::prompt::{self, Context};
use crate::safety::clip;
use crate::tools::{Front, Gesture, Mark};
use crate::ui::{self, Bar, Ui, UserEvent};
use crate::voice::{Heard, Mode, Voice};
use crate::win::window;
use anyhow::Result;
use std::sync::atomic::{AtomicBool, Ordering::Relaxed};
use std::sync::mpsc::{self, Receiver, Sender};
use std::sync::{Arc, Mutex, RwLock};
use std::time::{Duration, Instant};

/// A request within this time continues the conversation; later ones start fresh.
const CONVERSATION: Duration = Duration::from_secs(600);
/// How long Claude Code gets to stop by itself.
const STOP_GRACE: Duration = Duration::from_secs(2);
const ANSWER_WAIT: Duration = Duration::from_secs(60);
const HOTKEY_LISTEN: Duration = Duration::from_secs(10);

/// The on-screen side as the tools see it.
#[derive(Clone)]
pub struct Desk {
    pub ui: Ui,
    pub stopped: Arc<AtomicBool>,
    pub settings: Arc<RwLock<Settings>>,
    /// The user is typing a change to the running task. Steps wait until then.
    pub changing: Arc<AtomicBool>,
    /// Standalone tool server: when the last call ended. Nobody else resets the
    /// stop or hides the bar there.
    pub alone: Option<Arc<Mutex<Instant>>>,
}

impl Front for Desk {
    fn stopped(&self) -> bool {
        self.stopped.load(Relaxed)
    }

    fn hands_on(&self) -> bool {
        crate::hooks::user_is_active()
    }

    fn typing(&self) -> bool {
        self.changing.load(Relaxed)
    }

    fn confirm(&self, question: &str, details: &[String], at: Option<(i32, i32)>) -> bool {
        self.ui.confirm(question, details, at, || self.stopped())
    }

    fn pointer(&self, at: (i32, i32), gesture: Gesture) {
        self.ui.pointer(at, gesture);
    }

    fn caption(&self, text: &str) {
        if !self.stopped() && !self.typing() && !text.is_empty() {
            self.ui.bar(Bar::Working(clip(text, 160)));
        }
    }

    fn mark(&self, mark: Mark) {
        self.ui.mark(mark);
    }

    fn clear_marks(&self) {
        self.ui.clear_marks();
    }

    fn call_started(&self) {
        if let Some(last) = &self.alone {
            // A stop holds as long as Claude keeps trying. A pause means the
            // turn is over and this is a new request.
            if last.lock().unwrap_or_else(|e| e.into_inner()).elapsed() > Duration::from_secs(10) {
                self.stopped.store(false, Relaxed);
            }
        }
    }

    fn call_ended(&self) {
        if let Some(last) = &self.alone {
            *last.lock().unwrap_or_else(|e| e.into_inner()) = Instant::now();
            self.ui.hide_bar_in(Duration::from_secs(4));
        }
    }

    fn settings(&self) -> Settings {
        self.settings.read().unwrap_or_else(|e| e.into_inner()).clone()
    }
}

pub fn ui_options(settings: &Settings, tray: bool, hotkey: bool) -> ui::Options {
    ui::Options {
        hotkey: if hotkey { settings.hotkey.clone() } else { String::new() },
        tray,
        pointer_speed: settings.pointer_speed,
        caption_seconds: settings.caption_seconds,
        annotation_seconds: settings.annotation_seconds,
        visible_in_recordings: settings.visible_in_recordings,
        model: settings.model.clone(),
    }
}

enum Event {
    User(UserEvent),
    /// The number tells events of a replaced process from those of the current one.
    Claude(u64, claude::Event),
    Heard(Heard),
}

#[derive(Clone, Copy, Debug, PartialEq)]
enum State {
    Idle,
    /// The bar is open for typing.
    Typing,
    Busy,
    Stopping(Instant),
}

struct App {
    desk: Desk,
    port: u16,
    token: String,
    events: Sender<Event>,
    state: State,
    session: Option<Session>,
    run: u64,
    /// Conversation id and when it was last used.
    conversation: Option<(String, Instant)>,
    /// The request being worked on, to repeat it when a conversation is gone.
    request: String,
    retried: bool,
    window: String,
    voice: Option<Voice>,
    listening: bool,
    /// The microphone is open without the wake word until then.
    open_until: Option<Instant>,
    /// Claude asked something, so a bare "yes" is an answer and not noise.
    asked: bool,
    spoken: bool,
}

/// Runs a task and returns its result; used by `claudedive run`.
pub struct Outcome {
    pub text: String,
    pub ok: bool,
    pub seconds: f64,
    pub model_seconds: f64,
    pub steps: u32,
}

/// Starts the app and stays until the user quits.
pub fn run() -> Result<()> {
    let settings = Settings::load();
    if !settings_path().exists() {
        settings.save()?;
    }
    let (events, inbox) = mpsc::channel();
    let to_app = events.clone();
    let on_user = move |e| drop(to_app.send(Event::User(e)));
    let (ui, warning) = ui::start(ui_options(&settings, true, true), on_user)?;
    let stopped = Arc::new(AtomicBool::new(false));
    let desk = Desk {
        ui: ui.clone(),
        stopped,
        settings: Arc::new(RwLock::new(settings.clone())),
        changing: Arc::default(),
        alone: None,
    };
    let to_app = events.clone();
    crate::hooks::start(move || drop(to_app.send(Event::User(UserEvent::Stop))));
    let token = host::new_token()?;
    let port = host::listen(token.clone(), host::engine(desk.clone()))?;

    let mut app = App {
        desk,
        port,
        token,
        events,
        state: State::Idle,
        session: None,
        run: 0,
        conversation: None,
        request: String::new(),
        retried: false,
        window: String::new(),
        voice: None,
        listening: settings.always_listen,
        open_until: None,
        asked: false,
        spoken: false,
    };
    app.start_voice(&settings);
    match (warning, claude::find(&settings)) {
        (Some(problem), _) => app.ui().bar(Bar::Failed(problem)),
        (None, None) => {
            app.ui().bar(Bar::Failed("Claude Code was not found. Run claudedive doctor for help.".into()))
        }
        _ => app.ui().bar(Bar::Done(format!(
            "ClaudeDive is ready. Press {} or say \"{}\".",
            settings.hotkey, settings.wake_word
        ))),
    }
    app.main_loop(&inbox);
    Ok(())
}

impl App {
    fn ui(&self) -> &Ui {
        &self.desk.ui
    }

    fn settings(&self) -> Settings {
        self.desk.settings()
    }

    fn main_loop(&mut self, inbox: &Receiver<Event>) {
        loop {
            let wake = match self.state {
                State::Stopping(since) => Some(since + STOP_GRACE),
                _ => None,
            };
            let expiry = self
                .conversation
                .as_ref()
                .filter(|_| self.session.is_some())
                .map(|(_, used)| *used + CONVERSATION);
            let next = [wake, self.open_until, expiry].into_iter().flatten().min();
            let event = match next {
                Some(at) => inbox.recv_timeout(at.saturating_duration_since(Instant::now())),
                None => inbox.recv().map_err(|_| mpsc::RecvTimeoutError::Disconnected),
            };
            match event {
                Ok(Event::User(UserEvent::Quit)) | Err(mpsc::RecvTimeoutError::Disconnected) => {
                    break;
                }
                Ok(event) => self.handle(event),
                Err(mpsc::RecvTimeoutError::Timeout) => {}
            }
            self.deadlines();
        }
        self.desk.stopped.store(true, Relaxed);
        self.end_session();
        self.ui().quit();
    }

    fn deadlines(&mut self) {
        let now = Instant::now();
        if matches!(self.state, State::Stopping(since) if now >= since + STOP_GRACE) {
            self.end_session();
            self.state = State::Idle;
        }
        if self.open_until.is_some_and(|t| now >= t) {
            self.close_microphone();
        }
        // An old conversation only costs memory and makes later tasks slower.
        if self.state == State::Idle
            && self.conversation.as_ref().is_some_and(|(_, used)| now >= *used + CONVERSATION)
        {
            self.end_session();
            self.conversation = None;
        }
    }

    fn handle(&mut self, event: Event) {
        match event {
            Event::User(UserEvent::Hotkey) => self.hotkey(),
            Event::User(UserEvent::Submit(text)) => self.request(&text, false),
            Event::User(UserEvent::Stop) => self.stop(),
            Event::User(UserEvent::Dismissed) => {
                if self.state == State::Busy && self.desk.changing.swap(false, Relaxed) {
                    self.ui().bar(Bar::Working("Working on it".into()));
                }
                if self.state == State::Typing {
                    self.state = State::Idle;
                    self.ui().bar(Bar::Hidden);
                    self.close_microphone();
                }
            }
            Event::User(UserEvent::ToggleListening) => {
                self.listening = !self.listening;
                self.close_microphone();
            }
            Event::User(UserEvent::Model(id)) => self.change_model(&id),
            Event::User(UserEvent::OpenSettings) => drop(window::open(&settings_path().to_string_lossy())),
            Event::User(UserEvent::OpenHistory) => drop(window::open(&data_dir().to_string_lossy())),
            Event::User(UserEvent::Quit) => {}
            Event::Claude(run, event) => {
                if run == self.run {
                    self.claude(event);
                }
            }
            Event::Heard(heard) => self.heard(heard),
        }
    }

    // --------------------------------------------------------------- requests

    fn hotkey(&mut self) {
        match self.state {
            // Once to type a change, twice to stop.
            State::Busy if self.desk.typing() => self.stop(),
            State::Busy => {
                self.desk.changing.store(true, Relaxed);
                self.ui().bar(Bar::Input);
            }
            State::Typing => self.handle(Event::User(UserEvent::Dismissed)),
            State::Idle | State::Stopping(_) => {
                if let Some(voice) = &self.voice {
                    voice.hush();
                }
                self.reload_settings();
                self.window = window::focused().map(|w| w.label()).unwrap_or_default();
                self.state = if matches!(self.state, State::Stopping(_)) {
                    self.finish_stopping()
                } else {
                    State::Typing
                };
                self.ui().bar(Bar::Input);
                self.open_microphone(HOTKEY_LISTEN);
                // Claude Code gets ready while the user is still typing.
                self.ready_session();
            }
        }
    }

    fn finish_stopping(&mut self) -> State {
        self.end_session();
        State::Typing
    }

    fn reload_settings(&self) {
        let fresh = Settings::load();
        *self.desk.settings.write().unwrap_or_else(|e| e.into_inner()) = fresh;
    }

    /// Makes sure a usable Claude Code process is running.
    fn ready_session(&mut self) -> bool {
        if self.session.as_mut().is_some_and(Session::alive) {
            return true;
        }
        self.end_session();
        let resume = self
            .conversation
            .as_ref()
            .filter(|(_, used)| used.elapsed() < CONVERSATION)
            .map(|(id, _)| id.clone());
        self.run += 1;
        let (run, events) = (self.run, self.events.clone());
        let on_event = move |e| drop(events.send(Event::Claude(run, e)));
        match Session::start(&self.settings(), self.port, &self.token, resume.as_deref(), on_event) {
            Ok(session) => {
                self.session = Some(session);
                true
            }
            Err(e) => {
                self.fail(&format!("{e:#}"));
                false
            }
        }
    }

    fn end_session(&mut self) {
        // Events that are still on their way belong to the old process.
        self.run += 1;
        if let Some(session) = self.session.take() {
            session.kill();
        }
    }

    fn change_model(&mut self, id: &str) {
        let mut settings = Settings::load();
        settings.model = id.to_string();
        let saved = settings.save();
        *self.desk.settings.write().unwrap_or_else(|e| e.into_inner()) = settings;
        self.ui().model(id);
        // A running task keeps its model. The next one continues the conversation with the new one.
        if self.state != State::Busy {
            self.end_session();
            if self.state == State::Typing {
                self.ready_session();
            }
        }
        if let Err(e) = saved {
            self.ui().bar(Bar::Failed(format!("The model could not be saved: {e:#}")));
        }
    }

    fn request(&mut self, text: &str, spoken: bool) {
        let text = text.trim();
        if text.is_empty() {
            return;
        }
        if prompt::is_stop(text) {
            return self.stop();
        }
        self.desk.changing.store(false, Relaxed);
        if self.state == State::Busy {
            // Said or typed while Claude works: it changes the running task.
            let message = prompt::task(text, &Context { spoken, ..Context::default() });
            if self.session.as_mut().is_some_and(|s| s.send(&message)) {
                self.ui().bar(Bar::Working(format!("Got it: {}", clip(text, 120))));
            }
            return;
        }
        if matches!(self.state, State::Stopping(_)) {
            self.end_session();
        }
        if spoken && self.state != State::Typing {
            self.reload_settings();
            self.window = window::focused().map(|w| w.label()).unwrap_or_default();
        }
        // A model picked in the settings file counts from the next task on.
        self.spoken = spoken;
        self.retried = false;
        let settings = self.settings();
        self.request = prompt::task(
            text,
            &Context {
                window: self.window.clone(),
                instructions: settings.custom_instructions,
                memory: crate::memory::read(),
                spoken,
            },
        );
        self.begin();
    }

    fn begin(&mut self) {
        self.desk.stopped.store(false, Relaxed);
        self.asked = false;
        self.state = State::Busy;
        self.ui().clear_marks();
        self.ui().bar(Bar::Working("Thinking".into()));
        self.close_microphone();
        if !self.ready_session() {
            return;
        }
        let request = self.request.clone();
        if !self.session.as_mut().is_some_and(|s| s.send(&request)) {
            self.fail("Claude Code ended before the task started. Try again.");
        }
    }

    fn stop(&mut self) {
        self.desk.stopped.store(true, Relaxed);
        self.desk.changing.store(false, Relaxed);
        if let Some(voice) = &self.voice {
            voice.hush();
        }
        self.ui().clear_marks();
        match self.state {
            State::Busy => {
                self.remember_conversation();
                self.ui().bar(Bar::Done("Stopped.".into()));
                if self.session.as_mut().is_some_and(Session::interrupt) {
                    self.state = State::Stopping(Instant::now());
                } else {
                    self.end_session();
                    self.state = State::Idle;
                }
            }
            State::Typing => {
                self.state = State::Idle;
                self.ui().bar(Bar::Hidden);
            }
            State::Idle | State::Stopping(_) => self.ui().bar(Bar::Hidden),
        }
        self.close_microphone();
    }

    fn remember_conversation(&mut self) {
        if let Some(id) = self.session.as_ref().and_then(Session::session_id) {
            self.conversation = Some((id, Instant::now()));
        }
    }

    fn fail(&mut self, text: &str) {
        self.state = State::Idle;
        self.desk.changing.store(false, Relaxed);
        self.ui().bar(Bar::Failed(clip(text, 400)));
        self.close_microphone();
    }

    fn claude(&mut self, event: claude::Event) {
        let stopping = matches!(self.state, State::Stopping(_));
        match event {
            claude::Event::Text(text) if self.state == State::Busy => self.desk.caption(&text),
            claude::Event::Text(_) | claude::Event::Tool(..) | claude::Event::Took(_) => {}
            _ if stopping => self.state = State::Idle,
            claude::Event::Done(text) if self.state == State::Busy => {
                self.remember_conversation();
                if self.desk.changing.swap(false, Relaxed) {
                    // The change comes too late for this task and starts the next one.
                    self.state = State::Typing;
                    return;
                }
                self.state = State::Idle;
                self.finished(&text);
            }
            claude::Event::Failed(text) if self.state == State::Busy => {
                if claude::looks_like_lost_session(&text) && !self.retried {
                    self.retried = true;
                    self.conversation = None;
                    self.end_session();
                    return self.begin();
                }
                self.remember_conversation();
                self.fail(&text);
            }
            claude::Event::Closed(text) => {
                self.session = None;
                if self.state == State::Busy {
                    if claude::looks_like_lost_session(&text) && !self.retried {
                        self.retried = true;
                        self.conversation = None;
                        return self.begin();
                    }
                    self.fail(if text.is_empty() {
                        "Claude Code ended unexpectedly. Try again."
                    } else {
                        &text
                    });
                }
            }
            claude::Event::Done(_) | claude::Event::Failed(_) => {}
        }
    }

    fn finished(&mut self, text: &str) {
        let text = if text.trim().is_empty() { "Done." } else { text.trim() };
        self.asked = prompt::is_question(text);
        self.ui().bar(Bar::Done(clip(text, 600)));
        let settings = self.settings();
        let aloud = match settings.speak_replies.as_str() {
            "always" => true,
            "never" => false,
            _ => self.spoken,
        };
        match &self.voice {
            // Listening goes on when the reply is over, see `Heard::Spoken`.
            Some(voice) if aloud => voice.speak(text),
            _ => self.follow_up(),
        }
    }

    // ------------------------------------------------------------------ voice

    fn start_voice(&mut self, settings: &Settings) {
        let events = self.events.clone();
        self.voice = Some(Voice::start(&settings.wake_word, move |h| drop(events.send(Event::Heard(h)))));
        self.close_microphone();
    }

    /// Listens without the wake word for a while after a spoken task or a question.
    fn follow_up(&mut self) {
        let settings = self.settings();
        if self.state != State::Idle || !self.listening {
            return;
        }
        if self.asked {
            self.open_microphone(ANSWER_WAIT);
        } else if self.spoken && settings.conversation_seconds > 0.0 {
            self.open_microphone(Duration::from_secs_f64(settings.conversation_seconds));
        }
    }

    fn open_microphone(&mut self, time: Duration) {
        if let Some(voice) = &self.voice {
            voice.mode(Mode::Open);
            self.open_until = Some(Instant::now() + time);
        }
    }

    /// Back to the wake word, or off.
    fn close_microphone(&mut self) {
        self.open_until = None;
        let busy = self.state == State::Busy;
        let mode = match () {
            () if !self.listening || (busy && !self.settings().listen_during_tasks) => Mode::Off,
            // Someone who speaks a task can go on talking while it runs.
            () if busy && self.spoken => Mode::Open,
            () => Mode::Wake,
        };
        if let Some(voice) = &self.voice {
            voice.mode(mode);
        }
        self.ui().listening(self.voice.as_ref().map(|_| self.listening));
    }

    fn heard(&mut self, heard: Heard) {
        match heard {
            Heard::Level(level) => self.ui().level(level),
            Heard::Spoken => self.follow_up(),
            Heard::Failed(why) => {
                self.voice = None;
                self.listening = false;
                self.open_until = None;
                self.ui().listening(None);
                // Typing works without it, so this is worth a note and no more.
                eprintln!("Voice is off: {why}");
            }
            Heard::Partial(text) => {
                if self.open_until.is_some() {
                    self.open_until = Some(Instant::now() + Duration::from_secs(8));
                }
                if self.state == State::Idle && !text.is_empty() {
                    self.ui().bar(Bar::Listening(clip(&text, 160)));
                }
            }
            Heard::Said { text, woken } => {
                if woken && text.is_empty() {
                    // Just the name: wait for the request.
                    if self.state == State::Idle {
                        self.ui().bar(Bar::Listening(String::new()));
                        self.ready_session();
                    }
                    self.open_microphone(HOTKEY_LISTEN);
                } else if woken
                    || prompt::is_stop(&text)
                    || !prompt::is_noise(&text)
                    || (self.asked && prompt::is_short_answer(&text))
                {
                    self.request(&text, true);
                } else if self.state == State::Idle {
                    self.ui().bar(Bar::Hidden);
                }
            }
        }
    }
}

/// One task from the command line, with the same pointer, card and checks.
pub fn run_once(task: &str, model: Option<&str>, quiet: bool) -> Result<Outcome> {
    let mut settings = Settings::load();
    if let Some(model) = model {
        settings.model = crate::config::model_id(model);
    }
    let (events, inbox) = mpsc::channel();
    let to_us = events.clone();
    let (ui, _) = ui::start(ui_options(&settings, false, false), move |e| drop(to_us.send(Event::User(e))))?;
    let stopped = Arc::new(AtomicBool::new(false));
    let desk = Desk {
        ui: ui.clone(),
        stopped,
        settings: Arc::new(RwLock::new(settings.clone())),
        changing: Arc::default(),
        alone: None,
    };
    let to_us = events.clone();
    crate::hooks::start(move || drop(to_us.send(Event::User(UserEvent::Stop))));
    let token = host::new_token()?;
    let port = host::listen(token.clone(), host::engine(desk.clone()))?;
    let context = Context {
        window: window::focused().map(|w| w.label()).unwrap_or_default(),
        instructions: settings.custom_instructions.clone(),
        memory: crate::memory::read(),
        spoken: false,
    };
    let start = Instant::now();
    ui.bar(Bar::Working("Thinking".into()));
    let mut session =
        Session::start(&settings, port, &token, None, move |e| drop(events.send(Event::Claude(0, e))))?;
    session.send(&prompt::task(task, &context));
    let mut steps = 0;
    let mut model_seconds = 0.0;
    let (text, ok) = loop {
        match inbox.recv()? {
            Event::Claude(_, claude::Event::Text(text)) => desk.caption(&text),
            Event::Claude(_, claude::Event::Tool(name, arguments)) => {
                steps += 1;
                if !quiet {
                    println!(
                        "{:6.1} s  {name} {}",
                        start.elapsed().as_secs_f64(),
                        clip(&arguments.to_string(), 200)
                    );
                }
            }
            Event::Claude(_, claude::Event::Took(time)) => model_seconds = time,
            Event::Claude(_, claude::Event::Done(text)) => break (text, true),
            Event::Claude(_, claude::Event::Failed(text) | claude::Event::Closed(text)) => {
                break (text, false);
            }
            Event::User(UserEvent::Stop) => {
                desk.stopped.store(true, Relaxed);
                break ("Stopped.".into(), false);
            }
            _ => {}
        }
    };
    let seconds = start.elapsed().as_secs_f64();
    session.kill();
    ui.bar(Bar::Hidden);
    ui.quit();
    Ok(Outcome { text, ok, seconds, model_seconds, steps })
}

/// The tool server for a normal Claude Code session.
pub fn serve_alone() -> Result<()> {
    let settings = Settings::load();
    let stopped = Arc::new(AtomicBool::new(false));
    let last_call = Arc::new(Mutex::new(Instant::now()));
    let on_stop = Arc::clone(&stopped);
    let (ui, _) = ui::start(ui_options(&settings, false, false), move |e| {
        if e == UserEvent::Stop {
            on_stop.store(true, Relaxed);
        }
    })?;
    let on_stop = Arc::clone(&stopped);
    crate::hooks::start(move || on_stop.store(true, Relaxed));
    let desk = Desk {
        ui,
        stopped,
        settings: Arc::new(RwLock::new(settings)),
        changing: Arc::default(),
        alone: Some(last_call),
    };
    let jobs = host::engine(desk.clone());
    let result = host::serve(std::io::stdin().lock(), std::io::stdout().lock(), &jobs);
    desk.ui.quit();
    result
}
