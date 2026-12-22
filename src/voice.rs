//! Listening and speaking with the speech engine that is part of Windows.
//!
//! Works offline: no audio and no text leaves the PC here, nothing is
//! downloaded and no audio is written to disk. Two grammars run side by side:
//! "claude <anything>" and free dictation. The second one is what keeps the
//! first honest: ordinary talk fits it better, so it is not forced into
//! starting with the wake word.

use crate::whisper::{self, Whisper};
use crate::win::Wide;
use anyhow::{Context as _, Result};
use std::sync::mpsc::{self, Receiver, Sender};
use std::time::Duration;
use windows::Win32::Media::Speech::*;
use windows::Win32::System::Com::{
    CLSCTX_ALL, COINIT_MULTITHREADED, CoCreateInstance, CoInitializeEx, CoTaskMemFree,
};
use windows::core::{Interface, PCWSTR, PWSTR};

#[derive(Clone, Debug, PartialEq)]
pub enum Heard {
    /// Someone is saying something for us; the text so far.
    Partial(String),
    /// A finished sentence. `woken`: it began with the wake word, which is removed.
    Said {
        text: String,
        woken: bool,
    },
    Level(f32),
    /// The spoken reply is over.
    Spoken,
    Failed(String),
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Mode {
    /// The microphone is closed.
    Off,
    /// Only what starts with the wake word is passed on.
    Wake,
    /// Everything is passed on.
    Open,
}

enum Order {
    Mode(Mode),
    Speak(String),
    Hush,
}

#[derive(Clone)]
pub struct Voice(Sender<Order>);

impl Voice {
    pub fn start(wake_word: &str, on: impl Fn(Heard) + Send + 'static) -> Voice {
        let (orders, inbox) = mpsc::channel();
        let wake = wake_word.trim().to_lowercase();
        std::thread::Builder::new()
            .name("voice".into())
            .spawn(move || {
                if let Err(e) = run(&wake, &inbox, &on) {
                    on(Heard::Failed(format!("{e:#}")));
                }
            })
            .ok();
        Voice(orders)
    }

    pub fn mode(&self, mode: Mode) {
        let _ = self.0.send(Order::Mode(mode));
    }

    pub fn speak(&self, text: &str) {
        let _ = self.0.send(Order::Speak(for_speaking(text)));
    }

    pub fn hush(&self) {
        let _ = self.0.send(Order::Hush);
    }
}

/// Markdown and addresses are not nice to listen to.
fn for_speaking(text: &str) -> String {
    let words: Vec<&str> = text
        .split_whitespace()
        .map(|w| if w.starts_with("http://") || w.starts_with("https://") { "the link" } else { w })
        .collect();
    words.join(" ").replace(['*', '`', '#', '_'], "")
}

/// Removes the wake word, with a greeting in front, from free dictation.
/// The engine likes to write the name in other ways.
pub fn after_wake_word(text: &str, wake: &str) -> Option<String> {
    let mut rest = text.trim();
    loop {
        let word: &str = rest.split(|c: char| !c.is_alphanumeric() && c != '\'').next().unwrap_or("");
        let low = word.to_lowercase();
        let after = rest[word.len()..].trim_start_matches(|c: char| !c.is_alphanumeric());
        let known = low == wake
            || (wake == "claude"
                && matches!(low.as_str(), "claud" | "clawed" | "clode" | "klaus" | "claudia"));
        if known && !low.is_empty() {
            return Some(after.to_string());
        }
        if !matches!(low.as_str(), "hey" | "hi" | "ok" | "okay" | "hello") || after.is_empty() {
            return None;
        }
        rest = after;
    }
}

pub struct Listener {
    recognizer: ISpRecognizer,
    context: ISpRecoContext,
    _grammars: (ISpRecoGrammar, ISpRecoGrammar),
    wake: String,
    /// Writes the final text when it is installed.
    whisper: Option<Whisper>,
}

const WAKE_GRAMMAR: u64 = 1;
const DICTATION_GRAMMAR: u64 = 2;
const OTHER_RULE: u32 = 3;

fn interest(events: &[SPEVENTENUM]) -> u64 {
    // SAPI wants two fixed check bits in every mask.
    events.iter().fold(1 << 30 | 1 << 33, |mask, e| mask | 1 << e.0)
}

fn take(text: PWSTR) -> String {
    if text.is_null() {
        return String::new();
    }
    unsafe {
        let out = String::from_utf16_lossy(text.as_wide());
        CoTaskMemFree(Some(text.0.cast()));
        out
    }
}

fn microphone() -> Result<ISpObjectToken> {
    unsafe {
        let category: ISpObjectTokenCategory = CoCreateInstance(&SpObjectTokenCategory, None, CLSCTX_ALL)?;
        category.SetId(SPCAT_AUDIOIN, false)?;
        let id = category.GetDefaultTokenId().context("no microphone was found")?;
        let token: ISpObjectToken = CoCreateInstance(&SpObjectToken, None, CLSCTX_ALL)?;
        let result = token.SetId(PCWSTR::null(), PCWSTR(id.0), false);
        CoTaskMemFree(Some(id.0.cast()));
        result.context("the microphone cannot be used")?;
        Ok(token)
    }
}

impl Listener {
    /// `input`: a wave file for tests, or the default microphone.
    pub fn new(wake: &str, input: Option<&std::path::Path>) -> Result<Listener> {
        unsafe {
            let _ = CoInitializeEx(None, COINIT_MULTITHREADED);
            let recognizer: ISpRecognizer = CoCreateInstance(&SpInprocRecognizer, None, CLSCTX_ALL)
                .context("Windows speech recognition is not installed")?;
            match input {
                Some(path) => {
                    let stream: ISpStream = CoCreateInstance(&SpStream, None, CLSCTX_ALL)?;
                    stream.BindToFile(
                        Wide::new(&path.to_string_lossy()).ptr(),
                        SPFM_OPEN_READONLY,
                        None,
                        None,
                        0,
                    )?;
                    recognizer.SetInput(&stream, true)?;
                }
                None => recognizer.SetInput(&microphone()?, true)?,
            }
            let context = recognizer.CreateRecoContext().context("no speech recogniser for this language")?;
            context.SetNotifyWin32Event()?;
            let mask = interest(&[
                SPEI_RECOGNITION,
                SPEI_HYPOTHESIS,
                SPEI_FALSE_RECOGNITION,
                SPEI_SR_AUDIO_LEVEL,
                SPEI_END_SR_STREAM,
            ]);
            context.SetInterest(mask, mask)?;

            let command = context.CreateGrammar(WAKE_GRAMMAR)?;
            let mut start = SPSTATEHANDLE::default();
            let attributes = (SPRAF_TopLevel.0 | SPRAF_Active.0) as u32;
            command.GetRule(Wide::new("wake").ptr(), 1, attributes, true, &mut start)?;
            let mut after = SPSTATEHANDLE::default();
            command.CreateNewState(start, &mut after)?;
            for phrase in [wake.to_string(), format!("hey {wake}"), format!("okay {wake}")] {
                let (phrase, space) = (Wide::new(&phrase), Wide::new(" "));
                command.AddWordTransition(
                    start,
                    after,
                    phrase.ptr(),
                    space.ptr(),
                    SPWT_LEXICAL,
                    1.0,
                    std::ptr::null(),
                )?;
            }
            // One dictation step is one word, so words loop until the sentence ends.
            let end = SPSTATEHANDLE::default();
            let mut words = SPSTATEHANDLE::default();
            command.CreateNewState(start, &mut words)?;
            let none = std::ptr::null();
            command.AddRuleTransition(after, words, dictation_rule(), 1.0, none)?;
            command.AddRuleTransition(words, words, dictation_rule(), 1.0, none)?;
            command.AddWordTransition(words, end, PCWSTR::null(), PCWSTR::null(), SPWT_LEXICAL, 1.0, none)?;
            // The name alone is a rule of its own. As a shortcut inside the
            // first rule it won against whole sentences.
            let mut alone = SPSTATEHANDLE::default();
            command.GetRule(Wide::new("name").ptr(), 2, attributes, true, &mut alone)?;
            command.AddWordTransition(
                alone,
                end,
                Wide::new(wake).ptr(),
                Wide::new(" ").ptr(),
                SPWT_LEXICAL,
                1.0,
                std::ptr::null(),
            )?;
            // Any other sentence. It competes with the wake word on equal terms,
            // so "cloud storage is full" does not have to start with "Claude".
            let mut other = SPSTATEHANDLE::default();
            command.GetRule(Wide::new("other").ptr(), OTHER_RULE, attributes, true, &mut other)?;
            let mut rest = SPSTATEHANDLE::default();
            command.CreateNewState(other, &mut rest)?;
            command.AddRuleTransition(other, rest, dictation_rule(), 1.0, none)?;
            command.AddRuleTransition(rest, rest, dictation_rule(), 1.0, none)?;
            // The word that sounds most like the name.
            let (cloud, space) = (Wide::new("cloud"), Wide::new(" "));
            command.AddWordTransition(other, rest, cloud.ptr(), space.ptr(), SPWT_LEXICAL, 1.0, none)?;
            command.AddWordTransition(rest, end, PCWSTR::null(), PCWSTR::null(), SPWT_LEXICAL, 1.0, none)?;
            command.Commit(0)?;
            command.SetRuleState(PCWSTR::null(), std::ptr::null_mut(), SPRS_ACTIVE)?;

            let dictation = context.CreateGrammar(DICTATION_GRAMMAR)?;
            dictation.LoadDictation(PCWSTR::null(), SPLO_STATIC).context("dictation is not available")?;
            Ok(Listener {
                recognizer,
                context,
                _grammars: (command, dictation),
                wake: wake.into(),
                whisper: None,
            })
        }
    }

    /// From now on Whisper gets the last word.
    fn use_whisper(&mut self, whisper: Whisper) {
        // Keeps the sound of each sentence in memory until it has been written down.
        if unsafe { self.context.SetAudioOptions(SPAO_RETAIN_AUDIO, std::ptr::null(), std::ptr::null()) }
            .is_ok()
        {
            self.whisper = Some(whisper);
        }
    }

    /// What Whisper makes of the sentence; `None` when it is not there or fails.
    fn second_opinion(&self, result: &ISpRecoResult) -> Option<String> {
        let whisper = self.whisper.as_ref()?;
        let wav = recording(result).ok()?;
        let name = capitalised(&self.wake);
        whisper.transcribe(&wav, &format!("{name}, open my downloads. Hey {name}, stop.")).ok()
    }

    fn active(&self, on: bool) {
        // Purging also drops what was heard while ClaudeDive itself was speaking.
        let state = if on { SPRST_ACTIVE } else { SPRST_INACTIVE_WITH_PURGE };
        let _ = unsafe { self.recognizer.SetRecoState(state) };
    }

    /// Waits up to `limit` and hands over what was heard. False at the end of a file.
    fn listen(&self, limit: Duration, open: bool, on: &dyn Fn(Heard)) -> bool {
        let _ = unsafe { self.context.WaitForNotifyEvent(limit.as_millis() as u32) };
        loop {
            let mut event = SPEVENT::default();
            let mut got = 0;
            if unsafe { self.context.GetEvents(1, &mut event, &mut got) }.is_err() || got == 0 {
                return true;
            }
            let kind = SPEVENTENUM(event._bitfield & 0xFFFF);
            if kind == SPEI_SR_AUDIO_LEVEL {
                on(Heard::Level(event.wParam.0 as f32 / 100.0));
            } else if kind == SPEI_END_SR_STREAM {
                return false;
            } else if matches!(kind, SPEI_RECOGNITION | SPEI_HYPOTHESIS | SPEI_FALSE_RECOGNITION)
                && event.lParam.0 != 0
            {
                // The event owns a reference to the result, which we take over.
                let result = unsafe { ISpRecoResult::from_raw(event.lParam.0 as *mut _) };
                if kind != SPEI_FALSE_RECOGNITION {
                    self.report(&result, kind == SPEI_RECOGNITION, open, on);
                }
            }
        }
    }

    fn report(&self, result: &ISpRecoResult, finished: bool, open: bool, on: &dyn Fn(Heard)) {
        let mut text = PWSTR::null();
        let read = unsafe { result.GetText(u32::MAX, u32::MAX, true, &mut text, None) };
        let text = take(text).trim().to_string();
        if read.is_err() || text.is_empty() {
            return;
        }
        let (rule, confidence) = unsafe {
            match result.GetPhrase() {
                Ok(phrase) if !phrase.is_null() => {
                    let facts = ((*phrase).Base.Rule.ulId, (*phrase).Base.Rule.Confidence);
                    CoTaskMemFree(Some(phrase.cast()));
                    facts
                }
                _ => (OTHER_RULE, 0),
            }
        };
        let after = after_wake_word(&text, &self.wake);
        // Low confidence in the wake word means it was probably something else.
        let woken = after.is_some() && !(rule != OTHER_RULE && finished && confidence < 0);
        if !woken && !open {
            return;
        }
        let mut text = if woken { after.unwrap_or_default() } else { text };
        let mut woken = woken;
        if finished && let Some(better) = self.second_opinion(result) {
            match after_wake_word(&better, &self.wake) {
                Some(rest) => (text, woken) = (rest, true),
                // Two listeners have to agree on the name, or it was not for us.
                None if woken && !open => return,
                None if better.is_empty() => return,
                None => (text, woken) = (better, false),
            }
        }
        on(if finished { Heard::Said { text, woken } } else { Heard::Partial(text) });
    }
}

fn capitalised(word: &str) -> String {
    let mut chars = word.chars();
    chars.next().map(|c| c.to_uppercase().chain(chars).collect()).unwrap_or_default()
}

/// The sound of a sentence as a wave file in memory.
fn recording(result: &ISpRecoResult) -> Result<Vec<u8>> {
    unsafe {
        let stream = result.GetAudio(0, 0)?;
        let mut id = windows::core::GUID::zeroed();
        let format = stream.GetFormat(&raw mut id)?;
        if format.is_null() {
            anyhow::bail!("the recording has no format");
        }
        let (channels, rate, bits) =
            ((*format).nChannels, (*format).nSamplesPerSec, (*format).wBitsPerSample);
        CoTaskMemFree(Some(format.cast()));
        if bits != 16 {
            anyhow::bail!("{bits} bit sound is not supported");
        }
        let mut samples = Vec::new();
        let mut part = vec![0u8; 64 * 1024];
        loop {
            let mut got = 0;
            let _ = stream.Read(part.as_mut_ptr().cast(), part.len() as u32, Some(&mut got));
            // Half a minute is far more than one request.
            if got == 0 || samples.len() > 30 * 2 * 48_000 {
                break;
            }
            samples.extend_from_slice(&part[..got as usize]);
        }
        // Silence around the words helps Whisper with short sentences.
        let quiet = vec![0u8; rate as usize * usize::from(channels) * 2 / 4];
        Ok(whisper::wave(&[&quiet[..], &samples, &quiet].concat(), channels, rate))
    }
}

/// `SPRULETRANS_DICTATION` from sapi.h: the built-in rule "any words".
fn dictation_rule() -> SPSTATEHANDLE {
    SPSTATEHANDLE(-3_isize as *mut _)
}

pub struct Speaker(ISpVoice);

impl Speaker {
    pub fn new() -> Result<Speaker> {
        unsafe {
            let _ = CoInitializeEx(None, COINIT_MULTITHREADED);
            Ok(Speaker(CoCreateInstance(&SpVoice, None, CLSCTX_ALL).context("no voice is installed")?))
        }
    }

    fn speak(&self, text: &str) -> Result<()> {
        let flags = (SPF_ASYNC.0 | SPF_IS_NOT_XML.0 | SPF_PURGEBEFORESPEAK.0) as u32;
        Ok(unsafe { self.0.Speak(Wide::new(text).ptr(), flags, None) }?)
    }

    fn done(&self) -> bool {
        // S_FALSE, still speaking, is not an error, so ask for the state instead.
        let mut status = SPVOICESTATUS::default();
        unsafe { self.0.GetStatus(&mut status, std::ptr::null_mut()) }.is_err()
            || status.dwRunningState & 2 == 0
    }

    fn hush(&self) {
        let flags = (SPF_ASYNC.0 | SPF_PURGEBEFORESPEAK.0) as u32;
        let _ = unsafe { self.0.Speak(PCWSTR::null(), flags, None) };
    }
}

fn run(wake: &str, inbox: &Receiver<Order>, on: &dyn Fn(Heard)) -> Result<()> {
    let mut mode = Mode::Off;
    let mut listener: Option<Listener> = None;
    let mut speaker: Option<Speaker> = None;
    let mut speaking = false;
    loop {
        // With the microphone closed and nothing to say this thread sleeps.
        let order = if mode == Mode::Off && !speaking {
            inbox.recv().ok()
        } else {
            match inbox.try_recv() {
                Ok(order) => Some(order),
                Err(mpsc::TryRecvError::Empty) => None,
                Err(mpsc::TryRecvError::Disconnected) => return Ok(()),
            }
        };
        match order {
            Some(Order::Mode(new)) => {
                mode = new;
                if mode == Mode::Off {
                    // Dropping it releases the microphone.
                    listener = None;
                } else if listener.is_none() {
                    match Listener::new(wake, None) {
                        Ok(mut new) => {
                            if whisper::installed()
                                && let Ok(whisper) = Whisper::start()
                            {
                                new.use_whisper(whisper);
                            }
                            new.active(!speaking);
                            listener = Some(new);
                        }
                        Err(e) => {
                            mode = Mode::Off;
                            on(Heard::Failed(format!("{e:#}")));
                        }
                    }
                }
            }
            Some(Order::Speak(text)) => {
                if speaker.is_none() {
                    speaker = Speaker::new().ok();
                }
                speaking = speaker.as_ref().is_some_and(|s| s.speak(&text).is_ok());
                match (&listener, speaking) {
                    // It would hear itself.
                    (Some(l), true) => l.active(false),
                    (_, false) => on(Heard::Spoken),
                    _ => {}
                }
                if speaking {
                    // The state only turns to "speaking" a moment later.
                    std::thread::sleep(Duration::from_millis(120));
                }
            }
            Some(Order::Hush) => {
                if let Some(s) = &speaker {
                    s.hush();
                }
            }
            None if mode == Mode::Off && !speaking => return Ok(()),
            None => {}
        }
        if speaking {
            std::thread::sleep(Duration::from_millis(40));
            if speaker.as_ref().is_none_or(Speaker::done) {
                speaking = false;
                if let Some(l) = &listener {
                    l.active(true);
                }
                on(Heard::Spoken);
            }
        } else if let Some(l) = &listener {
            l.listen(Duration::from_millis(80), mode == Mode::Open, on);
        }
    }
}

/// What `doctor` and the tests use to see whether speech works here at all.
pub fn available() -> Result<()> {
    unsafe {
        let _ = CoInitializeEx(None, COINIT_MULTITHREADED);
        let recognizer: ISpRecognizer = CoCreateInstance(&SpInprocRecognizer, None, CLSCTX_ALL)?;
        recognizer.CreateRecoContext().context("no speech recogniser for this language")?;
    }
    microphone().map(|_| ())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::RefCell;

    #[test]
    fn the_wake_word_has_to_come_first() {
        let after = |t| after_wake_word(t, "claude");
        assert_eq!(after("Claude, open my downloads").as_deref(), Some("open my downloads"));
        assert_eq!(after("hey Claude what's on my screen").as_deref(), Some("what's on my screen"));
        assert_eq!(after("Clawed").as_deref(), Some(""));
        assert_eq!(after("I asked Claude about it"), None);
        assert_eq!(after("hey"), None);
        assert_eq!(after("the cloud is down"), None);
        assert_eq!(after(""), None);
        assert_eq!(after_wake_word("Jarvis stop", "jarvis").as_deref(), Some("stop"));
    }

    #[test]
    fn replies_are_cleaned_for_speaking() {
        assert_eq!(for_speaking("**Done.** See https://x.y/z `now`"), "Done. See the link now");
    }

    /// Lets a Windows voice say something and listens to the recording. No
    /// loudspeaker and no microphone involved.
    fn listen_to(spoken: &str, open: bool) -> Option<Vec<Heard>> {
        listen_to_voice(spoken, open, 0)
    }

    fn listen_to_voice(spoken: &str, open: bool, rate: i32) -> Option<Vec<Heard>> {
        let path = std::env::temp_dir().join(format!(
            "claudedive-voice-{}-{}-{open}-{rate}.wav",
            std::process::id(),
            spoken.len()
        ));
        unsafe {
            let _ = CoInitializeEx(None, COINIT_MULTITHREADED);
            let voice: ISpVoice = CoCreateInstance(&SpVoice, None, CLSCTX_ALL).ok()?;
            let stream: ISpStream = CoCreateInstance(&SpStream, None, CLSCTX_ALL).ok()?;
            let format = windows::Win32::Media::Audio::WAVEFORMATEX {
                wFormatTag: 1,
                nChannels: 1,
                nSamplesPerSec: 16000,
                nAvgBytesPerSec: 32000,
                nBlockAlign: 2,
                wBitsPerSample: 16,
                cbSize: 0,
            };
            // SPDFID_WaveFormatEx
            let id = windows::core::GUID::from_u128(0xc31adbae_527f_4ff5_a230_f62bb61ff70c);
            let name = Wide::new(&path.to_string_lossy());
            stream.BindToFile(name.ptr(), SPFM_CREATE_ALWAYS, Some(&id), Some(&format), 0).ok()?;
            voice.SetOutput(&stream, false).ok()?;
            voice.SetRate(rate).ok()?;
            voice.Speak(Wide::new(spoken).ptr(), 0, None).ok()?;
            stream.Close().ok()?;
        }
        let heard = RefCell::new(Vec::new());
        let result = Listener::new("claude", Some(&path));
        if let Ok(mut listener) = result {
            if std::env::var_os("CLAUDEDIVE_TEST_WHISPER").is_some() {
                listener.use_whisper(Whisper::start().expect("Whisper was asked for"));
            }
            let start = std::time::Instant::now();
            while start.elapsed() < Duration::from_secs(20)
                && listener.listen(Duration::from_millis(100), open, &|h| heard.borrow_mut().push(h))
            {
            }
        } else {
            let _ = std::fs::remove_file(&path);
            return None;
        }
        let _ = std::fs::remove_file(&path);
        Some(heard.into_inner())
    }

    fn said(heard: &[Heard]) -> Vec<(String, bool)> {
        heard
            .iter()
            .filter_map(|h| match h {
                Heard::Said { text, woken } => Some((text.to_lowercase(), *woken)),
                _ => None,
            })
            .collect()
    }

    /// Prints what is understood: `cargo test understands -- --ignored --nocapture`.
    #[test]
    #[ignore = "a report, not a check"]
    fn understands() {
        for spoken in [
            "Claude, open my downloads folder.",
            "Claude open the settings.",
            "Hey Claude, what is on my screen?",
            "Claude, close all the browser windows please.",
            "Claude, stop.",
            "Claude.",
            "Claude, make a new folder on the desktop called holiday pictures.",
            "Claude, turn on dark mode.",
            "Claude, find the invoice from last week and open it.",
            "Claude, search the web for train times to Vienna.",
        ] {
            println!("{spoken}");
            for rate in [-3, 0, 4] {
                println!("    speed {rate}: {:?}", listen_to_voice(spoken, false, rate).map(|h| said(&h)));
            }
        }
        for spoken in [
            "Cloud storage is getting full.",
            "I asked Claude about it yesterday.",
            "The clock is wrong again.",
            "Close the door please.",
            "That was loud.",
            "Clothes are on sale.",
            "He said Claude is great.",
            "What time is dinner tonight?",
            "Okay, let us call it a day.",
        ] {
            println!("(not for us) {spoken}\n    {:?}", listen_to(spoken, false).map(|h| said(&h)));
        }
    }

    #[test]
    fn hears_a_request_after_the_wake_word() {
        // Machines without a speech engine, such as build servers, skip this.
        let Some(heard) = listen_to("Claude, open my downloads folder.", false) else {
            return;
        };
        let said = said(&heard);
        assert!(said.iter().any(|(t, woken)| *woken && t.contains("downloads")), "{heard:?}");
    }

    #[test]
    fn ordinary_talk_is_not_passed_on() {
        let Some(heard) = listen_to("We went to the market and bought some apples yesterday.", false) else {
            return;
        };
        assert_eq!(said(&heard), [], "{heard:?}");
    }

    #[test]
    fn hears_free_speech_when_open() {
        let Some(heard) = listen_to("Please open the calculator.", true) else {
            return;
        };
        assert!(said(&heard).iter().any(|(t, _)| t.contains("calculator")), "{heard:?}");
    }
}
