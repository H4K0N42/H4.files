use std::io::{self, BufRead, BufReader, Read, Write};
use std::ptr::{null, null_mut};
use std::sync::mpsc::{Receiver, channel};
use std::thread;

use windows_sys::Win32::Foundation::*;
use windows_sys::Win32::Storage::FileSystem::*;
use windows_sys::Win32::System::IO::{GetOverlappedResult, OVERLAPPED};
use windows_sys::Win32::System::Threading::CreateEventW;
use windows_sys::core::BOOL;

use crate::wide;

/// Reading and writing at the same time needs overlapped I/O, otherwise Windows makes every write wait
/// for the next line from Linux.
#[derive(Clone, Copy)]
struct Device {
    handle: usize,
    event: usize,
}

impl Device {
    fn finish(self, started: BOOL, overlapped: &OVERLAPPED) -> io::Result<usize> {
        if started == 0 && unsafe { GetLastError() } != ERROR_IO_PENDING {
            return Err(io::Error::last_os_error());
        }
        let mut size = 0;
        match unsafe { GetOverlappedResult(self.handle as _, overlapped, &mut size, 1) } {
            0 => Err(io::Error::last_os_error()),
            _ => Ok(size as usize),
        }
    }

    fn overlapped(self) -> OVERLAPPED {
        OVERLAPPED {
            hEvent: self.event as _,
            ..Default::default()
        }
    }
}

impl Read for Device {
    fn read(&mut self, buffer: &mut [u8]) -> io::Result<usize> {
        let mut overlapped = self.overlapped();
        let started = unsafe {
            ReadFile(self.handle as _, buffer.as_mut_ptr(), buffer.len() as u32, null_mut(), &mut overlapped)
        };
        self.finish(started, &overlapped)
    }
}

impl Write for Device {
    fn write(&mut self, data: &[u8]) -> io::Result<usize> {
        let mut overlapped = self.overlapped();
        let started = unsafe {
            WriteFile(self.handle as _, data.as_ptr(), data.len() as u32, null_mut(), &mut overlapped)
        };
        self.finish(started, &overlapped)
    }

    fn flush(&mut self) -> io::Result<()> {
        Ok(())
    }
}

pub struct Port {
    writer: Box<dyn Write>,
    pub lines: Receiver<String>,
}

impl Port {
    pub fn stdio() -> Port {
        Port::new(io::stdin(), Box::new(io::stdout()))
    }

    pub fn open(name: &str) -> io::Result<Port> {
        let handle = unsafe {
            CreateFileW(
                wide(name).as_ptr(),
                GENERIC_READ | GENERIC_WRITE,
                0,
                null(),
                OPEN_EXISTING,
                FILE_FLAG_OVERLAPPED,
                null_mut(),
            )
        };
        if handle == INVALID_HANDLE_VALUE {
            return Err(io::Error::last_os_error());
        }
        let device = || Device {
            handle: handle as usize,
            event: unsafe { CreateEventW(null(), 1, 0, null()) } as usize,
        };
        Ok(Port::new(device(), Box::new(device())))
    }

    fn new(reader: impl Read + Send + 'static, writer: Box<dyn Write>) -> Port {
        let (sender, lines) = channel();
        thread::spawn(move || {
            let mut reader = BufReader::new(reader);
            loop {
                let mut line = Vec::new();
                match reader.read_until(b'\n', &mut line) {
                    // While nobody in Linux is connected, reading returns at once.
                    Ok(0) | Err(_) => thread::sleep(std::time::Duration::from_millis(200)),
                    Ok(_) => {
                        let line = String::from_utf8_lossy(&line).trim_end().to_string();
                        if sender.send(line).is_err() {
                            return;
                        }
                    }
                }
            }
        });
        Port { writer, lines }
    }

    pub fn send(&mut self, fields: &[&str]) {
        let clean: Vec<String> = fields.iter().map(|field| field.replace(['\t', '\r', '\n'], " ")).collect();
        let _ = self.writer.write_all(format!("{}\n", clean.join("\t")).as_bytes());
        let _ = self.writer.flush();
    }
}
