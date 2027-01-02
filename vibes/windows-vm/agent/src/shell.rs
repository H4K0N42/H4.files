use std::mem::zeroed;
use std::ptr::{null, null_mut};

use windows_sys::Win32::Foundation::*;
use windows_sys::Win32::Graphics::Gdi::*;
use windows_sys::Win32::System::LibraryLoader::GetModuleHandleW;
use windows_sys::Win32::UI::WindowsAndMessaging::*;

use crate::wide;
use crate::windows::{Id, screen};

/// Hides everything that does not belong to the current window: the taskbar, and all other windows
/// behind a black one.
pub struct Shell {
    backdrop: HWND,
    size: (i32, i32),
    work_area: Option<RECT>,
}

fn taskbar(command: SHOW_WINDOW_CMD) {
    unsafe {
        let bar = FindWindowW(wide("Shell_TrayWnd").as_ptr(), null());
        if !bar.is_null() && (IsWindowVisible(bar) != 0) != (command != SW_HIDE) {
            ShowWindow(bar, command);
        }
    }
}

fn set_work_area(mut area: RECT) {
    unsafe { SystemParametersInfoW(SPI_SETWORKAREA, 0, (&raw mut area).cast(), SPIF_SENDCHANGE) };
}

impl Shell {
    pub fn new() -> Shell {
        unsafe {
            let name = wide("windows-vm-backdrop");
            let instance = GetModuleHandleW(null());
            let class = WNDCLASSW {
                lpfnWndProc: Some(DefWindowProcW),
                hInstance: instance,
                hbrBackground: GetStockObject(BLACK_BRUSH) as _,
                hCursor: LoadCursorW(null_mut(), IDC_ARROW),
                lpszClassName: name.as_ptr(),
                ..zeroed()
            };
            RegisterClassW(&class);
            let backdrop = CreateWindowExW(
                WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW,
                name.as_ptr(),
                null(),
                WS_POPUP,
                0,
                0,
                1,
                1,
                null_mut(),
                null_mut(),
                instance,
                null(),
            );
            Shell {
                backdrop,
                size: (0, 0),
                work_area: None,
            }
        }
    }

    pub fn hide(&mut self) {
        let (width, height) = screen();
        if self.work_area.is_none() {
            unsafe {
                let mut area: RECT = zeroed();
                SystemParametersInfoW(SPI_GETWORKAREA, 0, (&raw mut area).cast(), 0);
                self.work_area = Some(area);
                ShowWindow(self.backdrop, SW_SHOWNOACTIVATE);
            }
        }
        taskbar(SW_HIDE);
        if self.size != (width, height) {
            self.size = (width, height);
            let area = RECT {
                left: 0,
                top: 0,
                right: width,
                bottom: height,
            };
            set_work_area(area);
            unsafe { SetWindowPos(self.backdrop, null_mut(), 0, 0, width, height, SWP_NOZORDER | SWP_NOACTIVATE) };
        }
    }

    pub fn put_behind(&self, id: Id) {
        unsafe {
            if GetWindow(id as _, GW_HWNDNEXT) != self.backdrop {
                SetWindowPos(self.backdrop, id as _, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE);
            }
        }
    }

    pub fn restore(&mut self) {
        if let Some(area) = self.work_area.take() {
            let (width, height) = screen();
            let bar = (self.size.1 - area.bottom).max(0);
            set_work_area(RECT {
                left: 0,
                top: 0,
                right: width,
                bottom: height - bar,
            });
            unsafe { ShowWindow(self.backdrop, SW_HIDE) };
            self.size = (0, 0);
        }
        taskbar(SW_SHOWNOACTIVATE);
    }
}

pub fn handle_messages() {
    unsafe {
        let mut message: MSG = zeroed();
        while PeekMessageW(&mut message, null_mut(), 0, 0, PM_REMOVE) != 0 {
            DispatchMessageW(&message);
        }
    }
}
