//! Asks a FRITZ!Box how much went through the whole line. It answers everybody in the home network without a password.

use std::io::{Read, Write};
use std::net::{Ipv4Addr, SocketAddr, TcpStream};
use std::sync::mpsc::{Receiver, Sender, channel};
use std::thread;
use std::time::{Duration, Instant};

use crate::Result;

const PORT: u16 = 49000;
const PATIENCE: Duration = Duration::from_secs(1);
const SERVICE: &str = "urn:schemas-upnp-org:service:WANCommonInterfaceConfig:1";

pub struct Report {
    pub at: Instant,
    /// Bytes, download and upload.
    pub counted: [u64; 2],
    /// What the DSL modem negotiated, in bits per second.
    pub speed: [Option<f64>; 2],
}

/// Requests run in a thread of their own, since a router that does not answer must not hold up anything.
pub struct Router {
    pub address: Ipv4Addr,
    questions: Sender<()>,
    answers: Receiver<std::result::Result<Report, String>>,
    pub waiting: bool,
}

impl Router {
    pub fn new(address: Ipv4Addr) -> Result<Self> {
        let (questions, asked) = channel();
        let (answer, answers) = channel();
        thread::Builder::new().name("router".into()).spawn(move || {
            while asked.recv().is_ok() {
                if answer.send(request(address).map_err(|problem| problem.to_string())).is_err() {
                    break;
                }
            }
        })?;
        Ok(Self { address, questions, answers, waiting: false })
    }

    pub fn ask(&mut self) {
        self.waiting = self.questions.send(()).is_ok();
    }

    pub fn answer(&mut self) -> Option<std::result::Result<Report, String>> {
        let answer = self.answers.try_recv().ok()?;
        self.waiting = false;
        Some(answer)
    }
}

fn request(address: Ipv4Addr) -> Result<Report> {
    let body = format!(
        "<?xml version=\"1.0\"?><s:Envelope xmlns:s=\"http://schemas.xmlsoap.org/soap/envelope/\" \
         s:encodingStyle=\"http://schemas.xmlsoap.org/soap/encoding/\"><s:Body><u:GetAddonInfos xmlns:u=\"{SERVICE}\"/>\
         </s:Body></s:Envelope>"
    );
    let head = format!(
        "POST /igdupnp/control/WANCommonIFC1 HTTP/1.1\r\nHost: {address}:{PORT}\r\nConnection: close\r\n\
         Content-Type: text/xml; charset=\"utf-8\"\r\nSOAPAction: {SERVICE}#GetAddonInfos\r\n\
         Content-Length: {}\r\n\r\n",
        body.len()
    );
    let begin = Instant::now();
    let mut link = TcpStream::connect_timeout(&SocketAddr::from((address, PORT)), PATIENCE)?;
    link.set_read_timeout(Some(PATIENCE))?;
    link.set_write_timeout(Some(PATIENCE))?;
    link.write_all((head + &body).as_bytes())?;
    let mut answer = Vec::new();
    let mut part = [0; 4096];
    loop {
        let length = link.read(&mut part)?;
        answer.extend_from_slice(&part[..length]);
        if length == 0 || answer.ends_with(b"Envelope>") || answer.ends_with(b"Envelope>\n") {
            break;
        }
        if answer.len() > 65536 || begin.elapsed() > 2 * PATIENCE {
            return Err("the answer does not end".into());
        }
    }
    let (counted, speed) = parse(&String::from_utf8_lossy(&answer)).ok_or("the router does not count traffic")?;
    Ok(Report { at: begin + begin.elapsed() / 2, counted, speed })
}

type Numbers = ([u64; 2], [Option<f64>; 2]);

fn parse(answer: &str) -> Option<Numbers> {
    let number = |name: &str| -> Option<u64> {
        let (_, rest) = answer.split_once(&format!("<{name}>"))?;
        rest.split_once('<')?.0.trim().parse().ok()
    };
    let counted = |way: &str| {
        number(&format!("NewX_AVM_DE_TotalBytes{way}64")).or_else(|| number(&format!("NewTotalBytes{way}")))
    };
    // Behind another modem this is only the speed of the network port.
    let dsl = answer.contains("<NewX_AVM_DE_WANAccessType>DSL<");
    let speed = |way: &str| {
        let found = number(&format!("NewX_AVM_DE_Layer1{way}MaxBitRate64"));
        found.filter(|speed| dsl && *speed > 0).map(|speed| speed as f64)
    };
    Some(([counted("Received")?, counted("Sent")?], [speed("Downstream"), speed("Upstream")]))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reads_the_answer_of_a_fritzbox() {
        let old = "<NewTotalBytesSent>7</NewTotalBytesSent>\n<NewTotalBytesReceived>9</NewTotalBytesReceived>\n";
        assert_eq!(parse(old), Some(([9, 7], [None; 2])));
        let new = "<NewX_AVM_DE_TotalBytesSent64>5000000000</NewX_AVM_DE_TotalBytesSent64>
            <NewX_AVM_DE_TotalBytesReceived64>6000000000</NewX_AVM_DE_TotalBytesReceived64>
            <NewX_AVM_DE_Layer1UpstreamMaxBitRate64>20000000</NewX_AVM_DE_Layer1UpstreamMaxBitRate64>
            <NewX_AVM_DE_Layer1DownstreamMaxBitRate64>50000000</NewX_AVM_DE_Layer1DownstreamMaxBitRate64>";
        let counted = [6_000_000_000, 5_000_000_000];
        assert_eq!(parse(&(old.to_owned() + new)), Some((counted, [None; 2])));
        let dsl = old.to_owned() + new + "<NewX_AVM_DE_WANAccessType>DSL</NewX_AVM_DE_WANAccessType>";
        assert_eq!(parse(&dsl), Some((counted, [Some(50e6), Some(20e6)])));
        assert_eq!(parse("HTTP/1.1 404 Not Found\r\n\r\n"), None);
    }
}
