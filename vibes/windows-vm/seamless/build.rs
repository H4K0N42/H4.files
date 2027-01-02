fn main() {
    for library in ["spice-client-gtk-3.0", "libvirt"] {
        pkg_config::probe_library(library).unwrap();
    }
}
