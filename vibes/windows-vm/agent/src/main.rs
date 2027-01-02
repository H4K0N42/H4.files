#![windows_subsystem = "windows"]
//! Tells Linux which windows are open, and brings the one to the front that has the focus there.

mod port;
mod shell;
mod windows;

use std::collections::BTreeMap;
use std::process::Command;
use std::thread::sleep;
use std::time::{Duration, Instant};

use port::Port;
use shell::Shell;
use windows::{Id, Info};
use windows_sys::Win32::Graphics::Dwm::DwmFlush;
use windows_sys::Win32::System::RemoteDesktop::{ProcessIdToSessionId, WTSGetActiveConsoleSessionId};
use windows_sys::Win32::UI::HiDpi::*;

const PORT: &str = r"\\.\Global\org.windows-vm.windows";
const TICK: Duration = Duration::from_millis(15);
const TIMEOUT: Duration = Duration::from_secs(6);

pub fn wide(text: &str) -> Vec<u16> {
    text.encode_utf16().chain([0]).collect()
}

/// The sessions of the remote desktop run a copy of this program too, but are not on the screen.
fn on_screen() -> bool {
    let mut own = 0;
    unsafe { ProcessIdToSessionId(std::process::id(), &mut own) != 0 && own == WTSGetActiveConsoleSessionId() }
}

struct Target {
    id: Id,
    size: (i32, i32),
    since: Instant,
    announced: bool,
    /// Where the window ended up. Some have a minimum size and never get the wanted one.
    placed: Option<(i32, i32, i32, i32)>,
    tries: u8,
}

struct Agent {
    port: Port,
    shell: Shell,
    known: BTreeMap<Id, Info>,
    target: Option<Target>,
    foreground: Id,
    heard: Option<Instant>,
    viewer: isize,
}

impl Agent {
    fn command(&mut self, line: &str) {
        let fields: Vec<&str> = line.split('\t').collect();
        let number = |index: usize| fields.get(index).and_then(|field| field.parse::<isize>().ok()).unwrap_or(0);
        let size = (number(2) as i32, number(3) as i32);
        match fields[0] {
            // Arrives every two seconds. Another number means that a new viewer knows nothing yet.
            "hello" if self.viewer != number(1) => {
                self.viewer = number(1);
                self.known.clear();
                self.target = None;
                self.foreground = 0;
                self.port.send(&["hello"]);
            }
            "activate" => {
                let id = number(1);
                windows::activate(id);
                self.target = Some(Target {
                    id,
                    size,
                    since: Instant::now(),
                    announced: false,
                    placed: None,
                    tries: 0,
                });
            }
            "resize" => {
                if let Some(target) = self.target.as_mut().filter(|target| target.id == number(1)) {
                    target.size = size;
                    target.placed = None;
                    target.tries = 0;
                }
            }
            "close" => windows::close(number(1)),
            // The agent has administrator rights, which programs started by Explorer do not inherit.
            "run" => {
                let _ = Command::new("explorer.exe").arg(fields.get(1).unwrap_or(&"")).spawn();
            }
            _ => {}
        }
    }

    fn report(&mut self) {
        let list = windows::list();
        let gone: Vec<Id> = self.known.keys().copied().filter(|id| !list.iter().any(|info| info.id == *id)).collect();
        for id in gone {
            self.known.remove(&id);
            self.port.send(&["gone", &id.to_string()]);
        }
        for info in list {
            if self.known.get(&info.id) == Some(&info) {
                continue;
            }
            self.port.send(&[
                "window",
                &info.id.to_string(),
                &info.width.to_string(),
                &info.height.to_string(),
                if info.resizable { "1" } else { "0" },
                if info.fullscreen { "1" } else { "0" },
                &info.program,
                &info.title,
            ]);
            self.known.insert(info.id, info);
        }
    }

    fn arrange(&mut self) {
        let foreground = windows::foreground();
        if let Some(target) = self.target.as_mut().filter(|target| self.known.contains_key(&target.id)) {
            if !windows::dragging() && !windows::fullscreen(target.id) {
                let rect = windows::frame(target.id);
                let now = (rect.left, rect.top, rect.right, rect.bottom);
                let wanted = (0, 0, target.size.0, target.size.1);
                if now != wanted && target.placed != Some(now) {
                    windows::place(target.id, target.size.0, target.size.1);
                    target.tries += 1;
                    if target.tries > 20 {
                        target.placed = Some(now);
                        target.tries = 0;
                    }
                } else {
                    target.tries = 0;
                }
                windows::pull_in_dialogs(target.id, target.size.0, target.size.1);
            }
            let waited = target.since.elapsed();
            if !target.announced && (foreground == target.id || waited > Duration::from_millis(500)) {
                self.shell.put_behind(target.id);
                unsafe {
                    DwmFlush();
                    DwmFlush();
                }
                target.announced = true;
                self.foreground = foreground;
                self.port.send(&["active", &target.id.to_string()]);
            } else if target.announced && foreground == target.id {
                self.shell.put_behind(target.id);
            }
        }
        let waiting = self.target.as_ref().is_some_and(|target| !target.announced && self.known.contains_key(&target.id));
        if !waiting && foreground != self.foreground && self.known.contains_key(&foreground) {
            self.foreground = foreground;
            self.port.send(&["active", &foreground.to_string()]);
        }
    }

    /// Returns once another session is on the screen.
    fn run(&mut self) {
        while on_screen() {
            shell::handle_messages();
            while let Ok(line) = self.port.lines.try_recv() {
                self.heard = Some(Instant::now());
                self.command(&line);
            }
            if self.heard.is_some_and(|heard| heard.elapsed() < TIMEOUT) {
                self.shell.hide();
                self.report();
                self.arrange();
                sleep(TICK);
            } else {
                if self.heard.take().is_some() {
                    self.shell.restore();
                    self.target = None;
                    self.viewer = 0;
                }
                sleep(Duration::from_millis(200));
            }
        }
        self.shell.restore();
    }
}

fn main() {
    unsafe { SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2) };
    let port = if std::env::args().any(|argument| argument == "--stdio") {
        Port::stdio()
    } else {
        loop {
            if on_screen()
                && let Ok(port) = Port::open(PORT)
            {
                break port;
            }
            sleep(Duration::from_secs(1));
        }
    };
    let mut agent = Agent {
        port,
        shell: Shell::new(),
        known: BTreeMap::new(),
        target: None,
        foreground: 0,
        heard: None,
        viewer: 0,
    };
    agent.shell.restore();
    agent.run();
    // A new process is the easiest way to let go of the port, which a thread is still reading from.
    if let Ok(program) = std::env::current_exe() {
        let _ = Command::new(program).spawn();
    }
}
