//! Shows every window of the VM as a window of its own in niri. Windows only draws the one with the focus,
//! the others keep their last picture in grayscale.

mod spice;
mod window;

use std::cell::RefCell;
use std::collections::BTreeMap;
use std::io::{BufRead, BufReader, Write};
use std::os::unix::net::{UnixListener, UnixStream};
use std::path::PathBuf;
use std::rc::Rc;
use std::time::{Duration, Instant};

use glib::{ControlFlow, Object, Propagation};
use gtk::prelude::*;
use spice::Domain;
use window::Window;

const PORT: &str = "org.windows-vm.windows";
const BOOT: i64 = 0;

struct App {
    domain: Domain,
    session: Object,
    display: Option<gtk::Widget>,
    port: Option<Object>,
    windows: BTreeMap<i64, Window>,
    /// The window that Windows was asked for, until it has drawn it.
    wanted: Option<i64>,
    acknowledged: bool,
    connected: bool,
    programs: Vec<String>,
    keep_open: Instant,
    buffer: Vec<u8>,
}

type Shared = Rc<RefCell<App>>;

fn screen_size() -> (i32, i32) {
    let display = gdk::Display::default().unwrap();
    (0..display.n_monitors())
        .filter_map(|index| display.monitor(index))
        .map(|monitor| monitor.geometry())
        .fold((0, 0), |size, area| (size.0.max(area.width()), size.1.max(area.height())))
}

impl App {
    fn send(&self, fields: &[&str]) {
        if let Some(port) = &self.port {
            spice::write(port, &fields.join("\t"));
        }
    }

    fn holder(&self) -> Option<i64> {
        let display = self.display.as_ref()?;
        self.windows.iter().find(|(_, window)| window.holds(display)).map(|(id, _)| *id)
    }

    fn show(&mut self, id: i64) {
        let Some(display) = self.display.clone() else { return };
        let holder = self.holder();
        if !self.windows.contains_key(&id) || holder == Some(id) && self.wanted.is_none_or(|wanted| wanted == id) {
            return;
        }
        if holder != Some(id) {
            if let Some(old) = holder.and_then(|holder| self.windows.get(&holder)) {
                if old.is_live() {
                    old.freeze(&display);
                }
                old.let_go(&display);
            }
            self.windows[&id].cover();
            self.windows[&id].take_in(&display);
        }
        if id == BOOT {
            self.wanted = None;
            self.reveal(id);
            return;
        }
        // Until then, keys would still go to the previous program.
        display.set_property("disable-inputs", true);
        let (width, height) = self.windows[&id].size();
        self.wanted = Some(id);
        self.acknowledged = false;
        self.send(&["activate", &id.to_string(), &width.to_string(), &height.to_string()]);
    }

    fn reveal(&mut self, id: i64) {
        self.wanted = None;
        if let (Some(display), Some(window)) = (&self.display, self.windows.get(&id)) {
            window.go_live();
            display.set_property("disable-inputs", false);
            display.grab_focus();
        }
    }

    fn run(&mut self, program: String) {
        self.keep_open = Instant::now() + Duration::from_secs(60);
        if self.connected {
            self.send(&["run", &program]);
        } else {
            self.programs.push(program);
        }
    }
}

fn add_window(app: &Shared, id: i64, window: Window) {
    let weak = Rc::downgrade(app);
    window.toplevel.connect_is_active_notify(move |toplevel| {
        if toplevel.is_active()
            && let Some(app) = weak.upgrade()
        {
            // Moving the widget changes the focus, which must not happen while GTK is still handling it.
            glib::idle_add_local_once(move || app.borrow_mut().show(id));
        }
    });
    let weak = Rc::downgrade(app);
    window.toplevel.connect_delete_event(move |_, _| {
        if id == BOOT {
            gtk::main_quit();
        } else if let Some(app) = weak.upgrade() {
            app.borrow_mut().show(id);
            app.borrow().send(&["close", &id.to_string()]);
        }
        Propagation::Stop
    });
    let weak = Rc::downgrade(app);
    window.connect_resized(move || {
        let Some(app) = weak.upgrade() else { return };
        glib::idle_add_local_once(move || {
            let app = app.borrow();
            if app.holder() == Some(id) && id != BOOT {
                let (width, height) = app.windows[&id].size();
                app.send(&["resize", &id.to_string(), &width.to_string(), &height.to_string()]);
            }
        });
    });
    let active = window.toplevel.is_active();
    app.borrow_mut().windows.insert(id, window);
    if active || id == BOOT {
        app.borrow_mut().show(id);
    }
}

fn remove_window(app: &Shared, id: i64) {
    let removed = {
        let mut app = app.borrow_mut();
        if app.wanted == Some(id) {
            app.wanted = None;
        }
        let Some(window) = app.windows.remove(&id) else { return };
        if let Some(display) = app.display.as_ref().filter(|display| window.holds(display)) {
            window.let_go(display);
        }
        if app.windows.is_empty() {
            app.keep_open = app.keep_open.max(Instant::now() + Duration::from_secs(5));
        }
        window
    };
    unsafe { removed.toplevel.destroy() };
}

fn handle(app: &Shared, line: &str) {
    let fields: Vec<&str> = line.split('\t').collect();
    let number = |index: usize| fields.get(index).and_then(|field| field.parse::<i64>().ok()).unwrap_or(0);
    let id = number(1);
    match fields[0] {
        "hello" => {
            let programs = {
                let mut app = app.borrow_mut();
                app.connected = true;
                std::mem::take(&mut app.programs)
            };
            let old: Vec<i64> = app.borrow().windows.keys().copied().filter(|id| *id != BOOT).collect();
            old.into_iter().for_each(|id| remove_window(app, id));
            programs.into_iter().for_each(|program| app.borrow_mut().run(program));
        }
        "window" if fields.len() == 8 => {
            remove_window(app, BOOT);
            app.borrow_mut().keep_open = Instant::now();
            let (resizable, fullscreen) = (fields[4] == "1", fields[5] == "1");
            if !app.borrow().windows.contains_key(&id) {
                let size = (number(2) as i32, number(3) as i32);
                let app_id = format!("windows-{}", fields[6].to_lowercase());
                add_window(app, id, Window::new(&app_id, fields[7], Some(size), resizable));
            }
            let app = app.borrow();
            let window = &app.windows[&id];
            window.toplevel.set_title(fields[7]);
            window.set_fullscreen(fullscreen);
        }
        "gone" => remove_window(app, id),
        "active" => {
            let wanted = app.borrow().wanted;
            if wanted == Some(id) {
                app.borrow_mut().acknowledged = true;
                // In case Windows has nothing new to draw.
                let weak = Rc::downgrade(app);
                glib::timeout_add_local_once(Duration::from_millis(60), move || {
                    if let Some(app) = weak.upgrade() {
                        drawn(&app);
                    }
                });
            } else if wanted.is_none()
                && let Some(window) = app.borrow().windows.get(&id)
                && !window.toplevel.is_active()
            {
                window.toplevel.present();
            }
        }
        _ => {}
    }
}

fn drawn(app: &Shared) {
    let mut app = app.borrow_mut();
    if let Some(id) = app.wanted.filter(|_| app.acknowledged) {
        app.reveal(id);
    }
}

fn open_port(app: &Shared, port: &Object) {
    if port.property::<Option<String>>("port-name").as_deref() != Some(PORT) {
        return;
    }
    app.borrow_mut().port = port.property::<bool>("port-opened").then(|| port.clone());
    app.borrow().send(&["hello", &std::process::id().to_string()]);
}

fn add_channel(app: &Shared, channel: &Object) {
    let weak = Rc::downgrade(app);
    channel.connect_local("open-fd", false, move |values| {
        let channel: Object = values[0].get().unwrap();
        spice::open_channel(&channel, weak.upgrade()?.borrow().domain.graphics());
        None
    });
    match channel.type_().name() {
        "SpiceMainChannel" => {
            let resize = |values: &[glib::Value]| {
                let (width, height) = screen_size();
                spice::set_size(&values[0].get().unwrap(), width, height);
                None
            };
            channel.connect_local("main-agent-update", false, resize);
            channel.connect_local("channel-event", false, |values| {
                // Everything from SPICE_CHANNEL_CLOSED on means that the connection is over.
                let event = unsafe { glib::gobject_ffi::g_value_get_enum(values[1].as_ptr()) };
                if event >= 12 {
                    gtk::main_quit();
                }
                None
            });
        }
        "SpiceDisplayChannel" if channel.property::<i32>("channel-id") == 0 => {
            let display = spice::display(&app.borrow().session, 0);
            app.borrow_mut().display = Some(display);
            let weak = Rc::downgrade(app);
            channel.connect_local("gl-draw", true, move |_| {
                drawn(&weak.upgrade()?);
                None
            });
            let app = app.clone();
            glib::idle_add_local_once(move || {
                let first = app.borrow().windows.keys().next().copied();
                if let Some(id) = first {
                    app.borrow_mut().show(id);
                }
            });
        }
        "SpicePortChannel" => {
            let weak = Rc::downgrade(app);
            channel.connect_local("notify::port-opened", false, move |values| {
                open_port(&weak.upgrade()?, &values[0].get().unwrap());
                None
            });
            let weak = Rc::downgrade(app);
            channel.connect_local("port-data", false, move |values| {
                let app = weak.upgrade()?;
                let port: Object = values[0].get().unwrap();
                if port.property::<Option<String>>("port-name").as_deref() != Some(PORT) {
                    return None;
                }
                let data: glib::Pointer = values[1].get().unwrap();
                let size: i32 = values[2].get().unwrap();
                let data = unsafe { std::slice::from_raw_parts(data as *const u8, size as usize) };
                app.borrow_mut().buffer.extend_from_slice(data);
                // The widget must not be moved while spice-gtk is still handling its channel.
                glib::idle_add_local_once(move || {
                    loop {
                        let line: Vec<u8> = {
                            let buffer = &mut app.borrow_mut().buffer;
                            let Some(end) = buffer.iter().position(|byte| *byte == b'\n') else { break };
                            buffer.drain(..=end).collect()
                        };
                        handle(&app, String::from_utf8_lossy(&line).trim_end());
                    }
                });
                None
            });
            spice::connect(channel);
        }
        "SpiceInputsChannel" | "SpiceCursorChannel" => spice::connect(channel),
        _ => {}
    }
}

/// Programs started later belong to the instance that is already running.
fn hand_over(socket: &PathBuf, program: &str) -> bool {
    UnixStream::connect(socket).is_ok_and(|mut stream| writeln!(stream, "{program}").is_ok())
}

fn main() {
    let mut arguments = std::env::args().skip(1);
    let program = arguments.next().unwrap_or_default();
    let domain = std::env::var("WINDOWS_VM").unwrap_or("windows".into());
    let socket = PathBuf::from(std::env::var("XDG_RUNTIME_DIR").unwrap()).join("windows-seamless.sock");
    if hand_over(&socket, &program) {
        return;
    }
    let _ = std::fs::remove_file(&socket);
    let listener = UnixListener::bind(&socket).unwrap();

    gtk::init().unwrap();
    let Some(domain) = Domain::open(&domain) else {
        eprintln!("The VM does not exist");
        std::process::exit(1);
    };
    let session = spice::session();
    session.set_property("enable-usbredir", false);
    let app = Rc::new(RefCell::new(App {
        domain,
        session: session.clone(),
        display: None,
        port: None,
        windows: BTreeMap::new(),
        wanted: None,
        acknowledged: false,
        connected: false,
        programs: Vec::new(),
        keep_open: Instant::now() + Duration::from_secs(5),
        buffer: Vec::new(),
    }));
    if !program.is_empty() {
        app.borrow_mut().run(program);
    }
    add_window(&app, BOOT, Window::new("windows-boot", "Windows", None, true));

    let (sender, receiver) = std::sync::mpsc::channel();
    std::thread::spawn(move || {
        for stream in listener.incoming().flatten() {
            let mut line = String::new();
            if BufReader::new(stream).read_line(&mut line).is_ok() && sender.send(line.trim_end().to_string()).is_err() {
                return;
            }
        }
    });
    let weak = Rc::downgrade(&app);
    glib::timeout_add_local(Duration::from_millis(100), move || {
        let Some(app) = weak.upgrade() else { return ControlFlow::Break };
        for program in receiver.try_iter().filter(|program| !program.is_empty()) {
            app.borrow_mut().run(program);
        }
        let app = app.borrow();
        if app.connected && app.windows.keys().all(|id| *id == BOOT) && Instant::now() > app.keep_open {
            gtk::main_quit();
        }
        ControlFlow::Continue
    });
    let weak = Rc::downgrade(&app);
    glib::timeout_add_local(Duration::from_secs(2), move || {
        let Some(app) = weak.upgrade() else { return ControlFlow::Break };
        let app = app.borrow();
        app.send(&["hello", &std::process::id().to_string()]);
        ControlFlow::Continue
    });

    let weak = Rc::downgrade(&app);
    session.connect_local("channel-new", false, move |values| {
        add_channel(&weak.upgrade()?, &values[1].get().unwrap());
        None
    });
    let fd = app.borrow().domain.graphics();
    if fd < 0 || !spice::start(&session, fd) {
        eprintln!("The VM is not running");
        std::process::exit(1);
    }
    gtk::main();
    spice::stop(&session);
    let _ = std::fs::remove_file(&socket);
}
