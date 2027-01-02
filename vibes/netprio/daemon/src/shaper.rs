//! Sorts the packets of one network device into an HTB class per program. Downloads take a detour through a virtual
//! device, since Linux can only queue what leaves a device.

use std::collections::{HashMap, HashSet};
use std::fmt::Write as _;
use std::io::Write as _;
use std::net::{IpAddr, Ipv4Addr, Ipv6Addr};
use std::process::{Command, Stdio};

use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::Result;
use crate::kernel::Kernel;
use crate::netlink;

pub const UNLIMITED: u64 = 10_000_000_000;
/// The slots count from 1.
pub const SLOTS: u32 = 1000;

const IFB: &str = "netprio0";
/// "NP". Nobody else uses this number, so whatever has it was left behind by us. It is also in bpf/netprio.rs.
const HANDLE: u32 = 0x4e50;
const ICMP: u32 = 3;
const DEFAULT: u32 = 4;
/// Holds the programs that yield to other devices.
const YIELDING: u32 = 5;
const FIRST_APP: u32 = 0x10;

const LAN: [&str; 12] = [
    "0.0.0.0/8",
    "10.0.0.0/8",
    "127.0.0.0/8",
    "169.254.0.0/16",
    "172.16.0.0/12",
    "192.168.0.0/16",
    "224.0.0.0/4",
    "255.255.255.255/32",
    "::1/128",
    "fc00::/7",
    "fe80::/10",
    "ff00::/8",
];

pub type Network = (Ipv6Addr, u32);

#[derive(Clone, Copy, PartialEq, Eq, Debug, Default, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Priority {
    Critical,
    High,
    #[default]
    Normal,
    Low,
}

impl Priority {
    fn level(self) -> u32 {
        match self {
            Self::Critical => 1,
            Self::High => 2,
            Self::Normal => 3,
            Self::Low => 4,
        }
    }

    /// The speed a program gets in any case, even while a more important one could use up the whole line.
    fn guaranteed(self, line: u64) -> u64 {
        // On a fast line, and before the speed is known, a few percent would be far more than anybody needs.
        match self {
            Self::Critical => (line / 10).clamp(1_000_000, 20_000_000),
            Self::High => (line / 10).clamp(256_000, 20_000_000),
            Self::Normal => (line / 20).clamp(128_000, 10_000_000),
            Self::Low => 48_000,
        }
    }
}

fn execute(program: &str, args: &str, input: Option<&str>) -> Result<String> {
    let mut child = Command::new(program)
        .args(args.split_whitespace())
        .stdin(if input.is_some() { Stdio::piped() } else { Stdio::null() })
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|problem| format!("{program}: {problem}"))?;
    if let (Some(input), Some(mut pipe)) = (input, child.stdin.take()) {
        pipe.write_all(input.as_bytes())?;
    }
    let done = child.wait_with_output()?;
    if !done.status.success() {
        return Err(format!("{program} {args}: {}", String::from_utf8_lossy(&done.stderr).trim()).into());
    }
    Ok(String::from_utf8_lossy(&done.stdout).into_owned())
}

fn run(program: &str, args: &str) -> Result<String> {
    execute(program, args, None)
}

fn query(program: &str, args: &str) -> Vec<Value> {
    run(program, args).ok().and_then(|text| serde_json::from_str(&text).ok()).unwrap_or_default()
}

fn burst(rate: u64) -> u64 {
    (rate / 8 / 500).max(16_000)
}

#[derive(Clone, Copy, PartialEq)]
struct Class {
    priority: Priority,
    /// Download and upload.
    limits: [Option<u64>; 2],
    level: u32,
    yields: bool,
}

impl Class {
    fn line(&self, name: &str, way: usize, minor: u32, line: u64) -> String {
        let limit = self.limits[way];
        let ceiling = limit.unwrap_or(UNLIMITED);
        let rate = self.priority.guaranteed(line).min(ceiling);
        let cburst = limit.map_or(200_000, burst);
        let parent = if self.yields { YIELDING } else { 1 };
        format!(
            "class replace dev {name} parent {HANDLE:x}:{parent:x} classid {HANDLE:x}:{minor:x} htb rate {rate} ceil {ceiling} \
             burst 16000 cburst {cburst} prio {} quantum 6000\n",
            self.level
        )
    }
}

pub struct Shaper {
    pub kernel: Kernel,
    pub device: Option<String>,
    applied: HashMap<u32, Class>,
    rates: [u64; 2],
    /// What critical programs use at the moment. The guaranteed shares only come out of the rest.
    pub critical: [u64; 2],
    /// The line speeds the guaranteed shares were calculated with.
    basis: [u64; 2],
    /// What the programs that yield to other devices may use together.
    leftover: [u64; 2],
    networks: HashSet<Network>,
}

impl Shaper {
    pub fn new() -> Result<Self> {
        cleanup();
        let mut kernel = Kernel::load()?;
        for network in LAN {
            kernel.add_network(parse_network(network).ok_or(network)?)?;
        }
        Ok(Self {
            kernel,
            device: None,
            applied: HashMap::new(),
            rates: [0; 2],
            critical: [0; 2],
            basis: [0; 2],
            leftover: [0; 2],
            networks: HashSet::new(),
        })
    }

    pub fn detach(&mut self) {
        if self.device.take().is_some_and(|device| release(&device)) {
            remove_ifb();
        }
        self.kernel.detach();
        self.applied.clear();
        self.rates = [0; 2];
        self.basis = [0; 2];
        self.leftover = [0; 2];
    }

    pub fn attach(&mut self, device: &str, rates: [f64; 2]) -> Result<()> {
        self.detach();
        if exists(IFB) {
            // Some device could not be released before, not necessarily this one.
            cleanup();
        }
        self.device = Some(device.to_owned());
        self.set_up(device, rates).inspect_err(|_| self.detach())
    }

    fn set_up(&mut self, device: &str, rates: [f64; 2]) -> Result<()> {
        run("ip", &format!("link add {IFB} txqueuelen 1000 type ifb"))?;
        run("ip", &format!("link set {IFB} up"))?;
        let mut lines = String::new();
        for name in [IFB, device] {
            writeln!(lines, "qdisc replace dev {name} root handle {HANDLE:x}: htb default {DEFAULT:x}")?;
        }
        writeln!(
            lines,
            "class replace dev {device} parent {HANDLE:x}: classid {HANDLE:x}:2 htb rate {UNLIMITED} burst 200k quantum 60000"
        )?;
        writeln!(lines, "qdisc replace dev {device} parent {HANDLE:x}:2 fq_codel")?;
        execute("tc", "-batch -", Some(&lines))?;
        self.set_rates(rates)?;
        self.set_leftover(None)?;
        self.write_class(ICMP, Class { priority: Priority::Critical, limits: [None; 2], level: 0, yields: false })?;
        self.write_class(
            DEFAULT,
            Class { priority: Priority::Normal, limits: [None; 2], level: Priority::Normal.level(), yields: false },
        )?;

        self.kernel.attach(device)?;
        run("tc", &format!("qdisc replace dev {device} clsact"))?;
        let redirect = format!("matchall action mirred egress redirect dev {IFB}");
        run("tc", &format!("filter add dev {device} ingress protocol all pref 50 {redirect}"))?;
        Ok(())
    }

    /// Whether everything is still in place. A device that vanished and came back has lost it all.
    pub fn intact(&self) -> bool {
        let Some(device) = &self.device else { return false };
        let shaped = |name: &str| owned_root(&query("tc", &format!("-j qdisc show dev {name}")));
        shaped(device) && shaped(IFB) && filters(device).is_ok_and(|filters| filters.contains(IFB))
    }

    pub fn set_rates(&mut self, rates: [f64; 2]) -> Result<()> {
        let Some(device) = &self.device else { return Ok(()) };
        let mut lines = String::new();
        let mut fresh = self.rates;
        let mut basis = self.basis;
        for (way, name) in [IFB, device].into_iter().enumerate() {
            let rate = rates[way] as u64;
            // Every change costs a call of tc, and nobody notices half a percent.
            if rate.abs_diff(self.rates[way]) as f64 > 0.005 * rates[way] {
                fresh[way] = rate;
                let burst = burst(rate);
                writeln!(
                    lines,
                    "class replace dev {name} parent {HANDLE:x}: classid {HANDLE:x}:1 htb rate {rate} ceil {rate} \
                     burst {burst} cburst {burst} quantum 60000"
                )?;
            }
            let rest = fresh[way].saturating_sub(self.critical[way]).max(fresh[way] / 20);
            if rest.abs_diff(basis[way]) > basis[way] / 5 {
                basis[way] = rest;
                self.applied.iter().for_each(|(minor, class)| lines += &class.line(name, way, *minor, basis[way]));
            }
        }
        if !lines.is_empty() {
            execute("tc", "-batch -", Some(&lines))?;
            self.rates = fresh;
            self.basis = basis;
        }
        Ok(())
    }

    pub fn set_leftover(&mut self, leftover: Option<[f64; 2]>) -> Result<()> {
        let Some(device) = &self.device else { return Ok(()) };
        let leftover = leftover.map_or([UNLIMITED; 2], |leftover| leftover.map(|rate| rate as u64));
        let mut lines = String::new();
        let mut fresh = self.leftover;
        for (way, name) in [IFB, device].into_iter().enumerate() {
            if leftover[way].abs_diff(self.leftover[way]) > self.leftover[way] / 50 {
                fresh[way] = leftover[way];
                let (rate, burst) = (leftover[way], burst(leftover[way]));
                writeln!(
                    lines,
                    "class replace dev {name} parent {HANDLE:x}:1 classid {HANDLE:x}:{YIELDING:x} htb rate 48000 \
                     ceil {rate} burst 16000 cburst {burst} quantum 6000"
                )?;
            }
        }
        if !lines.is_empty() {
            execute("tc", "-batch -", Some(&lines))?;
            self.leftover = fresh;
        }
        Ok(())
    }

    /// limits: download and upload.
    pub fn set_class(&mut self, slot: u32, priority: Priority, limits: [Option<u64>; 2], yields: bool) -> Result<()> {
        self.write_class(FIRST_APP + slot, Class { priority, limits, level: priority.level(), yields })?;
        self.kernel.set_class(slot, Some(HANDLE << 16 | (FIRST_APP + slot)))
    }

    fn write_class(&mut self, minor: u32, class: Class) -> Result<()> {
        let Some(device) = &self.device else { return Ok(()) };
        if self.applied.get(&minor) == Some(&class) {
            return Ok(());
        }
        // A class cannot move below another one.
        if self.applied.get(&minor).is_some_and(|before| before.yields != class.yields) {
            self.applied.remove(&minor);
            for name in [IFB, device] {
                let _ = run("tc", &format!("class del dev {name} classid {HANDLE:x}:{minor:x}"));
            }
        }
        let mut lines = String::new();
        for (way, name) in [IFB, device].into_iter().enumerate() {
            lines += &class.line(name, way, minor, self.basis[way]);
            if !self.applied.contains_key(&minor) {
                writeln!(lines, "qdisc replace dev {name} parent {HANDLE:x}:{minor:x} fq_codel flows 128")?;
            }
        }
        execute("tc", "-batch -", Some(&lines))?;
        self.applied.insert(minor, class);
        Ok(())
    }

    pub fn remove_class(&mut self, slot: u32) -> Result<()> {
        self.kernel.set_class(slot, None)?;
        let minor = FIRST_APP + slot;
        if let (Some(_), Some(device)) = (self.applied.remove(&minor), &self.device) {
            let lines = [IFB, device].map(|name| format!("class del dev {name} classid {HANDLE:x}:{minor:x}\n"));
            execute("tc", "-batch -", Some(&lines.concat()))?;
        }
        Ok(())
    }

    /// The slots whose packets have to wait at the moment, for download and upload.
    pub fn waiting(&self) -> Result<[HashSet<u32>; 2]> {
        let Some(device) = &self.device else { return Ok(Default::default()) };
        let slots = |name| -> Result<HashSet<u32>> {
            let classes = netlink::waiting_classes(name, HANDLE)?;
            Ok(classes.into_iter().filter_map(|class| (class & 0xffff).checked_sub(FIRST_APP)).collect())
        };
        Ok([slots(IFB)?, slots(device)?])
    }

    pub fn set_networks(&mut self, networks: HashSet<Network>) -> Result<()> {
        for network in self.networks.difference(&networks) {
            self.kernel.remove_network(*network);
        }
        for network in networks.difference(&self.networks) {
            self.kernel.add_network(*network)?;
        }
        self.networks = networks;
        Ok(())
    }
}

fn owned_root(qdiscs: &[Value]) -> bool {
    qdiscs.iter().any(|qdisc| qdisc["root"] == true && qdisc["handle"] == format!("{HANDLE:x}:"))
}

fn filters(device: &str) -> Result<String> {
    Ok(run("tc", &format!("filter show dev {device} ingress"))?
        + &run("tc", &format!("filter show dev {device} egress"))?)
}

/// Also finds a redirection whose target is gone. It drops everything that arrives.
fn holds_redirection(filters: &str) -> bool {
    filters.contains(IFB) || filters.contains("pref 50 matchall") && filters.contains("Redirect to device *")
}

fn exists(device: &str) -> bool {
    std::path::Path::new("/sys/class/net").join(device).exists()
}

/// False if the device may still redirect its downloads.
fn release(device: &str) -> bool {
    if filters(device).is_ok_and(|filters| holds_redirection(&filters)) {
        let _ = run("tc", &format!("filter del dev {device} ingress pref 50"));
        if filters(device).is_ok_and(|filters| filters.trim().is_empty()) {
            let _ = run("tc", &format!("qdisc del dev {device} clsact"));
        }
    }
    if owned_root(&query("tc", &format!("-j qdisc show dev {device}"))) {
        let _ = run("tc", &format!("qdisc del dev {device} root"));
    }
    !exists(device) || filters(device).is_ok_and(|filters| !holds_redirection(&filters))
}

/// Without this device a redirection would lead nowhere, so it may only go after all of them.
fn remove_ifb() {
    if exists(IFB) {
        let _ = run("ip", &format!("link del {IFB}"));
    }
}

/// Removes everything a daemon left behind that could not do it itself.
pub fn cleanup() {
    let links = query("ip", "-j link");
    let names = links.iter().filter_map(|link| link["ifname"].as_str()).filter(|name| *name != IFB);
    if names.map(release).fold(!links.is_empty(), |all, released| all && released) {
        remove_ifb();
    }
}

/// The device that leads to the internet; with a VPN that is the tunnel.
pub fn uplink() -> Option<String> {
    ["1.1.1.1", "2606:4700:4700::1111"].iter().find_map(|target| {
        let routes = query("ip", &format!("-j route get {target}"));
        routes.first()?["dev"].as_str().filter(|device| *device != "lo").map(str::to_owned)
    })
}

/// The router of the home network, also while a VPN is connected.
pub fn gateway() -> Option<Ipv4Addr> {
    let routes = query("ip", "-j -4 route show default");
    routes.iter().find_map(|route| route["gateway"].as_str()?.parse().ok())
}

/// Everything as IPv6, the way the kernel part looks it up.
fn parse_network(text: &str) -> Option<Network> {
    let (address, bits) = text.split_once('/').unwrap_or((text, ""));
    match address.parse().ok()? {
        IpAddr::V4(address) => {
            Some((address.to_ipv6_mapped(), 96 + if bits.is_empty() { 32 } else { bits.parse().ok()? }))
        }
        IpAddr::V6(address) => Some((address, if bits.is_empty() { 128 } else { bits.parse().ok()? })),
    }
}

fn is_local(route: &Value) -> bool {
    let indirect = ["gateway", "via", "nexthops"].iter().any(|field| route.get(field).is_some());
    // Routes added by hand or by a VPN lead to the internet even without a gateway.
    !indirect && matches!(route["protocol"].as_str(), Some("kernel" | "ra" | "dhcp"))
}

pub fn local_networks(device: &str) -> HashSet<Network> {
    let builtin: HashSet<Network> = LAN.iter().filter_map(|network| parse_network(network)).collect();
    [("-4", 96 + 8), ("-6", 48)]
        .into_iter()
        .flat_map(|(version, shortest)| {
            query("ip", &format!("-j {version} route show dev {device}"))
                .into_iter()
                .filter(is_local)
                .filter_map(|route| parse_network(route["dst"].as_str()?))
                .filter(move |(_, bits)| *bits >= shortest)
        })
        .filter(|network| !builtin.contains(network))
        .collect()
}

pub fn is_tunnel(device: &str) -> bool {
    const ETHERNET: &str = "1";
    std::fs::read_to_string(format!("/sys/class/net/{device}/type")).is_ok_and(|kind| kind.trim() != ETHERNET)
}

pub fn link_speed(device: &str) -> f64 {
    let speed = std::fs::read_to_string(format!("/sys/class/net/{device}/speed")).unwrap_or_default();
    speed.trim().parse().ok().filter(|speed| *speed > 0.0).unwrap_or(1000.0) * 1e6
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn reads_networks() {
        assert_eq!(parse_network("192.168.0.0/16"), Some(("::ffff:192.168.0.0".parse().unwrap(), 112)));
        assert_eq!(parse_network("192.168.1.5"), Some(("::ffff:192.168.1.5".parse().unwrap(), 128)));
        assert_eq!(parse_network("fe80::/10"), Some(("fe80::".parse().unwrap(), 10)));
        assert_eq!(parse_network("default"), None);
        assert!(LAN.iter().all(|network| parse_network(network).is_some()));
    }

    #[test]
    fn guarantees_follow_the_line_and_the_priority() {
        for line in [0, 1_000_000, 20_000_000, 100_000_000, UNLIMITED] {
            let shares =
                [Priority::Low, Priority::Normal, Priority::High, Priority::Critical].map(|p| p.guaranteed(line));
            assert!(shares.is_sorted(), "{line}: {shares:?}");
        }
        assert_eq!(Priority::Normal.guaranteed(100_000_000), 5_000_000);
        let class = Class { priority: Priority::Normal, limits: [Some(1_000_000), None], level: 3, yields: false };
        assert!(class.line("a", 0, 0x11, 100_000_000).contains("rate 1000000 ceil 1000000 "));
        assert!(class.line("a", 1, 0x11, 100_000_000).contains("rate 5000000 ceil 10000000000 "));
    }

    #[test]
    fn only_direct_routes_are_local() {
        assert!(is_local(&json!({"dst": "203.0.113.0/24", "protocol": "kernel"})));
        assert!(!is_local(&json!({"dst": "0.0.0.0/1", "protocol": "static"})));
        assert!(!is_local(&json!({"dst": "10.0.0.0/8", "protocol": "dhcp", "gateway": "10.0.0.1"})));
    }
}
