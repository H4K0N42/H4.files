macro_rules! log {
    ($level:literal, $($message:tt)*) => { eprintln!("<{}>{}", $level, format_args!($($message)*)) };
}
macro_rules! warn {
    ($($message:tt)*) => { log!(4, $($message)*) };
}

mod autorate;
mod clients;
mod daemon;
mod focus;
mod kernel;
mod neighbours;
mod netlink;
mod pinger;
mod programs;
mod router;
mod shaper;
mod store;

use std::ffi::{CStr, CString};
use std::path::PathBuf;
use std::process::ExitCode;

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

/// An error with everything that led to it.
fn explain(problem: &dyn std::error::Error) -> String {
    let causes = std::iter::successors(Some(problem), |problem| problem.source());
    causes.map(|cause| cause.to_string()).collect::<Vec<_>>().join(": ")
}

struct Options {
    uid: u32,
    home: PathBuf,
    state: PathBuf,
    socket: PathBuf,
}

fn find_user(name: &str) -> Result<(u32, PathBuf)> {
    let wanted = CString::new(name)?;
    let user = unsafe { libc::getpwnam(wanted.as_ptr()).as_ref() }.ok_or_else(|| format!("there is no user {name}"))?;
    let home = unsafe { CStr::from_ptr(user.pw_dir) };
    Ok((user.pw_uid, home.to_str()?.into()))
}

fn start() -> Result<()> {
    let (mut user, mut state, mut socket) = (None, "/var/lib/netprio".into(), "/run/netprio/socket".into());
    let mut args = std::env::args().skip(1);
    while let Some(option) = args.next() {
        if option == "--cleanup" {
            shaper::cleanup();
            return Ok(());
        }
        let value = args.next().ok_or_else(|| format!("{option} needs a value"))?;
        match option.as_str() {
            "--user" => user = Some(value),
            "--state" => state = value.into(),
            "--socket" => socket = value.into(),
            _ => return Err(format!("unknown option {option}").into()),
        }
    }
    let (uid, home) = find_user(&user.ok_or("--user is missing")?)?;
    daemon::Daemon::new(Options { uid, home, state, socket })?.run()
}

fn main() -> ExitCode {
    match start() {
        Ok(()) => ExitCode::SUCCESS,
        Err(problem) => {
            log!(3, "{}", explain(&*problem));
            ExitCode::FAILURE
        }
    }
}
