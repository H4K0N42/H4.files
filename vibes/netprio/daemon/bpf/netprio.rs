#![no_std]
#![no_main]

use core::ffi::c_void;
use core::mem::{MaybeUninit, size_of, transmute};
use core::ptr::null;

const fn class(minor: u32) -> u32 {
    0x4e50 << 16 | minor
}

const CLASS_LAN: u32 = class(2);
const CLASS_ICMP: u32 = class(3);
const CLASS_DEFAULT: u32 = class(4);
const CLASS_BLOCKED: u32 = u32::MAX;
const PID_FORWARDED: u32 = u32::MAX;

const TC_ACT_UNSPEC: i32 = -1;
const TC_ACT_OK: i32 = 0;
const TC_ACT_SHOT: i32 = 2;

const ETH_P_IP: u32 = 0x0800u16.to_be() as u32;
const ETH_P_IPV6: u32 = 0x86ddu16.to_be() as u32;
const ICMP: u32 = 1;
const TCP: u32 = 6;
const UDP: u32 = 17;
const ICMPV6: u32 = 58;

const HASH: usize = 1;
const ARRAY: usize = 2;
const LRU_HASH: usize = 9;
const LRU_PERCPU_HASH: usize = 10;
const LPM_TRIE: usize = 11;
const RINGBUF: usize = 27;
const NO_PREALLOC: usize = 1;

const ANY: u64 = 0;
const NOEXIST: u64 = 1;

/// The kernel's struct __sk_buff.
#[repr(C)]
pub struct SkBuff {
    len: u32,
    pkt_type: u32,
    mark: u32,
    queue_mapping: u32,
    protocol: u32,
    vlan: [u32; 3],
    priority: u32,
    ingress_ifindex: u32,
    ifindex: u32,
    tc_index: u32,
    cb: [u32; 5],
    hash: u32,
    tc_classid: u32,
    data: u32,
    data_end: u32,
    napi_id: u32,
    socket: [u32; 13],
    data_meta: u32,
    flow_keys: u64,
    tstamp: u64,
    wire_len: u32,
}

const _: () = assert!(core::mem::offset_of!(SkBuff, flow_keys) == 144);
const _: () = assert!(core::mem::offset_of!(SkBuff, wire_len) == 160);

#[repr(C)]
#[derive(Clone, Copy)]
pub struct Process {
    slot: u32,
    comm: [u32; 4],
}

#[repr(C)]
#[derive(Clone, Copy)]
pub struct Flow {
    remote: [u32; 4],
    remote_port: u16,
    local_port: u16,
    protocol: u32,
}

#[repr(C)]
pub struct LanKey {
    bits: u32,
    address: [u32; 4],
}

#[repr(C)]
pub struct Bytes {
    down: u64,
    up: u64,
}

/// libbpf reads the size and the type of a map from the types of these pointers. They are never followed.
#[repr(C)]
pub struct Map<K, V, const TYPE: usize, const ENTRIES: usize, const FLAGS: usize> {
    r#type: *const [i32; TYPE],
    max_entries: *const [i32; ENTRIES],
    map_flags: *const [i32; FLAGS],
    key: *const K,
    value: *const V,
}

unsafe impl<K, V, const T: usize, const E: usize, const F: usize> Sync for Map<K, V, T, E, F> {}

impl<K, V, const T: usize, const E: usize, const F: usize> Map<K, V, T, E, F> {
    const fn new() -> Self {
        Map { r#type: null(), max_entries: null(), map_flags: null(), key: null(), value: null() }
    }

    #[inline(always)]
    fn find(&'static self, key: &K) -> *mut V {
        // The kernel keeps the memory of an entry valid until the program returns, even if it is deleted meanwhile.
        unsafe { map_lookup(pointer(self), pointer(key)).cast_mut().cast() }
    }

    #[inline(always)]
    fn get(&'static self, key: &K) -> Option<&'static V> {
        unsafe { self.find(key).as_ref() }
    }

    #[inline(always)]
    fn set(&'static self, key: &K, value: &V, flags: u64) {
        unsafe { map_update(pointer(self), pointer(key), pointer(value), flags) };
    }
}

#[repr(C)]
pub struct Ring<const ENTRIES: usize> {
    r#type: *const [i32; RINGBUF],
    max_entries: *const [i32; ENTRIES],
}

unsafe impl<const E: usize> Sync for Ring<E> {}

#[unsafe(no_mangle)]
#[unsafe(link_section = ".maps")]
static sockets: Map<u64, u32, LRU_HASH, 65536, 0> = Map::new();

/// Entries with slot 0 are new processes the daemon still has to assign to a program.
#[unsafe(no_mangle)]
#[unsafe(link_section = ".maps")]
static processes: Map<u32, Process, HASH, 8192, 0> = Map::new();

/// Wakes the daemon for them right away.
#[unsafe(no_mangle)]
#[unsafe(link_section = ".maps")]
static arrivals: Ring<4096> = Ring { r#type: null(), max_entries: null() };

#[unsafe(no_mangle)]
#[unsafe(link_section = ".maps")]
static classes: Map<u32, u32, ARRAY, 1024, 0> = Map::new();

#[unsafe(no_mangle)]
#[unsafe(link_section = ".maps")]
static flows: Map<Flow, u32, LRU_HASH, 65536, 0> = Map::new();

#[unsafe(no_mangle)]
#[unsafe(link_section = ".maps")]
static traffic: Map<u32, Bytes, LRU_PERCPU_HASH, 8192, 0> = Map::new();

#[unsafe(no_mangle)]
#[unsafe(link_section = ".maps")]
static lan: Map<LanKey, u32, LPM_TRIE, 256, NO_PREALLOC> = Map::new();

#[inline(always)]
fn pointer<T>(value: &T) -> *const c_void {
    (value as *const T).cast()
}

// The kernel's helper functions are called by their number.

#[inline(always)]
unsafe fn map_lookup(map: *const c_void, key: *const c_void) -> *const c_void {
    let call: unsafe extern "C" fn(*const c_void, *const c_void) -> *const c_void = unsafe { transmute(1usize) };
    unsafe { call(map, key) }
}

#[inline(always)]
unsafe fn map_update(map: *const c_void, key: *const c_void, value: *const c_void, flags: u64) -> i64 {
    let call: unsafe extern "C" fn(*const c_void, *const c_void, *const c_void, u64) -> i64 =
        unsafe { transmute(2usize) };
    unsafe { call(map, key, value, flags) }
}

#[inline(always)]
fn current_pid() -> u32 {
    let call: unsafe extern "C" fn() -> u64 = unsafe { transmute(14usize) };
    (unsafe { call() } >> 32) as u32
}

#[inline(always)]
fn current_comm() -> [u32; 4] {
    let call: unsafe extern "C" fn(*mut c_void, u32) -> i64 = unsafe { transmute(16usize) };
    let mut comm = MaybeUninit::<[u32; 4]>::uninit();
    // The helper fills the whole buffer even if it fails.
    unsafe {
        call(comm.as_mut_ptr().cast(), 16);
        comm.assume_init()
    }
}

#[inline(always)]
unsafe fn socket_cookie(context: *const c_void) -> u64 {
    let call: unsafe extern "C" fn(*const c_void) -> u64 = unsafe { transmute(46usize) };
    unsafe { call(context) }
}

#[inline(always)]
unsafe fn read_net<T>(skb: *const SkBuff, offset: u32) -> Option<T> {
    const HDR_START_NET: u32 = 1;
    let call: unsafe extern "C" fn(*const SkBuff, u32, *mut T, u32, u32) -> i64 = unsafe { transmute(68usize) };
    let mut value = MaybeUninit::<T>::uninit();
    // Zeroing the buffer first would cost a loop per packet.
    unsafe {
        if call(skb, offset, value.as_mut_ptr(), size_of::<T>() as u32, HDR_START_NET) != 0 {
            return None;
        }
        Some(value.assume_init())
    }
}

#[inline(always)]
fn ring(value: &u32) {
    let call: unsafe extern "C" fn(*const c_void, *const u32, u64, u64) -> i64 = unsafe { transmute(130usize) };
    unsafe { call(pointer(&arrivals), value, 4, 0) };
}

#[unsafe(no_mangle)]
#[unsafe(link_section = "cgroup/sock_create")]
pub unsafe extern "C" fn remember_socket(context: *const c_void) -> i32 {
    let cookie = unsafe { socket_cookie(context) };
    let pid = current_pid();
    sockets.set(&cookie, &pid, ANY);
    if processes.get(&pid).is_none() {
        let fresh = Process { slot: 0, comm: current_comm() };
        processes.set(&pid, &fresh, NOEXIST);
        ring(&pid);
    }
    1
}

/// The connection, still without ports, and where in the packet they are (0: nowhere). None if this is not IP.
#[inline(always)]
unsafe fn parse(skb: *const SkBuff, egress: bool) -> Option<(Flow, u32)> {
    let flow = |remote, protocol| Flow { remote, remote_port: 0, local_port: 0, protocol };
    match unsafe { (*skb).protocol } {
        ETH_P_IP => {
            let ip: [u32; 5] = unsafe { read_net(skb, 0)? };
            let remote = [0, 0, 0xffffu32.to_be(), ip[if egress { 4 } else { 3 }]];
            let fragment = u32::from_be(ip[1]) & 0x1fff;
            let ports = if fragment != 0 { 0 } else { (u32::from_be(ip[0]) >> 24 & 15) * 4 };
            Some((flow(remote, u32::from_be(ip[2]) >> 16 & 0xff), ports))
        }
        ETH_P_IPV6 => {
            let ip: [u32; 10] = unsafe { read_net(skb, 0)? };
            let remote = if egress { [ip[6], ip[7], ip[8], ip[9]] } else { [ip[2], ip[3], ip[4], ip[5]] };
            Some((flow(remote, u32::from_be(ip[1]) >> 8 & 0xff), 40))
        }
        _ => None,
    }
}

#[inline(always)]
unsafe fn sender(skb: *const SkBuff) -> u32 {
    let cookie = unsafe { socket_cookie(skb.cast()) };
    if cookie == 0 {
        return if unsafe { (*skb).ingress_ifindex } != 0 { PID_FORWARDED } else { 0 };
    }
    sockets.get(&cookie).copied().unwrap_or(0)
}

#[inline(always)]
unsafe fn classify(skb: *mut SkBuff, egress: bool) -> i32 {
    let (mut flow, offset) = match unsafe { parse(skb, egress) } {
        Some((flow, offset)) if lan.get(&LanKey { bits: 128, address: flow.remote }).is_none() => (flow, offset),
        _ => {
            unsafe { (*skb).priority = CLASS_LAN };
            return TC_ACT_OK;
        }
    };
    if flow.protocol == ICMP || flow.protocol == ICMPV6 {
        unsafe { (*skb).priority = CLASS_ICMP };
        return TC_ACT_UNSPEC;
    }
    if offset != 0 && (flow.protocol == TCP || flow.protocol == UDP) {
        if let Some([source, destination]) = unsafe { read_net::<[u16; 2]>(skb, offset) } {
            [flow.local_port, flow.remote_port] = if egress { [source, destination] } else { [destination, source] };
        }
    }

    let known = flows.get(&flow).copied();
    let mut pid = known.unwrap_or(0);
    if egress {
        // Packets the kernel sends without a socket, such as the last ACKs of a connection, keep their program.
        let owner = unsafe { sender(skb) };
        if owner != 0 {
            pid = owner;
        }
        if known != Some(pid) {
            flows.set(&flow, &pid, ANY);
        }
    }

    let slot = processes.get(&pid).map_or(0, |process| process.slot);
    let class = classes.get(&slot).copied().unwrap_or(0);
    if class == CLASS_BLOCKED {
        return TC_ACT_SHOT;
    }
    unsafe { (*skb).priority = if class != 0 { class } else { CLASS_DEFAULT } };

    let mut bytes = traffic.find(&pid);
    if bytes.is_null() {
        traffic.set(&pid, &Bytes { down: 0, up: 0 }, NOEXIST);
        bytes = traffic.find(&pid);
    }
    // Every CPU has its own counters, so nothing else writes to them at the same time.
    if let Some(bytes) = unsafe { bytes.as_mut() } {
        let way = if egress { &mut bytes.up } else { &mut bytes.down };
        *way = way.wrapping_add(unsafe { (*skb).wire_len } as u64);
    }
    TC_ACT_UNSPEC
}

#[unsafe(no_mangle)]
#[unsafe(link_section = "classifier")]
pub unsafe extern "C" fn egress(skb: *mut SkBuff) -> i32 {
    unsafe { classify(skb, true) }
}

#[unsafe(no_mangle)]
#[unsafe(link_section = "classifier")]
pub unsafe extern "C" fn ingress(skb: *mut SkBuff) -> i32 {
    unsafe { classify(skb, false) }
}

#[unsafe(no_mangle)]
#[unsafe(link_section = "license")]
static LICENSE: [u8; 4] = *b"GPL\0";

#[panic_handler]
fn panic(_: &core::panic::PanicInfo) -> ! {
    loop {}
}
