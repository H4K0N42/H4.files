//! Asks the kernel about sockets, and listens for changes to devices and routes.

use std::collections::{HashMap, HashSet};
use std::fs;
use std::io::{self, Error};
use std::mem::{size_of, zeroed};
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd, RawFd};
use std::time::Duration;

use crate::programs::processes;

const HEADER: usize = 16;
const NLMSG_ERROR: u16 = 2;
const NLMSG_DONE: u16 = 3;
const SOCK_DIAG_BY_FAMILY: u16 = 20;
const DUMP: u16 = 0x301;

const RTM_NEWQDISC: u16 = 36;
const RTM_DELQDISC: u16 = 37;
const RTM_DELTFILTER: u16 = 45;
const RTM_GETACTION: u16 = 50;

/// All states except TIME_WAIT (6) and LISTEN (10), which carry no traffic of a process.
const STATES: u32 = !(1 << 6 | 1 << 10);

fn open(protocol: i32, groups: u32, nonblocking: bool) -> io::Result<OwnedFd> {
    let flags = libc::SOCK_RAW | libc::SOCK_CLOEXEC | if nonblocking { libc::SOCK_NONBLOCK } else { 0 };
    unsafe {
        let fd = libc::socket(libc::AF_NETLINK, flags, protocol);
        if fd < 0 {
            return Err(Error::last_os_error());
        }
        let fd = OwnedFd::from_raw_fd(fd);
        let mut address: libc::sockaddr_nl = zeroed();
        address.nl_family = libc::AF_NETLINK as u16;
        address.nl_groups = groups;
        let length = size_of::<libc::sockaddr_nl>() as u32;
        if libc::bind(fd.as_raw_fd(), (&raw const address).cast(), length) < 0 {
            return Err(Error::last_os_error());
        }
        Ok(fd)
    }
}

fn receive(fd: RawFd, buffer: &mut [u8]) -> io::Result<usize> {
    match unsafe { libc::recv(fd, buffer.as_mut_ptr().cast(), buffer.len(), 0) } {
        length if length >= 0 => Ok(length as usize),
        _ => Err(Error::last_os_error()),
    }
}

/// Kind and content of the messages in a buffer.
fn messages(mut data: &[u8]) -> impl Iterator<Item = (u16, &[u8])> {
    std::iter::from_fn(move || {
        let length = u32::from_ne_bytes(data.get(..4)?.try_into().ok()?) as usize;
        let kind = u16::from_ne_bytes(data.get(4..6)?.try_into().ok()?);
        let content = data.get(HEADER..length)?;
        data = data.get((length + 3) & !3..).unwrap_or(&[]);
        Some((kind, content))
    })
}

pub struct Changes(OwnedFd);

impl Changes {
    pub fn new() -> io::Result<Self> {
        let (link, tc, ipv4_route, ipv4_rule, ipv6_route, ipv6_rule) = (1, 1 << 3, 1 << 6, 1 << 7, 1 << 10, 1 << 18);
        let groups = link | tc | ipv4_route | ipv4_rule | ipv6_route | ipv6_rule;
        open(libc::NETLINK_ROUTE, groups, true).map(Self)
    }

    /// Whether something happened that can affect the shaped device.
    pub fn read(&mut self) -> bool {
        let mut relevant = false;
        let mut buffer = [0; 32768];
        loop {
            match receive(self.0.as_raw_fd(), &mut buffer) {
                Ok(0) => return relevant,
                Ok(length) => {
                    relevant |= messages(&buffer[..length]).any(|(kind, _)| match kind {
                        RTM_DELQDISC | RTM_DELTFILTER => true,
                        // Mostly our own changes.
                        RTM_NEWQDISC..=RTM_GETACTION => false,
                        _ => true,
                    });
                }
                Err(problem) => match problem.raw_os_error() {
                    Some(libc::EINTR) => {}
                    Some(libc::ENOBUFS) => relevant = true,
                    _ => return relevant,
                },
            }
        }
    }
}

impl AsRawFd for Changes {
    fn as_raw_fd(&self) -> RawFd {
        self.0.as_raw_fd()
    }
}

fn is_loopback(address: &[u8]) -> bool {
    const MAPPED: [u8; 12] = [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0xff, 0xff];
    address[0] == 127 && address[4..] == [0; 12]
        || address[..12] == MAPPED && address[12] == 127
        || address[..15] == [0; 15] && address[15] == 1
}

/// Cookies and inodes of the sockets that can have traffic with other machines.
pub fn sockets() -> io::Result<HashMap<u64, u32>> {
    let mut found = HashMap::new();
    let mut buffer = vec![0; 1 << 17];
    let fd = open(libc::NETLINK_SOCK_DIAG, 0, false)?;
    let patience = libc::timeval { tv_sec: 2, tv_usec: 0 };
    unsafe {
        let length = size_of::<libc::timeval>() as u32;
        libc::setsockopt(fd.as_raw_fd(), libc::SOL_SOCKET, libc::SO_RCVTIMEO, (&raw const patience).cast(), length);
    }
    for family in [libc::AF_INET, libc::AF_INET6] {
        for protocol in [libc::IPPROTO_TCP, libc::IPPROTO_UDP] {
            let mut request = [0; HEADER + 56];
            request[..4].copy_from_slice(&(HEADER as u32 + 56).to_ne_bytes());
            request[4..6].copy_from_slice(&SOCK_DIAG_BY_FAMILY.to_ne_bytes());
            request[6..8].copy_from_slice(&DUMP.to_ne_bytes());
            request[HEADER] = family as u8;
            request[HEADER + 1] = protocol as u8;
            request[HEADER + 4..HEADER + 8].copy_from_slice(&STATES.to_ne_bytes());
            if unsafe { libc::send(fd.as_raw_fd(), request.as_ptr().cast(), request.len(), 0) } < 0 {
                return Err(Error::last_os_error());
            }
            'dump: loop {
                let length = receive(fd.as_raw_fd(), &mut buffer)?;
                for (kind, message) in messages(&buffer[..length]) {
                    if kind == NLMSG_DONE || kind == NLMSG_ERROR {
                        break 'dump;
                    }
                    // inet_diag_msg: remote address at 24, cookie at 44, inode at 68.
                    if message.len() < 72 || is_loopback(&message[24..40]) {
                        continue;
                    }
                    let cookie = u64::from_ne_bytes(message[44..52].try_into().unwrap());
                    let inode = u32::from_ne_bytes(message[68..72].try_into().unwrap());
                    if inode != 0 {
                        found.insert(cookie, inode);
                    }
                }
            }
        }
    }
    Ok(found)
}

/// Finds the processes that hold the given socket inodes.
pub fn owners(mut wanted: HashSet<u32>) -> HashMap<u32, u32> {
    let mut found = HashMap::new();
    for pid in processes() {
        if wanted.is_empty() {
            break;
        }
        for entry in fs::read_dir(format!("/proc/{pid}/fd")).into_iter().flatten().flatten() {
            let Ok(target) = fs::read_link(entry.path()) else { continue };
            let inode =
                target.to_str().and_then(|target| target.strip_prefix("socket:[")?.strip_suffix(']')?.parse().ok());
            if let Some(inode) = inode.filter(|inode| wanted.remove(inode)) {
                found.insert(inode, pid);
            }
        }
    }
    found
}

pub fn wait(fds: &mut [libc::pollfd], timeout: Duration) {
    let timeout = libc::timespec { tv_sec: timeout.as_secs() as _, tv_nsec: timeout.subsec_nanos() as _ };
    if unsafe { libc::ppoll(fds.as_mut_ptr(), fds.len() as _, &timeout, std::ptr::null()) } < 0 {
        fds.iter_mut().for_each(|fd| fd.revents = 0);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn finds_the_owner_of_a_socket() {
        let socket = std::net::UdpSocket::bind("0.0.0.0:0").unwrap();
        let mut cookie = 0u64;
        let mut length = 8u32;
        unsafe {
            libc::getsockopt(
                socket.as_raw_fd(),
                libc::SOL_SOCKET,
                libc::SO_COOKIE,
                (&raw mut cookie).cast(),
                &mut length,
            )
        };
        let inode = sockets().unwrap()[&cookie];
        assert_eq!(owners(HashSet::from([inode]))[&inode], std::process::id());
    }

    #[test]
    fn knows_loopback_addresses() {
        let v4 = |address: [u8; 4]| [&address[..], &[0; 12]].concat();
        assert!(is_loopback(&v4([127, 0, 0, 53])));
        assert!(!is_loopback(&v4([0; 4])));
        assert!(!is_loopback(&v4([1, 1, 1, 1])));
        assert!(is_loopback(&std::net::Ipv6Addr::LOCALHOST.octets()));
        assert!(!is_loopback(&"2606::1".parse::<std::net::Ipv6Addr>().unwrap().octets()));
        assert!(is_loopback(&std::net::Ipv4Addr::LOCALHOST.to_ipv6_mapped().octets()));
    }
}
