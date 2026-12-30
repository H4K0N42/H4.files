//! Follows the focused window through niri's event stream.

use std::collections::HashMap;
use std::fs;
use std::io::Write;
use std::os::fd::{AsRawFd, RawFd};
use std::os::unix::net::UnixStream;
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

use serde::Deserialize;
use serde_json::Value;

use crate::clients::{read_available, take_lines};

const RETRY: Duration = Duration::from_secs(5);

#[derive(Clone, PartialEq, Debug, Deserialize)]
pub struct Window {
    id: u64,
    pub pid: Option<u32>,
    pub app_id: Option<String>,
    is_focused: bool,
}

#[derive(Default)]
struct Windows {
    known: HashMap<u64, Window>,
    focused: Option<u64>,
}

pub struct Focus {
    folder: PathBuf,
    stream: Option<UnixStream>,
    input: Vec<u8>,
    tried: Option<Instant>,
    windows: Windows,
}

fn window(content: &Value) -> Option<Window> {
    Window::deserialize(content).ok()
}

impl Windows {
    fn add(&mut self, window: Window) {
        if window.is_focused {
            self.focused = Some(window.id);
        }
        self.known.insert(window.id, window);
    }

    fn handle(&mut self, event: &Value) {
        for (kind, content) in event.as_object().into_iter().flatten() {
            match kind.as_str() {
                "WindowsChanged" => {
                    *self = Self::default();
                    let windows = content["windows"].as_array().into_iter().flatten();
                    windows.filter_map(window).for_each(|window| self.add(window));
                }
                "WindowOpenedOrChanged" => {
                    if let Some(window) = window(&content["window"]) {
                        self.add(window);
                    }
                }
                "WindowClosed" => {
                    if let Some(id) = content["id"].as_u64() {
                        self.known.remove(&id);
                    }
                }
                "WindowFocusChanged" => self.focused = content["id"].as_u64(),
                _ => {}
            }
        }
    }
}

impl Focus {
    pub fn new(uid: u32) -> Self {
        let folder = format!("/run/user/{uid}").into();
        Self { folder, stream: None, input: Vec::new(), tried: None, windows: Windows::default() }
    }

    pub fn fd(&self) -> Option<RawFd> {
        self.stream.as_ref().map(AsRawFd::as_raw_fd)
    }

    pub fn window(&self) -> Option<&Window> {
        self.windows.known.get(&self.windows.focused?)
    }

    /// Looks for a running niri every few seconds.
    pub fn connect(&mut self) {
        if self.stream.is_some() || self.tried.is_some_and(|tried| tried.elapsed() < RETRY) {
            return;
        }
        self.tried = Some(Instant::now());
        self.stream = sockets(&self.folder).iter().find_map(|path| {
            let mut stream = UnixStream::connect(path).ok()?;
            stream.write_all(b"\"EventStream\"\n").ok()?;
            stream.set_nonblocking(true).ok()?;
            Some(stream)
        });
    }

    pub fn read(&mut self) {
        let Some(stream) = &mut self.stream else { return };
        let open = read_available(stream, &mut self.input, usize::MAX);
        for line in take_lines(&mut self.input) {
            match serde_json::from_slice(&line) {
                Ok(event) => self.windows.handle(&event),
                Err(problem) => warn!("unusable event from niri: {problem}"),
            }
        }
        if !open {
            self.stream = None;
            self.input.clear();
            self.windows = Windows::default();
        }
    }
}

/// The sockets of all instances of niri, the newest first.
fn sockets(folder: &Path) -> Vec<PathBuf> {
    let mut found: Vec<_> = fs::read_dir(folder)
        .into_iter()
        .flatten()
        .flatten()
        .filter(|entry| {
            let name = entry.file_name();
            name.to_str().is_some_and(|name| name.starts_with("niri.") && name.ends_with(".sock"))
        })
        .filter_map(|entry| Some((entry.metadata().ok()?.modified().ok()?, entry.path())))
        .collect();
    found.sort_by(|one, other| other.cmp(one));
    found.into_iter().map(|(_, path)| path).collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn follows_windows() {
        let window = |id: u64, focused: bool| json!({"id": id, "pid": id * 10, "app_id": "a", "is_focused": focused, "title": "x"});
        let mut windows = Windows::default();
        let mut focused = |event: Value| {
            windows.handle(&event);
            windows.focused.and_then(|id| windows.known.get(&id)).and_then(|window| window.pid)
        };
        assert_eq!(focused(json!({"WindowsChanged": {"windows": [window(1, false), window(2, true)]}})), Some(20));
        assert_eq!(focused(json!({"WindowFocusChanged": {"id": 1}})), Some(10));
        assert_eq!(focused(json!({"WindowOpenedOrChanged": {"window": window(3, true)}})), Some(30));
        assert_eq!(focused(json!({"WorkspacesChanged": {"workspaces": []}})), Some(30));
        assert_eq!(focused(json!({"WindowClosed": {"id": 3}})), None);
        assert_eq!(focused(json!({"WindowFocusChanged": {"id": null}})), None);
    }
}
