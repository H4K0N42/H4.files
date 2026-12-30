//! The windows connected to /run/netprio/socket. Every message is a line of JSON.

use std::fs;
use std::io::{ErrorKind, Read, Write};
use std::os::fd::{AsRawFd, RawFd};
use std::os::unix::fs::{PermissionsExt, chown};
use std::os::unix::net::{UnixListener, UnixStream};
use std::path::Path;

use serde_json::Value;

use crate::Result;

const LONGEST_COMMAND: usize = 1 << 16;
const LARGEST_BACKLOG: usize = 1 << 22;
const MOST_COMMANDS: usize = 100;

/// Splits what was read so far into lines and leaves the unfinished one.
pub fn take_lines(buffer: &mut Vec<u8>) -> Vec<Vec<u8>> {
    let Some(end) = buffer.iter().rposition(|byte| *byte == b'\n') else { return Vec::new() };
    let rest = buffer.split_off(end + 1);
    let complete = std::mem::replace(buffer, rest);
    complete[..end].split(|byte| *byte == b'\n').map(<[u8]>::to_vec).collect()
}

/// Reads everything there is, up to `most` bytes. False if the other side is gone.
pub fn read_available(stream: &mut UnixStream, buffer: &mut Vec<u8>, most: usize) -> bool {
    let mut part = [0; 16384];
    while buffer.len() < most {
        match stream.read(&mut part) {
            Ok(0) => return false,
            Ok(length) => buffer.extend_from_slice(&part[..length]),
            Err(problem) if problem.kind() == ErrorKind::Interrupted => {}
            Err(problem) => return problem.kind() == ErrorKind::WouldBlock,
        }
    }
    true
}

pub struct Client {
    stream: UnixStream,
    input: Vec<u8>,
    output: Vec<u8>,
    alive: bool,
}

impl Client {
    pub fn send(&mut self, message: &Value) {
        self.send_line(&line(message));
    }

    fn send_line(&mut self, line: &[u8]) {
        self.output.extend_from_slice(line);
        self.flush();
        self.alive &= self.output.len() < LARGEST_BACKLOG;
    }

    fn flush(&mut self) {
        while self.alive && !self.output.is_empty() {
            match self.stream.write(&self.output) {
                Ok(length) => drop(self.output.drain(..length)),
                Err(problem) if problem.kind() == ErrorKind::WouldBlock => return,
                Err(problem) if problem.kind() == ErrorKind::Interrupted => {}
                Err(_) => self.alive = false,
            }
        }
    }
}

fn line(message: &Value) -> Vec<u8> {
    let mut line = message.to_string().into_bytes();
    line.push(b'\n');
    line
}

pub struct Clients {
    listener: UnixListener,
    connected: Vec<Client>,
}

impl Clients {
    /// Only the user can connect.
    pub fn listen(path: &Path, uid: u32) -> Result<Self> {
        let _ = fs::remove_file(path);
        let listener = UnixListener::bind(path)?;
        listener.set_nonblocking(true)?;
        fs::set_permissions(path, fs::Permissions::from_mode(0o600))?;
        chown(path, Some(uid), None)?;
        Ok(Self { listener, connected: Vec::new() })
    }

    pub fn is_empty(&self) -> bool {
        self.connected.is_empty()
    }

    pub fn poll(&self, mut add: impl FnMut(RawFd, i16)) {
        add(self.listener.as_raw_fd(), libc::POLLIN);
        for client in &self.connected {
            let write = if client.output.is_empty() { 0 } else { libc::POLLOUT };
            add(client.stream.as_raw_fd(), libc::POLLIN | write);
        }
    }

    pub fn accept(&mut self, greeting: &[Value]) {
        while let Ok((stream, _)) = self.listener.accept() {
            if stream.set_nonblocking(true).is_err() {
                continue;
            }
            let mut client = Client { stream, input: Vec::new(), output: Vec::new(), alive: true };
            greeting.iter().for_each(|message| client.send(message));
            self.connected.push(client);
        }
    }

    /// The commands that arrived, with the number of the client.
    pub fn commands(&mut self) -> Vec<(usize, Vec<u8>)> {
        let mut commands = Vec::new();
        for (number, client) in self.connected.iter_mut().enumerate() {
            client.flush();
            client.alive &= read_available(&mut client.stream, &mut client.input, LONGEST_COMMAND);
            let lines = take_lines(&mut client.input);
            client.alive &= lines.len() <= MOST_COMMANDS;
            commands.extend(lines.into_iter().take(MOST_COMMANDS).map(|line| (number, line)));
            client.alive &= client.input.len() < LONGEST_COMMAND;
        }
        commands
    }

    pub fn answer(&mut self, number: usize, message: &Value) {
        self.connected[number].send(message);
    }

    pub fn broadcast(&mut self, message: &Value) {
        let line = line(message);
        self.connected.iter_mut().for_each(|client| client.send_line(&line));
    }

    pub fn drop_dead(&mut self) {
        self.connected.retain(|client| client.alive);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn splits_lines() {
        let mut buffer = b"one\ntwo\nthr".to_vec();
        assert_eq!(take_lines(&mut buffer), [b"one".to_vec(), b"two".to_vec()]);
        assert_eq!(buffer, b"thr");
        assert!(take_lines(&mut buffer).is_empty());
        buffer.extend_from_slice(b"ee\n");
        assert_eq!(take_lines(&mut buffer), [b"three".to_vec()]);
        assert!(buffer.is_empty());
    }

    fn connect(name: &str) -> (Clients, UnixStream) {
        let path = std::env::temp_dir().join(format!("netprio-test-{}-{name}", std::process::id()));
        let mut clients = Clients::listen(&path, unsafe { libc::getuid() }).unwrap();
        let stream = UnixStream::connect(&path).unwrap();
        clients.accept(&[]);
        fs::remove_file(path).unwrap();
        (clients, stream)
    }

    #[test]
    fn drops_a_client_that_does_not_read() {
        let (mut clients, _frozen) = connect("frozen");
        for _ in 0..500 {
            clients.broadcast(&Value::String("x".repeat(20_000)));
            clients.drop_dead();
        }
        assert!(clients.is_empty());
    }

    #[test]
    fn drops_a_client_that_sends_too_much() {
        let (mut clients, mut stream) = connect("flood");
        stream.set_nonblocking(true).unwrap();
        while stream.write(&[b'\n'; 4096]).is_ok() {}
        assert_eq!(clients.commands().len(), MOST_COMMANDS);
        clients.drop_dead();
        assert!(clients.is_empty());
    }
}
