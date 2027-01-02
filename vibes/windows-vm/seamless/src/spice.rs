//! The few functions of spice-gtk and libvirt that are needed here. There are no up-to-date bindings for GTK 3.

use std::ffi::{CString, c_char, c_int, c_uint, c_void};
use std::ptr::{null, null_mut};

use glib::translate::{FromGlibPtrFull, FromGlibPtrNone, ToGlibPtr};
use glib::Object;
use gtk::prelude::*;

type Raw = *mut glib::gobject_ffi::GObject;
type Written = unsafe extern "C" fn(Raw, *mut c_void, *mut c_void);

unsafe extern "C" {
    fn spice_session_new() -> Raw;
    fn spice_session_open_fd(session: Raw, fd: c_int) -> c_int;
    fn spice_session_disconnect(session: Raw);
    fn spice_channel_connect(channel: Raw) -> c_int;
    fn spice_channel_open_fd(channel: Raw, fd: c_int) -> c_int;
    fn spice_audio_get(session: Raw, context: *mut c_void) -> Raw;
    fn spice_gtk_session_get(session: Raw) -> Raw;
    fn spice_display_new(session: Raw, channel: c_int) -> *mut gtk::ffi::GtkWidget;
    fn spice_port_channel_write_async(
        port: Raw,
        data: *const c_void,
        size: usize,
        cancellable: *mut c_void,
        done: Option<Written>,
        user: *mut c_void,
    );
    fn spice_main_channel_update_display(
        channel: Raw,
        id: c_int,
        x: c_int,
        y: c_int,
        width: c_int,
        height: c_int,
        update: c_int,
    );
    fn spice_main_channel_update_display_enabled(channel: Raw, id: c_int, enabled: c_int, update: c_int);
    fn spice_main_channel_send_monitor_config(channel: Raw) -> c_int;

    fn virConnectOpen(name: *const c_char) -> *mut c_void;
    fn virDomainLookupByName(connection: *mut c_void, name: *const c_char) -> *mut c_void;
    fn virDomainOpenGraphicsFD(domain: *mut c_void, index: c_uint, flags: c_uint) -> c_int;
}

const SKIP_AUTH: c_uint = 1;

fn raw(object: &Object) -> Raw {
    object.to_glib_none().0
}

pub struct Domain(*mut c_void);

impl Domain {
    pub fn open(name: &str) -> Option<Domain> {
        let name = CString::new(name).ok()?;
        unsafe {
            let connection = virConnectOpen(c"qemu:///system".as_ptr());
            if connection.is_null() {
                return None;
            }
            let domain = virDomainLookupByName(connection, name.as_ptr());
            (!domain.is_null()).then_some(Domain(domain))
        }
    }

    pub fn graphics(&self) -> i32 {
        unsafe { virDomainOpenGraphicsFD(self.0, 0, SKIP_AUTH) }
    }
}

pub fn session() -> Object {
    unsafe { Object::from_glib_full(spice_session_new()) }
}

pub fn start(session: &Object, fd: i32) -> bool {
    unsafe {
        spice_audio_get(raw(session), null_mut());
        let clipboard: Object = Object::from_glib_none(spice_gtk_session_get(raw(session)));
        clipboard.set_property("auto-clipboard", true);
        spice_session_open_fd(raw(session), fd) != 0
    }
}

pub fn stop(session: &Object) {
    unsafe { spice_session_disconnect(raw(session)) }
}

pub fn connect(channel: &Object) {
    unsafe { spice_channel_connect(raw(channel)) };
}

pub fn open_channel(channel: &Object, fd: i32) {
    unsafe { spice_channel_open_fd(raw(channel), fd) };
}

pub fn display(session: &Object, channel: i32) -> gtk::Widget {
    let widget: gtk::Widget = unsafe { gtk::Widget::from_glib_none(spice_display_new(raw(session), channel)) };
    widget.set_property("resize-guest", false);
    widget.set_property("scaling", false);
    widget.set_property("grab-keyboard", true);
    widget.set_property("grab-mouse", true);
    widget
}

pub fn set_size(main: &Object, width: i32, height: i32) {
    unsafe {
        spice_main_channel_update_display(raw(main), 0, 0, 0, width, height, 0);
        spice_main_channel_update_display_enabled(raw(main), 0, 1, 0);
        spice_main_channel_send_monitor_config(raw(main));
    }
}

unsafe extern "C" fn written(_: Raw, _: *mut c_void, data: *mut c_void) {
    drop(unsafe { Box::from_raw(data.cast::<Vec<u8>>()) });
}

pub fn write(port: &Object, line: &str) {
    let data = Box::new(format!("{line}\n").into_bytes());
    let (start, size) = (data.as_ptr(), data.len());
    unsafe {
        let data = Box::into_raw(data).cast();
        spice_port_channel_write_async(raw(port), start.cast(), size, null::<c_void>() as _, Some(written), data);
    }
}
