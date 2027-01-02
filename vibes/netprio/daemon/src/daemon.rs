use std::collections::{BTreeSet, HashMap, HashSet, VecDeque};
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};
use std::os::linux::net::SocketAddrExt;
use std::os::unix::net::{SocketAddr, UnixDatagram};
use std::rc::Rc;
use std::time::{Duration, Instant};

use serde_json::{Map, Value, json};

use crate::autorate::Autorate;
use crate::clients::Clients;
use crate::focus::{Focus, Window};
use crate::kernel::FORWARDED;
use crate::neighbours::Neighbours;
use crate::netlink::{self, Changes};
use crate::pinger::Pinger;
use crate::programs::{Programs, executable, started};
use crate::router::Router;
use crate::shaper::{self, Priority, SLOTS, Shaper, UNLIMITED};
use crate::store::{Rule, Store};
use crate::{Options, Result, explain};

const TICK: Duration = Duration::from_millis(250);
const HISTORY: usize = 300;
const FORGET_AFTER: Duration = Duration::from_secs(600);
const SYSTEM: &str = "#system";
const CONTAINERS: &str = "#containers";

struct App {
    name: String,
    slot: u32,
    pids: HashSet<u32>,
    now: [u64; 2],
    rate: [u64; 2],
    unsaved: [u64; 2],
    history: History,
    /// One bit for each of the last eight ticks, set if packets had to wait.
    waited: [u8; 2],
    /// How much slower than the whole line it is because of the rules, from 0 to 1.
    slowed: [Option<f64>; 2],
    active: Instant,
    seen: Option<Instant>,
}

struct Process {
    app: Rc<str>,
    started: Option<u64>,
    executable: String,
    counted: [u64; 2],
}

/// Speeds of the last five minutes, one per second.
struct History(VecDeque<[u64; 2]>);

impl History {
    fn new() -> Self {
        Self([[0; 2]; HISTORY].into())
    }

    fn add(&mut self, rate: [u64; 2]) {
        self.0.pop_front();
        self.0.push_back(rate);
    }

    fn recent(&self, way: usize) -> f64 {
        self.0.iter().rev().take(3).map(|rate| rate[way] as f64).sum::<f64>() / 3.0
    }
}

/// Tells systemd that the daemon is ready or still alive.
struct Systemd(Option<(UnixDatagram, SocketAddr)>);

impl Systemd {
    fn new() -> Self {
        Self(std::env::var("NOTIFY_SOCKET").ok().and_then(|path| {
            let address = match path.strip_prefix('@') {
                Some(name) => SocketAddr::from_abstract_name(name),
                None => SocketAddr::from_pathname(&path),
            };
            Some((UnixDatagram::unbound().ok()?, address.ok()?))
        }))
    }

    fn tell(&self, message: &str) {
        if let Some((socket, address)) = &self.0 {
            let _ = socket.send_to_addr(message.as_bytes(), address);
        }
    }
}

pub struct Daemon {
    options: Options,
    programs: Programs,
    store: Store,
    shaper: Shaper,
    clients: Clients,
    pinger: Pinger,
    changes: Changes,
    changed: bool,
    /// Numbers of the ticks before and after which the internet connection is checked again.
    check_not_before: u64,
    check_due: u64,
    focus: Focus,
    focused_window: Option<Window>,
    focused_app: Option<String>,
    apps: HashMap<Rc<str>, App>,
    processes: HashMap<u32, Process>,
    /// Sockets without a process, such as those of the kernel.
    strangers: HashSet<u64>,
    free: Vec<u32>,
    autorate: Option<Autorate>,
    router: Option<Router>,
    /// Whether the router has ever answered.
    router_known: bool,
    /// When to ask it again at the earliest, and until when its numbers are needed, in seconds since the start.
    ask_after: f64,
    needed_until: f64,
    /// The modem may have got a new speed by then.
    ask_before: f64,
    /// What fits through the line according to the modem.
    modem_speed: [Option<f64>; 2],
    neighbours: Neighbours,
    leftover: Option<[f64; 2]>,
    /// The speed of all programs that yield to other devices.
    yielding: [u64; 2],
    total: [u64; 2],
    /// The total at the last tick.
    measured: [u64; 2],
    /// Rules that could not be applied have to be tried again.
    stale: bool,
    total_history: History,
    /// The speeds of the other devices, where known.
    others_history: VecDeque<Option<[u64; 2]>>,
    begin: Instant,
}

/// Receives SIGTERM and SIGINT as something that can be waited for.
fn stop_signals() -> Result<OwnedFd> {
    unsafe {
        let mut signals: libc::sigset_t = std::mem::zeroed();
        libc::sigemptyset(&mut signals);
        libc::sigaddset(&mut signals, libc::SIGTERM);
        libc::sigaddset(&mut signals, libc::SIGINT);
        let fd = libc::signalfd(-1, &signals, libc::SFD_CLOEXEC);
        if fd < 0 || libc::sigprocmask(libc::SIG_BLOCK, &signals, std::ptr::null_mut()) < 0 {
            return Err(std::io::Error::last_os_error().into());
        }
        Ok(OwnedFd::from_raw_fd(fd))
    }
}

fn attempt(job: &str, result: Result<()>) {
    if let Err(problem) = result {
        warn!("{job}: {}", explain(&*problem));
    }
}

fn limit(value: &Value, lowest: u64) -> Result<u64> {
    let number = value.as_f64().ok_or_else(|| format!("{value} is not a speed"))?;
    Ok((number.max(0.0) as u64).clamp(lowest, UNLIMITED))
}

fn flag(value: &Value) -> Result<bool> {
    value.as_bool().ok_or_else(|| format!("{value} is neither true nor false").into())
}

/// A program that has the line to itself is only as slow as the line, so that does not count.
fn slowdown(waited: u8, rate: f64, whole: f64, line: f64, ceiling: f64) -> Option<f64> {
    let held = ceiling < 0.9 * line || rate < 0.9 * whole;
    (waited.count_ones() > 4 && held && rate < line).then(|| 1.0 - rate / line)
}

fn shorten(text: &str) -> String {
    text.chars().take(200).collect()
}

impl Daemon {
    pub fn new(options: Options) -> Result<Self> {
        let mut daemon = Self {
            programs: Programs::new(&options.home),
            store: Store::new(&options.state)?,
            // Before the first look at the network, so that no change in between goes unnoticed.
            changes: Changes::new()?,
            shaper: Shaper::new()?,
            clients: Clients::listen(&options.socket, options.uid)?,
            pinger: Pinger::new()?,
            changed: true,
            check_not_before: 0,
            check_due: 0,
            focus: Focus::new(options.uid),
            focused_window: None,
            focused_app: None,
            apps: HashMap::new(),
            processes: HashMap::new(),
            strangers: HashSet::new(),
            free: (1..=SLOTS).rev().collect(),
            autorate: None,
            router: None,
            router_known: false,
            ask_after: 0.0,
            needed_until: 0.0,
            ask_before: 0.0,
            modem_speed: [None; 2],
            neighbours: Neighbours::new(false),
            leftover: None,
            yielding: [0; 2],
            total: [0; 2],
            measured: [0; 2],
            stale: false,
            total_history: History::new(),
            others_history: [None; HISTORY].into(),
            begin: Instant::now(),
            options,
        };
        for (pid, key, name) in [(FORWARDED, CONTAINERS, "Docker & VMs"), (0, SYSTEM, "System")] {
            let app = daemon.app(key, name)?;
            daemon.shaper.kernel.set_process(pid, daemon.apps[&app].slot)?;
            daemon.apps.get_mut(&app).unwrap().pids.insert(pid);
            daemon.processes.insert(pid, Process { app, started: None, executable: String::new(), counted: [0; 2] });
        }
        Ok(daemon)
    }

    fn app(&mut self, key: &str, name: &str) -> Result<Rc<str>> {
        if let Some((key, _)) = self.apps.get_key_value(key) {
            return Ok(key.clone());
        }
        let key: Rc<str> = key.into();
        let app = App {
            name: name.to_owned(),
            slot: self.free.pop().unwrap_or(0),
            pids: HashSet::new(),
            now: [0; 2],
            rate: [0; 2],
            unsaved: [0; 2],
            history: History::new(),
            waited: [0; 2],
            slowed: [None; 2],
            active: Instant::now(),
            seen: None,
        };
        self.apps.insert(key.clone(), app);
        attempt("new program", self.apply(&key));
        Ok(key)
    }

    fn priority(&self, key: &str, rule: &Rule) -> Priority {
        let focused = self.store.settings.focus && self.focused_app.as_deref() == Some(key);
        if focused && rule.priority != Priority::Critical { Priority::High } else { rule.priority }
    }

    fn yields(&self, key: &str, rule: &Rule) -> bool {
        rule.yields.unwrap_or(true)
            && !rule.blocked
            && self.store.settings.enabled
            && self.priority(key, rule) == Priority::Low
    }

    fn apply(&mut self, key: &str) -> Result<()> {
        let slot = self.apps.get(key).map_or(0, |app| app.slot);
        if slot == 0 {
            return Ok(());
        }
        let rule = self.store.rule(key);
        let result = if !self.store.settings.enabled {
            self.shaper.set_class(slot, Priority::Normal, [None; 2], false)
        } else if rule.blocked {
            self.shaper.kernel.block(slot)
        } else {
            self.shaper.set_class(slot, self.priority(key, &rule), [rule.down, rule.up], self.yields(key, &rule))
        };
        self.stale |= result.is_err();
        result
    }

    fn apply_all(&mut self) -> Result<()> {
        self.stale = false;
        let keys: Vec<Rc<str>> = self.apps.keys().cloned().collect();
        keys.iter().map(|key| self.apply(key)).fold(Ok(()), Result::and)
    }

    fn identify(&mut self, pid: u32, comm: &str) -> Result<()> {
        let (started, executable) = (started(pid), executable(pid));
        let found = self.programs.identify(pid, comm);
        let app = self.app(&found.key, &found.name)?;
        let previous = self.processes.remove(&pid);
        if let Some(app) = previous.as_ref().and_then(|process| self.apps.get_mut(&process.app)) {
            app.pids.remove(&pid);
        }
        let entry = self.apps.get_mut(&app).unwrap();
        entry.pids.insert(pid);
        let slot = entry.slot;
        let counted = previous.map_or([0; 2], |process| process.counted);
        self.processes.insert(pid, Process { app, started, executable, counted });
        self.shaper.kernel.set_process(pid, slot)
    }

    fn forget(&mut self, pid: u32) {
        self.shaper.kernel.forget_process(pid);
        if let Some(process) = self.processes.remove(&pid)
            && let Some(app) = self.apps.get_mut(&process.app)
        {
            app.pids.remove(&pid);
        }
    }

    fn count(&mut self, pid: u32, counted: [u64; 2]) {
        let mut process = self.processes.get_mut(&pid);
        let before = process.as_ref().map_or([0; 2], |process| process.counted);
        // A smaller number means the kernel had dropped the entry to make room.
        let gained = [0, 1].map(|way| counted[way].checked_sub(before[way]).unwrap_or(counted[way]));
        if let Some(process) = &mut process {
            process.counted = counted;
        } else {
            self.shaper.kernel.forget_traffic(pid);
        }
        if gained == [0; 2] {
            return;
        }
        let key = process.as_ref().map_or(SYSTEM, |process| &process.app);
        let Some(app) = self.apps.get_mut(key) else { return };
        for way in [0, 1] {
            app.now[way] += gained[way];
            app.unsaved[way] += gained[way];
            self.total[way] += gained[way];
        }
        app.active = Instant::now();
        app.seen = Some(app.active);
    }

    fn count_all(&mut self) -> Result<()> {
        for (pid, counted) in self.shaper.kernel.traffic()? {
            self.count(pid, counted);
        }
        Ok(())
    }

    fn welcome(&mut self) {
        while let Some(pid) = self.shaper.kernel.next_arrival() {
            self.meet(pid);
        }
    }

    fn meet(&mut self, pid: u32) {
        if !self.processes.contains_key(&pid)
            && let Some(comm) = self.shaper.kernel.process_name(pid)
        {
            let result = self.identify(pid, &comm);
            attempt("new process", result);
        }
    }

    fn look_after_processes(&mut self) -> Result<()> {
        if self.stale {
            attempt("rules", self.apply_all());
        }
        // Should a wake-up ever have been missed.
        for pid in self.shaper.kernel.processes() {
            self.meet(pid);
        }
        let mut gone = Vec::new();
        let mut replaced = Vec::new();
        for (pid, process) in self.processes.iter().filter(|(pid, _)| ![0, FORWARDED].contains(*pid)) {
            let now = started(*pid);
            if now.is_none() || now != process.started {
                gone.push(*pid);
            } else if executable(*pid) != process.executable {
                replaced.push(*pid);
            }
        }
        if !gone.is_empty() {
            self.count_all()?;
        }
        gone.into_iter().for_each(|pid| self.forget(pid));
        for pid in replaced {
            self.identify(pid, "")?;
        }

        let idle = |key: &Rc<str>, app: &App| {
            app.pids.is_empty()
                && app.active.elapsed() > FORGET_AFTER
                && app.unsaved == [0; 2]
                && self.focused_app.as_deref() != Some(key)
        };
        let idle: Vec<Rc<str>> =
            self.apps.iter().filter(|(key, app)| idle(key, app)).take(50).map(|(key, _)| key.clone()).collect();
        for key in idle {
            let slot = self.apps.remove(&key).map_or(0, |app| app.slot);
            if slot != 0 {
                self.free.push(slot);
                self.shaper.remove_class(slot)?;
            }
        }
        Ok(())
    }

    /// Finds the owners of sockets the kernel part does not know: older ones, accepted connections, and those that
    /// outlived the process that created them.
    fn look_for_sockets(&mut self) -> Result<()> {
        let current = netlink::sockets()?;
        self.strangers.retain(|cookie| current.contains_key(cookie));
        let kernel = &self.shaper.kernel;
        let missing: Vec<(u64, u32)> = current
            .into_iter()
            .filter(|(cookie, _)| {
                let owned = || kernel.socket_owner(*cookie).is_some_and(|pid| self.processes.contains_key(&pid));
                !self.strangers.contains(cookie) && !owned()
            })
            .collect();
        if missing.is_empty() {
            return Ok(());
        }
        let owners = netlink::owners(missing.iter().map(|(_, inode)| *inode).collect());
        for (cookie, inode) in missing {
            let Some(pid) = owners.get(&inode) else {
                self.strangers.insert(cookie);
                continue;
            };
            self.shaper.kernel.set_socket_owner(cookie, *pid)?;
            if !self.processes.contains_key(pid) {
                self.identify(*pid, "")?;
            }
        }
        Ok(())
    }

    fn rates(&self) -> [f64; 2] {
        let settings = &self.store.settings;
        match &self.autorate {
            _ if !settings.enabled => [UNLIMITED as f64; 2],
            Some(autorate) if settings.auto => [0, 1].map(|way| autorate.directions[way].limit()),
            _ => [settings.down as f64, settings.up as f64],
        }
    }

    fn look_for_uplink(&mut self) -> Result<()> {
        let device = shaper::uplink();
        let moved = device != self.shaper.device;
        if !moved && device.is_some() && !self.shaper.intact() {
            warn!("the traffic rules of {} are gone, setting them up again", device.as_deref().unwrap_or_default());
        } else if !moved {
            return self.look_for_networks();
        } else {
            log!(6, "internet connection: {}", device.as_deref().unwrap_or("none"));
        }
        self.remember_speed();
        self.shaper.detach();
        self.pinger.forget();
        self.autorate = None;
        if let Some(device) = device {
            self.neighbours = Neighbours::new(shaper::is_tunnel(&device));
            let learned = self.store.learned.get(&device).copied().unwrap_or_default();
            self.autorate = Some(Autorate::new(learned, shaper::link_speed(&device)));
            // First, so that nothing in the home network is slowed down meanwhile.
            self.shaper.set_networks(shaper::local_networks(&device))?;
            self.shaper.attach(&device, self.rates())?;
            self.apply_all()?;
        }
        self.look_for_router()
    }

    fn look_for_router(&mut self) -> Result<()> {
        let address = shaper::gateway();
        if address != self.router.as_ref().map(|router| router.address) {
            self.router = address.map(Router::new).transpose()?;
            self.router_known = false;
            self.ask_after = 0.0;
            self.modem_speed = [None; 2];
            self.neighbours.forget();
        }
        Ok(())
    }

    /// Keeps the speed of the other devices and the limit for the programs that yield to them up to date.
    fn look_after_neighbours(&mut self) -> Result<()> {
        let now = self.begin.elapsed().as_secs_f64();
        self.neighbours.note(now, self.total);
        let needed = now < self.needed_until;
        let wanted = needed || !self.clients.is_empty();
        if let Some(router) = &mut self.router {
            match router.answer() {
                Some(Ok(report)) => {
                    self.router_known = true;
                    // The modem counts what its own protocol needs as well.
                    self.modem_speed = report.speed.map(|speed| speed.map(|speed| 0.95 * speed));
                    self.ask_before = now + 60.0;
                    if wanted {
                        self.neighbours.counted((report.at - self.begin).as_secs_f64(), report.counted);
                    }
                }
                Some(Err(problem)) => {
                    if self.router_known {
                        warn!("router: {problem}");
                    }
                    self.ask_after = now + if self.router_known { 30.0 } else { 60.0 };
                }
                None => {}
            }
            let due = wanted && self.neighbours.due(now) || !self.router_known || now >= self.ask_before;
            if due && !router.waiting && now >= self.ask_after {
                router.ask();
            }
        }
        if let Some(autorate) = &mut self.autorate {
            autorate.set_ceilings(self.modem_speed);
        }
        if !wanted || self.neighbours.outdated(now) {
            self.neighbours.forget();
        }
        self.leftover = self.neighbours.leftover(self.line()).filter(|_| needed);
        self.shaper.set_leftover(self.leftover)
    }

    /// The speed of the whole line, no matter who uses it.
    fn line(&self) -> [f64; 2] {
        let rates = self.rates();
        [0, 1].map(|way| {
            let measured = self.autorate.as_ref().filter(|_| self.store.settings.auto);
            let rate = measured.and_then(|autorate| autorate.directions[way].speed()).unwrap_or(rates[way]);
            rate.min(self.modem_speed[way].unwrap_or(f64::INFINITY))
        })
    }

    fn look_for_networks(&mut self) -> Result<()> {
        self.look_for_router()?;
        match self.shaper.device.clone() {
            Some(device) => self.shaper.set_networks(shaper::local_networks(&device)),
            None => Ok(()),
        }
    }

    fn remember_speed(&mut self) {
        if let (Some(device), Some(autorate)) = (&self.shaper.device, &self.autorate) {
            let known = [0, 1].map(|way| {
                let way = &autorate.directions[way];
                way.knee.map(|_| way.rate.round())
            });
            if known != [None; 2] {
                self.store.learned.insert(device.clone(), known);
            }
        }
    }

    fn follow_focus(&mut self) -> Result<()> {
        let window = self.focus.window();
        // Titles change all the time, and finding out the program takes a while.
        if window.map(|window| (window.pid, &window.app_id))
            == self.focused_window.as_ref().map(|window| (window.pid, &window.app_id))
        {
            return Ok(());
        }
        self.focused_window = window.cloned();
        let app = self.focused_window.as_ref().and_then(|window| {
            let known = |key: &str| self.apps.contains_key(key);
            self.programs.identify_window(window.pid, window.app_id.as_deref().unwrap_or(""), known)
        });
        if app != self.focused_app {
            let before = std::mem::replace(&mut self.focused_app, app.clone());
            for key in [before, app].into_iter().flatten() {
                self.apply(&key)?;
            }
        }
        Ok(())
    }

    fn tick(&mut self, number: u64, elapsed: f64) -> Result<()> {
        self.count_all()?;
        let before = std::mem::replace(&mut self.measured, self.total);
        attempt("neighbours", self.look_after_neighbours());
        let line = self.line();
        let Some(autorate) = self.autorate.as_mut().filter(|_| self.shaper.device.is_some()) else { return Ok(()) };
        if self.store.settings.enabled && self.store.settings.auto {
            self.pinger.lost().into_iter().for_each(|target| autorate.lost(target));
            let throughput = [0, 1].map(|way| (self.total[way] - before[way]) as f64 * 8.0 / elapsed);
            let yielding = [0, 1].map(|way| {
                self.leftover.is_some_and(|leftover| leftover[way] < 0.75 * line[way])
                    && self.yielding[way] as f64 * 2.0 > throughput[way]
            });
            autorate.update(throughput, yielding, self.begin.elapsed().as_secs_f64());
            if autorate.busy() || number.is_multiple_of(20) {
                self.pinger.send();
            }
        }
        self.shaper.set_rates(self.rates())
    }

    fn note_waiting(&mut self) -> Result<()> {
        if !self.store.settings.enabled {
            self.apps.values_mut().for_each(|app| app.waited = [0; 2]);
            return Ok(());
        }
        let waiting = self.shaper.waiting()?;
        for app in self.apps.values_mut() {
            for way in [0, 1] {
                app.waited[way] = app.waited[way] << 1 | waiting[way].contains(&app.slot) as u8;
            }
        }
        Ok(())
    }

    fn find_slowed(&mut self) {
        let line = self.line();
        let slowed: Vec<_> = (self.apps.iter())
            .map(|(key, app)| {
                let rule = self.store.rule(key);
                let leftover = self.leftover.filter(|_| self.yields(key, &rule));
                let slowed = [0, 1].map(|way| {
                    let limit = [rule.down, rule.up][way].map_or(f64::INFINITY, |limit| limit as f64);
                    let ceiling = leftover.map_or(limit, |leftover| limit.min(leftover[way]));
                    let whole = self.total_history.recent(way);
                    slowdown(app.waited[way], app.history.recent(way), whole, line[way], ceiling)
                });
                (key.clone(), if rule.blocked { [None; 2] } else { slowed })
            })
            .collect();
        for (key, slowed) in slowed {
            self.apps.get_mut(&key).unwrap().slowed = slowed;
        }
    }

    fn second(&mut self, elapsed: f64) {
        let mut whole = [0; 2];
        for app in self.apps.values_mut() {
            app.rate = app.now.map(|amount| (amount as f64 * 8.0 / elapsed) as u64);
            app.now = [0; 2];
            app.history.add(app.rate);
            whole = [whole[0] + app.rate[0], whole[1] + app.rate[1]];
        }
        self.total_history.add(whole);
        self.others_history.pop_front();
        self.others_history.push_back(self.neighbours.rate());
        self.find_slowed();
        self.shaper.critical = [0, 1].map(|way| {
            let critical = self.apps.iter().filter(|(key, _)| self.store.rule(key).priority == Priority::Critical);
            critical.map(|(_, app)| app.rate[way]).sum()
        });
        let yields = |key: &str| self.yields(key, &self.store.rule(key));
        self.yielding =
            [0, 1].map(|way| self.apps.iter().filter(|(key, _)| yields(key)).map(|(_, app)| app.rate[way]).sum());
        if self.yielding.iter().any(|rate| *rate > 300_000) {
            self.needed_until = self.begin.elapsed().as_secs_f64() + 15.0;
        }
        if !self.clients.is_empty() {
            let state = self.state(true);
            self.clients.broadcast(&state);
            self.clients.drop_dead();
        }
    }

    fn state(&self, second: bool) -> Value {
        let keys: BTreeSet<&str> =
            self.apps.keys().map(|key| &**key).chain(self.store.rules.keys().map(String::as_str)).collect();
        let span = Duration::from_secs(HISTORY as u64);
        let line = self.line();
        let yielding = self.leftover.is_some_and(|leftover| (0..2).any(|way| leftover[way] < 0.8 * line[way]));
        let apps: Vec<Value> = keys
            .into_iter()
            .map(|key| {
                let (app, rule) = (self.apps.get(key), self.store.rule(key));
                json!({
                    "key": key,
                    "name": rule.name.as_deref().or(app.map(|app| app.name.as_str())).unwrap_or(key),
                    "running": app.is_some_and(|app| !app.pids.is_empty()),
                    "focused": self.focused_app.as_deref() == Some(key),
                    "rate": app.map_or([0; 2], |app| app.rate),
                    "slowed": app.map_or([None; 2], |app| app.slowed),
                    "seen": app.and_then(|app| app.seen).is_some_and(|seen| seen.elapsed() < span),
                    "effective": self.priority(key, &rule),
                    "priority": rule.priority,
                    "down": rule.down,
                    "up": rule.up,
                    "blocked": rule.blocked,
                    "yields": rule.yields.unwrap_or(true),
                    "yielding": yielding && self.yields(key, &rule) && app.is_some_and(|app| app.rate[0] + app.rate[1] > 300_000),
                })
            })
            .collect();
        let attached = self.shaper.device.is_some();
        let autorate = self.autorate.as_ref().filter(|_| self.store.settings.auto);
        json!({
            "type": "state",
            "second": second,
            "settings": self.store.settings,
            "line": {
                "device": self.shaper.device,
                "router": self.router_known,
                "total": self.total_history.0.back(),
                "others": self.others_history.back(),
                "delay": autorate.filter(|autorate| autorate.busy()).and_then(|autorate| autorate.delay),
                "known": autorate.map_or([true; 2], |autorate| [0, 1].map(|way| autorate.directions[way].knee.is_some() || self.modem_speed[way].is_some())),
                "rates": if attached { self.rates().map(|rate| rate as u64) } else { [0; 2] },
            },
            "apps": apps,
        })
    }

    fn history(&self) -> Value {
        let apps: Map<String, Value> =
            self.apps.iter().map(|(key, app)| (key.to_string(), json!(app.history.0))).collect();
        json!({"type": "history", "total": self.total_history.0, "others": self.others_history, "apps": apps})
    }

    fn command(&mut self, line: &[u8]) -> Result<Option<Value>> {
        let message: Value = serde_json::from_slice(line)?;
        match message["cmd"].as_str() {
            Some("rule") => {
                self.change_rule(&message)?;
                self.store.save()?;
            }
            Some("settings") => {
                self.change_settings(&message)?;
                self.store.save()?;
            }
            Some("usage") => {
                self.save_usage()?;
                let period = message["period"].as_str().unwrap_or("today");
                let apps: Vec<Value> = (self.store.read_usage(period)?.into_iter())
                    .map(|(key, used)| json!({"key": key, "name": used.name, "down": used.down, "up": used.up}))
                    .collect();
                return Ok(Some(json!({"type": "usage", "period": period, "apps": apps})));
            }
            _ => return Err("unknown command".into()),
        }
        Ok(None)
    }

    fn change_rule(&mut self, message: &Value) -> Result<()> {
        let key = shorten(message["app"].as_str().ok_or("the program is missing")?);
        let mut rule = self.store.rule(&key);
        if let Some(priority) = message.get("priority") {
            rule.priority = serde_json::from_value(priority.clone())?;
        }
        for (field, limit_of) in [("down", &mut rule.down), ("up", &mut rule.up)] {
            if let Some(value) = message.get(field) {
                *limit_of = if value.is_null() { None } else { Some(limit(value, 8000)?) };
            }
        }
        if let Some(blocked) = message.get("blocked") {
            rule.blocked = flag(blocked)?;
        }
        if let Some(yields) = message.get("yields") {
            rule.yields = Some(flag(yields)?);
        }
        if rule.is_default() {
            self.store.rules.remove(&key);
        } else {
            let running = self.apps.get(&*key).map(|app| app.name.as_str());
            let name = rule.name.as_deref().or(running).or(message["name"].as_str()).unwrap_or(&key);
            rule.name = Some(shorten(name));
            self.store.rules.insert(key.clone(), rule);
        }
        self.apply(&key)
    }

    fn change_settings(&mut self, message: &Value) -> Result<()> {
        let mut settings = self.store.settings.clone();
        for (field, value) in message.as_object().into_iter().flatten() {
            match field.as_str() {
                "enabled" => settings.enabled = flag(value)?,
                "focus" => settings.focus = flag(value)?,
                "auto" => settings.auto = flag(value)?,
                "down" => settings.down = limit(value, 500_000)?,
                "up" => settings.up = limit(value, 500_000)?,
                _ => {}
            }
        }
        self.store.settings = settings;
        self.apply_all()?;
        self.shaper.set_rates(self.rates())
    }

    fn save_usage(&mut self) -> Result<()> {
        let used: Vec<_> = (self.apps.iter_mut())
            .filter(|(_, app)| app.unsaved != [0; 2])
            .map(|(key, app)| (key.to_string(), app.name.clone(), std::mem::take(&mut app.unsaved)))
            .collect();
        self.store.add_usage(used.into_iter())
    }

    fn save(&mut self) -> Result<()> {
        // A process may have taken over one of them just when nobody had it.
        self.strangers.clear();
        self.remember_speed();
        self.save_usage()?;
        self.store.save()
    }

    fn serve(&mut self) {
        for (number, line) in self.clients.commands() {
            match self.command(&line) {
                Ok(Some(answer)) => self.clients.answer(number, &answer),
                Ok(None) => {}
                Err(problem) => warn!("command: {problem}"),
            }
            let state = self.state(false);
            self.clients.broadcast(&state);
        }
        self.clients.drop_dead();
    }

    fn check_uplink(&mut self, number: u64) {
        if number < self.check_not_before || !self.changed && number < self.check_due {
            return;
        }
        self.changed = false;
        let result = self.look_for_uplink();
        self.changed |= result.is_err();
        self.check_not_before = number + if result.is_err() { 20 } else { 4 };
        self.check_due = number + if self.shaper.device.is_some() { 240 } else { 8 };
        attempt("internet connection", result);
    }

    /// Everything that happens regularly, four times a second.
    fn work(&mut self, number: u64, elapsed: f64) {
        self.check_uplink(number);
        type Job = (u64, u64, &'static str, fn(&mut Daemon) -> Result<()>);
        const JOBS: [Job; 3] = [
            (8, 2, "sockets", Daemon::look_for_sockets),
            (8, 5, "processes", Daemon::look_after_processes),
            (240, 239, "saving", Daemon::save),
        ];
        for (every, offset, name, job) in JOBS {
            if number % every == offset {
                attempt(name, job(self));
            }
        }
        attempt("traffic", self.tick(number, elapsed));
        attempt("queues", self.note_waiting());
        self.focus.connect();
    }

    pub fn run(mut self) -> Result<()> {
        let stop = stop_signals()?;
        let systemd = Systemd::new();
        let mut number = 0;
        let mut next = Instant::now();
        let (mut last, mut last_second) = (next - TICK, next);
        loop {
            let mut fds = Vec::with_capacity(8);
            let mut add = |fd, events| fds.push(libc::pollfd { fd, events, revents: 0 });
            add(stop.as_raw_fd(), libc::POLLIN);
            add(self.shaper.kernel.arrivals_fd(), libc::POLLIN);
            add(self.pinger.as_raw_fd(), libc::POLLIN);
            add(self.changes.as_raw_fd(), libc::POLLIN);
            add(self.focus.fd().unwrap_or(-1), libc::POLLIN);
            self.clients.poll(&mut add);
            netlink::wait(&mut fds, next.saturating_duration_since(Instant::now()));
            let ready: Vec<bool> = fds.iter().map(|fd| fd.revents != 0).collect();

            if ready[0] {
                break;
            }
            self.welcome();
            if ready[2] {
                while let Some((target, time)) = self.pinger.receive() {
                    if let Some(autorate) = &mut self.autorate {
                        autorate.answered(target, time);
                    }
                }
            }
            if ready[3] {
                self.changed |= self.changes.read();
            }
            if ready[4] {
                self.focus.read();
                attempt("focus", self.follow_focus());
            }
            if ready[6..].contains(&true) {
                self.serve();
            }
            if ready[5] {
                let greeting = [self.history(), self.state(false)];
                self.clients.accept(&greeting);
            }

            let now = Instant::now();
            if now < next {
                continue;
            }
            self.work(number, (now - last).as_secs_f64());
            last = now;
            next = (next + TICK).max(Instant::now());
            if number == 0 {
                systemd.tell("READY=1");
            }
            if number % 4 == 3 {
                self.second((now - last_second).as_secs_f64());
                last_second = now;
                systemd.tell("WATCHDOG=1");
            }
            number += 1;
        }
        attempt("saving", self.save());
        self.shaper.detach();
        let _ = std::fs::remove_file(&self.options.socket);
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_rules_and_other_programs_slow_down() {
        const NONE: f64 = f64::INFINITY;
        assert_eq!(slowdown(0xff, 25e6, 90e6, 100e6, NONE), Some(0.75));
        assert_eq!(slowdown(0xff, 10e6, 10e6, 100e6, 10e6), Some(0.9));
        assert_eq!(slowdown(0xff, 80e6, 81e6, 100e6, NONE), None);
        assert_eq!(slowdown(0b1001, 25e6, 90e6, 100e6, NONE), None);
    }
}
