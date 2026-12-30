//! The part of Netprio that runs in the kernel (bpf/netprio.rs) and the tables shared with it.

use std::ffi::CString;
use std::fs::File;
use std::io::Error;
use std::net::Ipv6Addr;
use std::os::fd::{AsFd, AsRawFd, BorrowedFd};

use aya::maps::lpm_trie::Key;
use aya::maps::{Array, HashMap, LpmTrie, Map, MapData, RingBuf};
use aya::programs::links::CgroupAttachMode;
use aya::programs::tc::SchedClassifierLinkId;
use aya::programs::{CgroupSock, SchedClassifier, TcAttachType};
use aya::{Ebpf, include_bytes_aligned};

use crate::Result;

pub const FORWARDED: u32 = u32::MAX;
const BLOCKED: u32 = u32::MAX;
const BATCH: usize = 512;

static PROGRAM: &[u8] = include_bytes_aligned!(env!("NETPRIO_BPF"));

pub struct Kernel {
    ebpf: Ebpf,
    attached: Vec<(&'static str, SchedClassifierLinkId)>,
    sockets: HashMap<MapData, u64, u32>,
    processes: HashMap<MapData, u32, [u32; 5]>,
    classes: Array<MapData, u32>,
    lan: LpmTrie<MapData, [u8; 16], u32>,
    arrivals: RingBuf<MapData>,
    traffic: Traffic,
}

fn name_of(process: [u32; 5]) -> String {
    let bytes: Vec<u8> =
        process[1..].iter().flat_map(|part| part.to_ne_bytes()).take_while(|byte| *byte != 0).collect();
    String::from_utf8_lossy(&bytes).into_owned()
}

impl Kernel {
    pub fn load() -> Result<Self> {
        let mut ebpf = Ebpf::load(PROGRAM)?;
        for side in ["egress", "ingress"] {
            classifier(&mut ebpf, side)?.load()?;
        }
        let program: &mut CgroupSock =
            ebpf.program_mut("remember_socket").ok_or("remember_socket is missing")?.try_into()?;
        program.load()?;
        // This is the only mode the kernel accepts here, and in spite of its name it lets others attach programs too.
        program.attach(File::open("/sys/fs/cgroup")?, CgroupAttachMode::Single)?;

        let mut take = |name: &str| ebpf.take_map(name).ok_or_else(|| format!("the table {name} is missing"));
        Ok(Self {
            sockets: take("sockets")?.try_into()?,
            processes: take("processes")?.try_into()?,
            classes: take("classes")?.try_into()?,
            lan: take("lan")?.try_into()?,
            arrivals: take("arrivals")?.try_into()?,
            traffic: Traffic::new(take("traffic")?)?,
            attached: Vec::new(),
            ebpf,
        })
    }

    /// The kernel ends this by itself when the daemon is gone, however that happens.
    pub fn attach(&mut self, device: &str) -> Result<()> {
        let device = CString::new(device)?;
        for (side, way) in [("egress", TcAttachType::Egress), ("ingress", TcAttachType::Ingress)] {
            let link = classifier(&mut self.ebpf, side)?.attach(device.as_c_str(), way)?;
            self.attached.push((side, link));
        }
        Ok(())
    }

    pub fn detach(&mut self) {
        for (side, link) in self.attached.drain(..) {
            if let Ok(program) = classifier(&mut self.ebpf, side) {
                // Fails if the device is gone, and the link with it.
                let _ = program.detach(link);
            }
        }
    }

    pub fn arrivals_fd(&self) -> i32 {
        self.arrivals.as_fd().as_raw_fd()
    }

    /// New processes that just created their first socket.
    pub fn next_arrival(&mut self) -> Option<u32> {
        let item = self.arrivals.next()?;
        item.get(..4).map(|pid| u32::from_ne_bytes(pid.try_into().unwrap()))
    }

    pub fn process_name(&self, pid: u32) -> Option<String> {
        self.processes.get(&pid, 0).ok().map(name_of)
    }

    pub fn processes(&self) -> Vec<u32> {
        self.processes.keys().flatten().collect()
    }

    pub fn set_process(&mut self, pid: u32, slot: u32) -> Result<()> {
        Ok(self.processes.insert(&pid, &[slot, 0, 0, 0, 0], 0)?)
    }

    pub fn forget_process(&mut self, pid: u32) {
        let _ = self.processes.remove(&pid);
        self.traffic.remove(pid);
    }

    pub fn socket_owner(&self, cookie: u64) -> Option<u32> {
        self.sockets.get(&cookie, 0).ok()
    }

    pub fn set_socket_owner(&mut self, cookie: u64, pid: u32) -> Result<()> {
        Ok(self.sockets.insert(&cookie, &pid, 0)?)
    }

    /// None is the class for everything unknown.
    pub fn set_class(&mut self, slot: u32, class: Option<u32>) -> Result<()> {
        Ok(self.classes.set(slot, &class.unwrap_or(0), 0)?)
    }

    pub fn block(&mut self, slot: u32) -> Result<()> {
        Ok(self.classes.set(slot, &BLOCKED, 0)?)
    }

    pub fn add_network(&mut self, (address, bits): (Ipv6Addr, u32)) -> Result<()> {
        Ok(self.lan.insert(&Key::new(bits, address.octets()), &1, 0)?)
    }

    pub fn remove_network(&mut self, (address, bits): (Ipv6Addr, u32)) {
        let _ = self.lan.remove(&Key::new(bits, address.octets()));
    }

    /// Bytes received and sent per process since its start.
    pub fn traffic(&mut self) -> Result<Vec<(u32, [u64; 2])>> {
        self.traffic.read()
    }

    pub fn forget_traffic(&mut self, pid: u32) {
        self.traffic.remove(pid);
    }
}

fn classifier<'a>(ebpf: &'a mut Ebpf, name: &str) -> Result<&'a mut SchedClassifier> {
    Ok(ebpf.program_mut(name).ok_or_else(|| format!("{name} is missing"))?.try_into()?)
}

/// aya reads tables one entry at a time. This one is read four times a second, so it gets hundreds per system call.
struct Traffic {
    data: MapData,
    keys: Vec<u32>,
    /// One pair of counters per processor.
    values: Vec<[u64; 2]>,
    processors: usize,
}

#[repr(C)]
#[derive(Default)]
struct BatchRequest {
    from: u64,
    next: u64,
    keys: u64,
    values: u64,
    count: u32,
    map: u32,
    element_flags: u64,
    flags: u64,
}

#[repr(C)]
#[derive(Default)]
struct ElementRequest {
    map: u32,
    key: u64,
    value: u64,
    flags: u64,
}

fn bpf<T>(command: i32, request: &mut T) -> std::io::Result<()> {
    match unsafe { libc::syscall(libc::SYS_bpf, command, request as *mut T, size_of::<T>()) } {
        0.. => Ok(()),
        _ => Err(Error::last_os_error()),
    }
}

impl Traffic {
    fn new(map: Map) -> Result<Self> {
        let Map::PerCpuLruHashMap(data) = map else { return Err("traffic is not a table per processor".into()) };
        let processors = aya::util::nr_cpus().map_err(|(_, problem)| problem)?.get() as usize;
        Ok(Self { data, keys: vec![0; BATCH], values: vec![[0; 2]; BATCH * processors], processors })
    }

    fn fd(&self) -> BorrowedFd<'_> {
        self.data.fd().as_fd()
    }

    fn read(&mut self) -> Result<Vec<(u32, [u64; 2])>> {
        const LOOKUP_BATCH: i32 = 24;
        let mut found = Vec::new();
        let mut from: Option<u32> = None;
        loop {
            let mut next = 0u32;
            let mut request = BatchRequest {
                from: from.as_ref().map_or(0, |from| &raw const *from as u64),
                next: &raw mut next as u64,
                keys: self.keys.as_mut_ptr() as u64,
                values: self.values.as_mut_ptr() as u64,
                count: BATCH as u32,
                map: self.fd().as_raw_fd() as u32,
                ..Default::default()
            };
            let end = match bpf(LOOKUP_BATCH, &mut request) {
                Ok(()) => false,
                Err(problem) if problem.raw_os_error() == Some(libc::ENOENT) => true,
                Err(problem) => return Err(problem.into()),
            };
            let values = self.values.chunks_exact(self.processors);
            for (pid, counters) in self.keys.iter().zip(values).take(request.count as usize) {
                let sum = counters.iter().fold([0; 2], |sum, [down, up]| [sum[0] + down, sum[1] + up]);
                found.push((*pid, sum));
            }
            if end {
                return Ok(found);
            }
            from = Some(next);
        }
    }

    fn remove(&mut self, pid: u32) {
        const DELETE: i32 = 3;
        let map = self.fd().as_raw_fd() as u32;
        let _ = bpf(DELETE, &mut ElementRequest { map, key: &raw const pid as u64, ..Default::default() });
    }
}
