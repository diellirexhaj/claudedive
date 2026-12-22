//! The real controls of a window, through Windows UI Automation.
//!
//! A whole window is read with one cached request instead of one call per
//! property, and controls are pressed through their own patterns, so the mouse
//! does not have to move and a shifted layout does not matter.

use super::screen::Rect;
use super::window::class_name;
use anyhow::{Context as _, Result, bail};
use windows::Win32::Foundation::{HWND, LPARAM, POINT, WPARAM};
use windows::Win32::System::Com::{
    CLSCTX_INPROC_SERVER, COINIT_MULTITHREADED, CoCreateInstance, CoInitializeEx,
};
use windows::Win32::System::Variant::VARIANT;
use windows::Win32::UI::Accessibility::*;
use windows::Win32::UI::WindowsAndMessaging::{
    CBN_SELCHANGE, GWL_STYLE, GetDlgCtrlID, GetParent, GetWindowLongW, LBN_SELCHANGE, LBS_NOTIFY,
    SendNotifyMessageW, WM_COMMAND,
};
use windows::core::{BSTR, Interface};

/// Listing more would only bury the useful ones.
pub const MAX_ELEMENTS: usize = 400;

const ROLES: [(UIA_CONTROLTYPE_ID, &str); 17] = [
    (UIA_ButtonControlTypeId, "button"),
    (UIA_SplitButtonControlTypeId, "split button"),
    (UIA_EditControlTypeId, "field"),
    (UIA_DocumentControlTypeId, "document"),
    (UIA_ComboBoxControlTypeId, "dropdown"),
    (UIA_CheckBoxControlTypeId, "checkbox"),
    (UIA_RadioButtonControlTypeId, "radio"),
    (UIA_HyperlinkControlTypeId, "link"),
    (UIA_MenuItemControlTypeId, "menu item"),
    (UIA_TabItemControlTypeId, "tab"),
    (UIA_ListItemControlTypeId, "item"),
    (UIA_DataItemControlTypeId, "row"),
    (UIA_TreeItemControlTypeId, "tree item"),
    (UIA_HeaderItemControlTypeId, "header"),
    (UIA_SliderControlTypeId, "slider"),
    (UIA_SpinnerControlTypeId, "spinner"),
    (UIA_TextControlTypeId, "text"),
];

fn role_name(id: UIA_CONTROLTYPE_ID) -> &'static str {
    ROLES.iter().find(|(known, _)| *known == id).map_or("", |(_, name)| name)
}

#[derive(Clone)]
pub struct Element {
    raw: IUIAutomationElement,
    pub role: &'static str,
    pub name: String,
    pub value: String,
    pub state: &'static str,
    pub enabled: bool,
    pub password: bool,
}

impl Element {
    pub fn line(&self) -> String {
        let mut line = format!("{} \"{}\"", self.role, crate::safety::clip(&self.name, 80));
        if self.password {
            line += " (password, the user has to fill it in)";
        } else if !self.value.is_empty() && self.value != self.name {
            line += &format!(" = \"{}\"", crate::safety::clip(&self.value, 80));
        }
        if !self.state.is_empty() {
            line += &format!(" ({})", self.state);
        }
        if !self.enabled {
            line += " (disabled)";
        }
        line
    }
}

/// What is under the pointer or has the keyboard focus.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Info {
    pub role: String,
    pub name: String,
    pub password: bool,
}

pub struct Uia {
    automation: IUIAutomation,
    cache: IUIAutomationCacheRequest,
    controls: IUIAutomationCondition,
    controls_and_text: IUIAutomationCondition,
}

/// How a control was pressed.
#[derive(Debug, PartialEq, Eq)]
pub enum Pressed {
    Directly,
    /// The control offers no way to press it; use the mouse.
    NeedsMouse,
}

impl Uia {
    /// Must be created and used on one thread.
    pub fn new() -> Result<Uia> {
        unsafe {
            // Fails harmlessly when the thread is already set up.
            let _ = CoInitializeEx(None, COINIT_MULTITHREADED);
            let automation: IUIAutomation = CoCreateInstance(&CUIAutomation8, None, CLSCTX_INPROC_SERVER)
                .context("Windows UI Automation is not available")?;
            // An app that hangs must not hang us for the default 20 seconds.
            if let Ok(v2) = automation.cast::<IUIAutomation2>() {
                let _ = v2.SetConnectionTimeout(2000);
                let _ = v2.SetTransactionTimeout(4000);
            }
            let cache = automation.CreateCacheRequest()?;
            for property in [
                UIA_NamePropertyId,
                UIA_ControlTypePropertyId,
                UIA_BoundingRectanglePropertyId,
                UIA_IsEnabledPropertyId,
                UIA_IsOffscreenPropertyId,
                UIA_IsPasswordPropertyId,
                UIA_ValueValuePropertyId,
                UIA_ToggleToggleStatePropertyId,
                UIA_SelectionItemIsSelectedPropertyId,
                UIA_ExpandCollapseExpandCollapseStatePropertyId,
                UIA_IsTogglePatternAvailablePropertyId,
                UIA_IsSelectionItemPatternAvailablePropertyId,
                UIA_IsExpandCollapsePatternAvailablePropertyId,
            ] {
                cache.AddProperty(property)?;
            }
            let visible =
                automation.CreatePropertyCondition(UIA_IsOffscreenPropertyId, &VARIANT::from(false))?;
            let build = |roles: &[(UIA_CONTROLTYPE_ID, &str)]| -> Result<IUIAutomationCondition> {
                let mut any: Option<IUIAutomationCondition> = None;
                for (id, _) in roles {
                    let one = automation
                        .CreatePropertyCondition(UIA_ControlTypePropertyId, &VARIANT::from(id.0))?;
                    any = Some(match any {
                        Some(previous) => automation.CreateOrCondition(&previous, &one)?,
                        None => one,
                    });
                }
                let any = any.context("no control types")?;
                Ok(automation.CreateAndCondition(&visible, &any)?)
            };
            let controls = build(&ROLES[..ROLES.len() - 1])?;
            let controls_and_text = build(&ROLES)?;
            Ok(Uia { automation, cache, controls, controls_and_text })
        }
    }

    /// Controls of one window that are on the screen now, in reading order of the app.
    pub fn read(&self, hwnd: HWND, with_text: bool) -> Result<Vec<Element>> {
        let condition = if with_text { &self.controls_and_text } else { &self.controls };
        unsafe {
            let root = self.automation.ElementFromHandle(hwnd).context("the window does not answer")?;
            let found = root
                .FindAllBuildCache(TreeScope_Descendants, condition, &self.cache)
                .context("the window did not list its controls in time")?;
            let count = found.Length()?;
            let mut out = Vec::new();
            for i in 0..count {
                if out.len() >= MAX_ELEMENTS {
                    break;
                }
                let Some(element) = found.GetElement(i).ok().and_then(from_cache) else {
                    continue;
                };
                // A nameless button says nothing, but an empty field is useful.
                if !element.name.is_empty() || matches!(element.role, "field" | "dropdown" | "document") {
                    out.push(element);
                }
            }
            Ok(out)
        }
    }

    pub fn at(&self, x: i32, y: i32) -> Option<Info> {
        let element = unsafe { self.automation.ElementFromPoint(POINT { x, y }) }.ok()?;
        self.info(element)
    }

    pub fn focused(&self) -> Option<Info> {
        let element = unsafe { self.automation.GetFocusedElement() }.ok()?;
        self.info(element)
    }

    /// Describes an element. The deepest element at a point is often just the
    /// text inside a button, so this looks a few levels up for the control.
    fn info(&self, element: IUIAutomationElement) -> Option<Info> {
        unsafe {
            let walker = self.automation.ControlViewWalker().ok()?;
            let mut current = element;
            let mut first = None;
            for _ in 0..4 {
                let info = Info {
                    role: role_name(current.CurrentControlType().ok()?).to_string(),
                    name: current.CurrentName().map(|n| utf8(&n)).unwrap_or_default(),
                    password: current.CurrentIsPassword().is_ok_and(|b| b.as_bool()),
                };
                if info.password || !matches!(info.role.as_str(), "" | "text") {
                    return Some(info);
                }
                first.get_or_insert(info);
                match walker.GetParentElement(&current) {
                    Ok(parent) => current = parent,
                    Err(_) => break,
                }
            }
            first
        }
    }

    /// Presses a control the way a click would, without the mouse.
    pub fn press(&self, element: &Element) -> Result<Pressed> {
        let raw = &element.raw;
        // Also tells us whether the control still exists.
        let enabled =
            unsafe { raw.CurrentIsEnabled() }.context("this control is gone; read the window again")?;
        if !enabled.as_bool() {
            bail!("{} \"{}\" is disabled", element.role, element.name);
        }
        let selects = matches!(element.role, "item" | "row" | "tree item" | "tab" | "radio");
        // For a list entry "invoke" means open, which is a double-click.
        if selects
            && let Some(p) = pattern::<IUIAutomationSelectionItemPattern>(raw, UIA_SelectionItemPatternId)
        {
            let control = self.classic_control(raw);
            if let Some((_, class)) = &control
                && !class.contains("listbox")
            {
                // Tabs would look switched, but the program would not be told and
                // keep its old page. In the list of a dropdown a click also closes it.
                return Ok(Pressed::NeedsMouse);
            }
            let pressed = done(unsafe { p.Select() })?;
            if let Some((list, _)) = control {
                tell_about_pick(list);
            }
            return Ok(pressed);
        }
        if element.role == "checkbox"
            && let Some(p) = pattern::<IUIAutomationTogglePattern>(raw, UIA_TogglePatternId)
        {
            return done(unsafe { p.Toggle() });
        }
        if matches!(element.role, "field" | "document") {
            return Ok(Pressed::NeedsMouse);
        }
        if let Some(p) = pattern::<IUIAutomationInvokePattern>(raw, UIA_InvokePatternId) {
            return done(unsafe { p.Invoke() });
        }
        if let Some(p) = pattern::<IUIAutomationExpandCollapsePattern>(raw, UIA_ExpandCollapsePatternId) {
            let open =
                unsafe { p.CurrentExpandCollapseState() }.is_ok_and(|s| s == ExpandCollapseState_Expanded);
            return done(unsafe { if open { p.Collapse() } else { p.Expand() } });
        }
        if let Some(p) = pattern::<IUIAutomationTogglePattern>(raw, UIA_TogglePatternId) {
            return done(unsafe { p.Toggle() });
        }
        Ok(Pressed::NeedsMouse)
    }

    /// Opens a list entry (what a double-click does), if it offers that.
    pub fn open(&self, element: &Element) -> Result<Pressed> {
        match pattern::<IUIAutomationInvokePattern>(&element.raw, UIA_InvokePatternId) {
            Some(p) => done(unsafe { p.Invoke() }),
            None => Ok(Pressed::NeedsMouse),
        }
    }

    /// Picks an entry of a dropdown or list by its name, so that no look at the
    /// opened list is needed in between. Returns the full name of the entry.
    /// `around` is the window and its popups: many programs do not keep the
    /// opened list inside the control. Only entries that are new there count,
    /// so an entry with the same name in another list is not picked. `click` is
    /// for old dropdowns that can only be opened with the mouse.
    pub fn choose(
        &self,
        element: &Element,
        wanted: &str,
        around: impl Fn() -> Vec<HWND>,
        click: impl Fn((i32, i32)) -> Result<()>,
    ) -> Result<String> {
        let raw = &element.raw;
        let expand = pattern::<IUIAutomationExpandCollapsePattern>(raw, UIA_ExpandCollapsePatternId);
        let elsewhere = || -> Vec<(String, IUIAutomationElement)> {
            around()
                .into_iter()
                .filter_map(|hwnd| unsafe { self.automation.ElementFromHandle(hwnd) }.ok())
                .flat_map(|root| self.entries(&root).unwrap_or_default())
                .collect()
        };
        let gone = "this control is gone; read the window again";
        let look_around = element.role == "dropdown" && self.entries(raw).context(gone)?.is_empty();
        let by_mouse = look_around && expand.is_none();
        // The arrow is at the right end; the middle may be a text field.
        let press_arrow = || -> Result<()> {
            let area = self.place(element)?;
            click((area.left + area.width - (area.width / 4).min(10), area.center().1))
        };
        let before: Vec<_> = if look_around { elsewhere().iter().map(spot).collect() } else { Vec::new() };
        if let Some(p) = &expand {
            let _ = unsafe { p.Expand() };
        } else if by_mouse {
            press_arrow()?;
        }
        let start = std::time::Instant::now();
        let mut changed = None;
        let result = loop {
            let mut entries = self.entries(raw).context(gone)?;
            if look_around && entries.is_empty() {
                // Closed lists are often there all the time, only hidden.
                let opened = elsewhere().into_iter().find(|e| !before.contains(&spot(e)) && !spot(e).2);
                if let Some((_, entry)) = opened {
                    let list = unsafe { self.automation.ControlViewWalker()?.GetParentElement(&entry)? };
                    // All of it, also what one would have to scroll to.
                    entries = self.entries(&list)?;
                }
            }
            let names: Vec<&str> = entries.iter().map(|(name, _)| name.as_str()).collect();
            if let Some(i) = best_match(&names, wanted) {
                let (name, entry) = &entries[i];
                if by_mouse {
                    if let Some(p) = pattern::<IUIAutomationScrollItemPattern>(entry, UIA_ScrollItemPatternId)
                    {
                        let _ = unsafe { p.ScrollIntoView() };
                    }
                    let r = unsafe { entry.CurrentBoundingRectangle() }?;
                    click(((r.left + r.right) / 2, (r.top + r.bottom) / 2))?;
                    std::thread::sleep(std::time::Duration::from_millis(120));
                    break Ok(name.clone());
                }
                let picked =
                    match pattern::<IUIAutomationSelectionItemPattern>(entry, UIA_SelectionItemPatternId) {
                        Some(p) => done(unsafe { p.Select() })?,
                        None => match pattern::<IUIAutomationInvokePattern>(entry, UIA_InvokePatternId) {
                            Some(p) => done(unsafe { p.Invoke() })?,
                            None => Pressed::NeedsMouse,
                        },
                    };
                break if picked == Pressed::Directly {
                    changed = self.classic_control(entry).map(|(list, _)| list);
                    Ok(name.clone())
                } else {
                    Err(anyhow::anyhow!(
                        "\"{name}\" cannot be picked directly. Click the control, then the entry"
                    ))
                };
            }
            // The list may still be opening.
            if start.elapsed() > std::time::Duration::from_millis(1200) {
                let some: Vec<String> =
                    names.iter().take(30).map(|n| format!("\"{}\"", crate::safety::clip(n, 60))).collect();
                if by_mouse {
                    press_arrow()?;
                }
                break Err(anyhow::anyhow!("There is no entry \"{wanted}\". Entries: {}", some.join(", ")));
            }
            std::thread::sleep(std::time::Duration::from_millis(80));
        };
        if let Some(p) = &expand {
            let _ = unsafe { p.Collapse() };
        }
        if let Some(list) = changed {
            let dropdown = unsafe { raw.CurrentNativeWindowHandle() }.unwrap_or_default();
            let is_dropdown = element.role == "dropdown" && !dropdown.is_invalid();
            tell_about_pick(if is_dropdown { dropdown } else { list });
        }
        // A dropdown shows what is chosen, so a pick that did not stick is noticed.
        if let Ok(name) = &result
            && let Some(p) = pattern::<IUIAutomationValuePattern>(raw, UIA_ValuePatternId)
            && let Ok(shown) = unsafe { p.CurrentValue() }.map(|v| utf8(&v))
            && !shown.trim().is_empty()
            && shown.trim() != name
        {
            bail!("picked \"{name}\", but the control shows \"{}\"", crate::safety::clip(&shown, 60));
        }
        result
    }

    /// The classic Windows list box or row of tabs that an entry is in, and its class.
    fn classic_control(&self, entry: &IUIAutomationElement) -> Option<(HWND, String)> {
        let list = unsafe { self.automation.ControlViewWalker().ok()?.GetParentElement(entry).ok()? };
        let hwnd = unsafe { list.CurrentNativeWindowHandle() }.ok().filter(|h| !h.is_invalid())?;
        let class = class_name(hwnd).to_lowercase();
        // WinForms and Visual Basic put their own words around the name.
        ["listbox", "combolbox", "systabcontrol32"].iter().any(|c| class.contains(c)).then_some((hwnd, class))
    }

    fn entries(&self, raw: &IUIAutomationElement) -> Result<Vec<(String, IUIAutomationElement)>> {
        unsafe {
            let mut any: Option<IUIAutomationCondition> = None;
            for id in [
                UIA_ListItemControlTypeId,
                UIA_RadioButtonControlTypeId,
                UIA_TabItemControlTypeId,
                UIA_TreeItemControlTypeId,
            ] {
                let one = self
                    .automation
                    .CreatePropertyCondition(UIA_ControlTypePropertyId, &VARIANT::from(id.0))?;
                any = Some(match any {
                    Some(previous) => self.automation.CreateOrCondition(&previous, &one)?,
                    None => one,
                });
            }
            let condition = any.context("no control types")?;
            let found = raw.FindAllBuildCache(TreeScope_Descendants, &condition, &self.cache)?;
            Ok((0..found.Length()?.min(2000))
                .filter_map(|i| found.GetElement(i).ok())
                .map(|e| (e.CachedName().map(|n| utf8(&n).trim().to_string()).unwrap_or_default(), e))
                .filter(|(name, _)| !name.is_empty())
                .collect())
        }
    }

    /// Puts the keyboard focus into a control and checks that it is there.
    pub fn focus(&self, element: &Element) -> bool {
        unsafe { element.raw.SetFocus() }.is_ok()
            && unsafe { element.raw.CurrentHasKeyboardFocus() }.is_ok_and(|b| b.as_bool())
    }

    /// Replaces the text of a field in one go. False when the field does not
    /// support that or did not take the text.
    pub fn set_text(&self, element: &Element, text: &str) -> Result<bool> {
        let raw = &element.raw;
        if unsafe { raw.CurrentIsPassword() }
            .context("this control is gone; read the window again")?
            .as_bool()
        {
            bail!("This is a password field. The user has to type it themselves");
        }
        let Some(p) = pattern::<IUIAutomationValuePattern>(raw, UIA_ValuePatternId) else {
            return Ok(false);
        };
        unsafe {
            if p.CurrentIsReadOnly().is_ok_and(|b| b.as_bool()) {
                bail!("This field is read-only");
            }
            if p.SetValue(&BSTR::from(text)).is_err() {
                return Ok(false);
            }
            // Some web pages accept the call and then ignore it.
            Ok(p.CurrentValue().is_ok_and(|now| normal(&utf8(&now)) == normal(text)))
        }
    }

    /// Where the control is now; it may have moved since it was listed.
    pub fn place(&self, element: &Element) -> Result<Rect> {
        let area = unsafe { element.raw.CurrentBoundingRectangle() }
            .map(Rect::from_win)
            .context("this control is gone; read the window again")?;
        if area.width <= 0 || area.height <= 0 {
            bail!("{} \"{}\" is not visible now", element.role, element.name);
        }
        Ok(area)
    }

    pub fn scroll_into_view(&self, element: &Element) {
        if let Some(p) = pattern::<IUIAutomationScrollItemPattern>(&element.raw, UIA_ScrollItemPatternId) {
            let _ = unsafe { p.ScrollIntoView() };
        }
    }
}

/// Name, place, and whether it is hidden: enough to notice that a list opened.
fn spot((name, raw): &(String, IUIAutomationElement)) -> (String, [i32; 4], bool) {
    let r = unsafe { raw.CachedBoundingRectangle() }.unwrap_or_default();
    let hidden = unsafe { raw.CachedIsOffscreen() }.is_ok_and(|b| b.as_bool());
    (name.clone(), [r.left, r.top, r.right, r.bottom], hidden)
}

/// The same name, else one that starts with it, else one that contains it.
fn best_match(names: &[&str], wanted: &str) -> Option<usize> {
    let wanted = wanted.trim().to_lowercase();
    if wanted.is_empty() {
        return None;
    }
    let find = |test: &dyn Fn(&str) -> bool| names.iter().position(|n| test(&n.to_lowercase()));
    find(&|n| n == wanted)
        .or_else(|| find(&|n| n.starts_with(&wanted)))
        .or_else(|| find(&|n| n.contains(&wanted)))
}

fn utf8(text: &BSTR) -> String {
    String::from_utf16_lossy(text)
}

fn normal(text: &str) -> String {
    text.replace("\r\n", "\n").replace('\r', "\n").trim_end().to_string()
}

fn pattern<T: Interface>(raw: &IUIAutomationElement, id: UIA_PATTERN_ID) -> Option<T> {
    unsafe { raw.GetCurrentPatternAs::<T>(id) }.ok()
}

/// A press that opens a modal window may not return before that window closes.
/// The timeout then means it worked.
/// Selecting an entry of a classic list box or dropdown through UI Automation
/// changes what it shows, but the program is not told and goes on with the old
/// entry. This sends the message that a click would have caused.
fn tell_about_pick(control: HWND) {
    let class = class_name(control).to_lowercase();
    let code = if class.contains("combobox") {
        CBN_SELCHANGE
    } else if class.contains("listbox") && unsafe { GetWindowLongW(control, GWL_STYLE) } & LBS_NOTIFY != 0 {
        LBN_SELCHANGE
    } else {
        return;
    };
    unsafe {
        if let Ok(program) = GetParent(control) {
            let id = GetDlgCtrlID(control) as usize & 0xFFFF;
            // Does not wait, because the program may answer with a dialog.
            let _ = SendNotifyMessageW(
                program,
                WM_COMMAND,
                WPARAM(id | (code as usize) << 16),
                LPARAM(control.0 as isize),
            );
        }
    }
}

fn done(result: windows::core::Result<()>) -> Result<Pressed> {
    const UIA_E_TIMEOUT: i32 = 0x8013_1505_u32 as i32;
    match result {
        Ok(()) => Ok(Pressed::Directly),
        Err(e) if e.code().0 == UIA_E_TIMEOUT => Ok(Pressed::Directly),
        Err(e) if e.code().0 == UIA_E_ELEMENTNOTAVAILABLE as i32 => {
            bail!("this control is gone; read the window again")
        }
        Err(_) => Ok(Pressed::NeedsMouse),
    }
}

fn from_cache(raw: IUIAutomationElement) -> Option<Element> {
    unsafe {
        let area = Rect::from_win(raw.CachedBoundingRectangle().ok()?);
        if area.width <= 2 || area.height <= 2 {
            return None;
        }
        let role = role_name(raw.CachedControlType().ok()?);
        let text =
            |id| raw.GetCachedPropertyValue(id).ok().and_then(|v| BSTR::try_from(&v).ok()).map(|s| utf8(&s));
        let yes =
            |id| raw.GetCachedPropertyValue(id).ok().and_then(|v| bool::try_from(&v).ok()).unwrap_or(false);
        let number = |id| raw.GetCachedPropertyValue(id).ok().and_then(|v| i32::try_from(&v).ok());
        let password = yes(UIA_IsPasswordPropertyId);
        let state = if yes(UIA_IsTogglePatternAvailablePropertyId) {
            match number(UIA_ToggleToggleStatePropertyId) {
                Some(1) => "on",
                Some(0) => "off",
                _ => "",
            }
        } else if yes(UIA_IsSelectionItemPatternAvailablePropertyId)
            && yes(UIA_SelectionItemIsSelectedPropertyId)
        {
            "selected"
        } else if yes(UIA_IsExpandCollapsePatternAvailablePropertyId) {
            match number(UIA_ExpandCollapseExpandCollapseStatePropertyId) {
                Some(1) => "open",
                _ => "",
            }
        } else {
            ""
        };
        let value = match role {
            _ if password => String::new(),
            "field" | "dropdown" | "slider" | "spinner" => text(UIA_ValueValuePropertyId).unwrap_or_default(),
            _ => String::new(),
        };
        Some(Element {
            role,
            name: raw.CachedName().map(|n| utf8(&n).trim().to_string()).unwrap_or_default(),
            value,
            state,
            enabled: raw.CachedIsEnabled().is_ok_and(|b| b.as_bool()),
            password,
            raw,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn entries_are_matched_from_exact_to_loose() {
        let names = ["Dark blue", "Blueberry", "Blue"];
        assert_eq!(best_match(&names, "blue"), Some(2));
        assert_eq!(best_match(&names[..2], " blue"), Some(1));
        assert_eq!(best_match(&names[..1], "blue"), Some(0));
        assert_eq!(best_match(&names, "red"), None);
        assert_eq!(best_match(&names, ""), None);
    }

    /// What a program gets to hear when an entry of an old list is picked.
    mod old_lists {
        use super::super::*;
        use std::sync::Mutex;
        use std::sync::atomic::{AtomicIsize, Ordering::SeqCst};
        use windows::Win32::Foundation::LRESULT;
        use windows::Win32::System::LibraryLoader::{GetModuleHandleW, LoadLibraryW};
        use windows::Win32::UI::WindowsAndMessaging::*;
        use windows::core::{PCWSTR, w};

        const LIST: usize = 11;
        const DROPDOWN: usize = 12;
        const TABS: usize = 13;
        static HEARD: Mutex<Vec<(usize, u32)>> = Mutex::new(Vec::new());
        static WINDOW: AtomicIsize = AtomicIsize::new(0);

        extern "system" fn procedure(hwnd: HWND, message: u32, w: WPARAM, l: LPARAM) -> LRESULT {
            if message == WM_COMMAND {
                HEARD.lock().unwrap().push((w.0 & 0xFFFF, (w.0 >> 16) as u32 & 0xFFFF));
            }
            unsafe { DefWindowProcW(hwnd, message, w, l) }
        }

        /// TCITEMW
        #[repr(C)]
        struct Tab(u32, u32, u32, PCWSTR, i32, i32, isize);

        fn open() {
            unsafe {
                let module = GetModuleHandleW(None).unwrap().into();
                let class = w!("ClaudeDiveOldLists");
                RegisterClassW(&WNDCLASSW {
                    lpfnWndProc: Some(procedure),
                    hInstance: module,
                    lpszClassName: class,
                    ..Default::default()
                });
                let make =
                    |extended, class: PCWSTR, title: PCWSTR, style, (x, y, w, h), parent, id: usize| {
                        CreateWindowExW(
                            extended,
                            class,
                            title,
                            style,
                            x,
                            y,
                            w,
                            h,
                            parent,
                            Some(HMENU(id as *mut _)),
                            Some(module),
                            None,
                        )
                        .unwrap()
                    };
                // Far outside of the screen, and it never takes the keyboard.
                let quiet = WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW;
                let title = w!("Old lists");
                let window = make(quiet, class, title, WS_POPUP, (-9000, -9000, 300, 300), None, 0);
                let child = WS_CHILD | WS_VISIBLE;
                let plain = WINDOW_EX_STYLE(0);
                let list_style = child | WINDOW_STYLE(LBS_NOTIFY as u32);
                let area = (0, 0, 200, 100);
                let list = make(plain, w!("LISTBOX"), w!(""), list_style, area, Some(window), LIST);
                let style = child | WINDOW_STYLE(CBS_DROPDOWNLIST as u32);
                let area = (0, 120, 200, 150);
                let dropdown = make(plain, w!("COMBOBOX"), w!(""), style, area, Some(window), DROPDOWN);
                for entry in [w!("Prizren"), w!("Vienna"), w!("Oslo")] {
                    let text = Some(LPARAM(entry.0 as isize));
                    SendMessageW(list, LB_ADDSTRING, None, text);
                    SendMessageW(dropdown, CB_ADDSTRING, None, text);
                }
                LoadLibraryW(w!("comctl32.dll")).unwrap();
                let area = (0, 160, 280, 100);
                let tabs = make(plain, w!("SysTabControl32"), w!(""), child, area, Some(window), TABS);
                for (i, name) in [w!("General"), w!("Advanced")].into_iter().enumerate() {
                    let tab = Tab(1, 0, 0, name, 0, 0, 0); // TCIF_TEXT, TCM_INSERTITEMW
                    SendMessageW(tabs, 0x133E, Some(WPARAM(i)), Some(LPARAM(&raw const tab as isize)));
                }
                let _ = ShowWindow(window, SW_SHOWNOACTIVATE);
                WINDOW.store(window.0 as isize, SeqCst);
                let mut message = MSG::default();
                while GetMessageW(&mut message, None, 0, 0).as_bool() {
                    DispatchMessageW(&message);
                }
            }
        }

        #[test]
        fn the_program_hears_about_a_pick() {
            std::thread::spawn(open);
            while WINDOW.load(SeqCst) == 0 {
                std::thread::sleep(std::time::Duration::from_millis(10));
            }
            let window = HWND(WINDOW.load(SeqCst) as *mut _);
            let uia = Uia::new().unwrap();
            // `read` leaves out what is outside of the screen.
            let found: Vec<Element> = unsafe {
                let root = uia.automation.ElementFromHandle(window).unwrap();
                let all = uia.automation.CreateTrueCondition().unwrap();
                let all = root.FindAllBuildCache(TreeScope_Descendants, &all, &uia.cache).unwrap();
                (0..all.Length().unwrap()).filter_map(|i| from_cache(all.GetElement(i).ok()?)).collect()
            };
            let find = |role: &str, name: &str| {
                let fits = |e: &&Element| e.role == role && e.name == name;
                found.iter().find(fits).unwrap_or_else(|| panic!("no {role} {name:?}"))
            };
            let heard = |what: (usize, u32)| {
                let start = std::time::Instant::now();
                while !HEARD.lock().unwrap().contains(&what) {
                    if start.elapsed().as_secs() > 3 {
                        return false;
                    }
                    std::thread::sleep(std::time::Duration::from_millis(10));
                }
                true
            };
            assert_eq!(uia.press(find("item", "Vienna")).unwrap(), Pressed::Directly);
            assert!(heard((LIST, LBN_SELCHANGE)));
            let no_mouse = |_| bail!("no mouse in this test");
            assert_eq!(uia.choose(find("dropdown", ""), "Oslo", || vec![window], no_mouse).unwrap(), "Oslo");
            assert!(heard((DROPDOWN, CBN_SELCHANGE)));
            assert_eq!(uia.press(find("tab", "Advanced")).unwrap(), Pressed::NeedsMouse);
        }
    }
}
