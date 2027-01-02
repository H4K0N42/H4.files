use std::mem::{size_of, zeroed};
use std::path::Path;
use std::ptr::null_mut;

use windows_sys::Win32::Foundation::*;
use windows_sys::Win32::Graphics::Dwm::*;
use windows_sys::Win32::System::Threading::*;
use windows_sys::Win32::UI::Input::KeyboardAndMouse::*;
use windows_sys::Win32::UI::WindowsAndMessaging::*;
use windows_sys::core::BOOL;

pub type Id = isize;

const SHELL: [&str; 6] = [
    "Progman",
    "WorkerW",
    "Shell_TrayWnd",
    "Shell_SecondaryTrayWnd",
    "Windows.UI.Core.CoreWindow",
    "XamlExplorerHostIslandWindow",
];

#[derive(Clone, PartialEq, Debug)]
pub struct Info {
    pub id: Id,
    pub width: i32,
    pub height: i32,
    pub resizable: bool,
    pub fullscreen: bool,
    pub program: String,
    pub title: String,
}

fn text(read: impl Fn(*mut u16, i32) -> i32) -> String {
    let mut buffer = [0u16; 512];
    let length = read(buffer.as_mut_ptr(), buffer.len() as i32).max(0) as usize;
    String::from_utf16_lossy(&buffer[..length])
}

pub fn class(id: Id) -> String {
    text(|buffer, size| unsafe { GetClassNameW(id as _, buffer, size) })
}

fn style(id: Id) -> u32 {
    unsafe { GetWindowLongPtrW(id as _, GWL_STYLE) as u32 }
}

fn process(id: Id) -> u32 {
    let mut process = 0;
    unsafe { GetWindowThreadProcessId(id as _, &mut process) };
    process
}

fn program(id: Id) -> String {
    unsafe {
        let handle = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, process(id));
        if handle.is_null() {
            return String::new();
        }
        let mut buffer = [0u16; 1024];
        let mut size = buffer.len() as u32;
        let found = QueryFullProcessImageNameW(handle, 0, buffer.as_mut_ptr(), &mut size);
        CloseHandle(handle);
        if found == 0 {
            return String::new();
        }
        let path = String::from_utf16_lossy(&buffer[..size as usize]).replace('\\', "/");
        Path::new(&path).file_stem().unwrap_or_default().to_string_lossy().into_owned()
    }
}

fn cloaked(id: Id) -> bool {
    let mut value = 0u32;
    unsafe { DwmGetWindowAttribute(id as _, DWMWA_CLOAKED as u32, (&raw mut value).cast(), 4) };
    value != 0
}

/// The visible part of a window. Windows adds invisible borders around it for resizing.
pub fn frame(id: Id) -> RECT {
    unsafe {
        let mut rect: RECT = zeroed();
        let size = size_of::<RECT>() as u32;
        if DwmGetWindowAttribute(id as _, DWMWA_EXTENDED_FRAME_BOUNDS as u32, (&raw mut rect).cast(), size) != 0 {
            GetWindowRect(id as _, &mut rect);
        }
        rect
    }
}

pub fn screen() -> (i32, i32) {
    unsafe { (GetSystemMetrics(SM_CXSCREEN), GetSystemMetrics(SM_CYSCREEN)) }
}

pub fn fullscreen(id: Id) -> bool {
    let rect = frame(id);
    let (width, height) = screen();
    style(id) & WS_CAPTION != WS_CAPTION
        && (rect.left, rect.top) == (0, 0)
        && (rect.right, rect.bottom) == (width, height)
}

extern "system" fn collect(window: HWND, list: LPARAM) -> BOOL {
    unsafe { (*(list as *mut Vec<Id>)).push(window as Id) };
    1
}

/// All windows from the top to the bottom.
fn all() -> Vec<Id> {
    let mut list: Vec<Id> = Vec::new();
    unsafe { EnumWindows(Some(collect), &raw mut list as LPARAM) };
    list
}

fn visible(id: Id) -> bool {
    unsafe { IsWindowVisible(id as _) != 0 && !cloaked(id) && process(id) != GetCurrentProcessId() }
}

fn has_own_window(id: Id) -> bool {
    let extended = unsafe { GetWindowLongPtrW(id as _, GWL_EXSTYLE) as u32 };
    if !visible(id) || root(id) != id || SHELL.contains(&class(id).as_str()) {
        return false;
    }
    if extended & WS_EX_APPWINDOW != 0 {
        return true;
    }
    extended & (WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE) == 0
}

pub fn list() -> Vec<Info> {
    all()
        .into_iter()
        .filter(|&id| has_own_window(id))
        .filter_map(|id| {
            let title = text(|buffer, size| unsafe { GetWindowTextW(id as _, buffer, size) });
            let rect = frame(id);
            let minimized = unsafe { IsIconic(id as _) } != 0;
            if title.is_empty() || (!minimized && (rect.right <= rect.left || rect.bottom <= rect.top)) {
                return None;
            }
            Some(Info {
                id,
                width: if minimized { 0 } else { rect.right - rect.left },
                height: if minimized { 0 } else { rect.bottom - rect.top },
                resizable: style(id) & WS_THICKFRAME != 0,
                fullscreen: !minimized && fullscreen(id),
                program: program(id),
                title,
            })
        })
        .collect()
}

/// Dialogs belong to the window that opened them.
pub fn root(id: Id) -> Id {
    unsafe { GetAncestor(id as _, GA_ROOTOWNER) as Id }
}

pub fn foreground() -> Id {
    let window = unsafe { GetForegroundWindow() } as Id;
    if window == 0 { 0 } else { root(window) }
}

pub fn dragging() -> bool {
    unsafe { GetAsyncKeyState(VK_LBUTTON as i32) < 0 }
}

pub fn activate(id: Id) {
    unsafe {
        if IsIconic(id as _) != 0 {
            ShowWindow(id as _, SW_RESTORE);
        }
        // Windows only lets a program change the foreground that got the last input.
        let key = |flags| INPUT {
            r#type: INPUT_KEYBOARD,
            Anonymous: INPUT_0 {
                ki: KEYBDINPUT {
                    wVk: 0xff,
                    wScan: 0,
                    dwFlags: flags,
                    time: 0,
                    dwExtraInfo: 0,
                },
            },
        };
        let keys = [key(0), key(KEYEVENTF_KEYUP)];
        SendInput(2, keys.as_ptr(), size_of::<INPUT>() as i32);
        let popup = GetLastActivePopup(id as _);
        SetForegroundWindow(if popup.is_null() { id as _ } else { popup });
    }
}

pub fn place(id: Id, width: i32, height: i32) {
    unsafe {
        if IsZoomed(id as _) != 0 {
            ShowWindow(id as _, SW_RESTORE);
        }
        let mut outer: RECT = zeroed();
        GetWindowRect(id as _, &mut outer);
        let inner = frame(id);
        let (left, top) = (inner.left - outer.left, inner.top - outer.top);
        let (right, bottom) = (outer.right - inner.right, outer.bottom - inner.bottom);
        let mut flags = SWP_NOZORDER | SWP_NOACTIVATE | SWP_ASYNCWINDOWPOS;
        if style(id) & WS_THICKFRAME == 0 {
            flags |= SWP_NOSIZE;
        }
        SetWindowPos(id as _, null_mut(), -left, -top, width + left + right, height + top + bottom, flags);
    }
}

/// Dialogs must not end up outside of the part that Linux shows.
pub fn pull_in_dialogs(id: Id, width: i32, height: i32) {
    for dialog in all() {
        if dialog == id || root(dialog) != id || !visible(dialog) || style(dialog) & WS_CAPTION != WS_CAPTION {
            continue;
        }
        let rect = frame(dialog);
        let left = rect.left.min(width - (rect.right - rect.left)).max(0);
        let top = rect.top.min(height - (rect.bottom - rect.top)).max(0);
        if (left, top) != (rect.left, rect.top) {
            unsafe {
                let mut outer: RECT = zeroed();
                GetWindowRect(dialog as _, &mut outer);
                let (x, y) = (outer.left + left - rect.left, outer.top + top - rect.top);
                let flags = SWP_NOZORDER | SWP_NOACTIVATE | SWP_NOSIZE | SWP_ASYNCWINDOWPOS;
                SetWindowPos(dialog as _, null_mut(), x, y, 0, 0, flags);
            }
        }
    }
}

pub fn close(id: Id) {
    unsafe { PostMessageW(id as _, WM_CLOSE, 0, 0) };
}
