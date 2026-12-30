use std::io::{Error, Result};
use std::mem::size_of;
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd, RawFd};
use std::time::{Duration, Instant};

use crate::autorate::TARGETS;

const PATIENCE: Duration = Duration::from_secs(1);

struct Sent {
    sequence: u16,
    target: usize,
    at: Instant,
}

pub struct Pinger {
    socket: OwnedFd,
    id: u16,
    sequence: u16,
    sent: Vec<Sent>,
}

fn checksum(packet: &[u8]) -> u16 {
    let sum: u32 = packet.as_chunks().0.iter().map(|pair| u16::from_be_bytes(*pair) as u32).sum();
    let folded = (sum >> 16) + (sum & 0xffff);
    !((folded + (folded >> 16)) as u16)
}

fn request(id: u16, sequence: u16) -> [u8; 8] {
    let mut packet = [8, 0, 0, 0, 0, 0, 0, 0];
    packet[4..6].copy_from_slice(&id.to_be_bytes());
    packet[6..8].copy_from_slice(&sequence.to_be_bytes());
    let sum = checksum(&packet);
    packet[2..4].copy_from_slice(&sum.to_be_bytes());
    packet
}

impl Pinger {
    pub fn new() -> Result<Self> {
        const SOL_RAW: i32 = 255;
        const ICMP_FILTER: i32 = 1;
        let all_but_replies = !1u32;
        let kind = libc::SOCK_RAW | libc::SOCK_NONBLOCK | libc::SOCK_CLOEXEC;
        let socket = unsafe {
            let fd = libc::socket(libc::AF_INET, kind, libc::IPPROTO_ICMP);
            if fd < 0 {
                return Err(Error::last_os_error());
            }
            libc::setsockopt(fd, SOL_RAW, ICMP_FILTER, (&raw const all_but_replies).cast(), size_of::<u32>() as u32);
            OwnedFd::from_raw_fd(fd)
        };
        Ok(Self { socket, id: std::process::id() as u16, sequence: 0, sent: Vec::new() })
    }

    pub fn forget(&mut self) {
        self.sent.clear();
    }

    /// The targets that did not answer in time.
    pub fn lost(&mut self) -> Vec<usize> {
        self.sent.extract_if(.., |ping| ping.at.elapsed() > PATIENCE).map(|ping| ping.target).collect()
    }

    pub fn send(&mut self) {
        self.sequence = self.sequence.wrapping_add(1);
        let target = self.sequence as usize % TARGETS.len();
        let packet = request(self.id, self.sequence);
        let sent = unsafe {
            let mut address: libc::sockaddr_in = std::mem::zeroed();
            address.sin_family = libc::AF_INET as u16;
            address.sin_addr.s_addr = u32::from_ne_bytes(TARGETS[target]);
            let length = size_of::<libc::sockaddr_in>() as u32;
            libc::sendto(self.as_raw_fd(), packet.as_ptr().cast(), 8, 0, (&raw const address).cast(), length)
        };
        if sent == 8 {
            self.sent.push(Sent { sequence: self.sequence, target, at: Instant::now() });
        }
    }

    /// Target and time of an answer.
    pub fn receive(&mut self) -> Option<(usize, f64)> {
        let mut packet = [0u8; 256];
        loop {
            let length = unsafe { libc::recv(self.as_raw_fd(), packet.as_mut_ptr().cast(), packet.len(), 0) };
            if length <= 0 {
                return None;
            }
            let reply = packet[..length as usize].get((packet[0] & 15) as usize * 4..).unwrap_or(&[]);
            if reply.len() < 8 || reply[0] != 0 || reply[4..6] != self.id.to_be_bytes() {
                continue;
            }
            let sequence = u16::from_be_bytes([reply[6], reply[7]]);
            let known = |ping: &Sent| ping.sequence == sequence && TARGETS[ping.target] == packet[12..16];
            if let Some(index) = self.sent.iter().position(known) {
                let ping = self.sent.swap_remove(index);
                return Some((ping.target, ping.at.elapsed().as_secs_f64()));
            }
        }
    }
}

impl AsRawFd for Pinger {
    fn as_raw_fd(&self) -> RawFd {
        self.socket.as_raw_fd()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn requests_have_a_valid_checksum() {
        for (id, sequence) in [(0, 0), (1, 2), (0xffff, 0xffff), (0xf700, 0x1234)] {
            assert_eq!(checksum(&request(id, sequence)), 0);
        }
    }
}
