"""opaque.py <viogpu_wgl.dll> <new file>: OpenGL windows no longer ask Windows for transparency."""

import sys

source, target = sys.argv[1:]
data = open(source, "rb").read()
# stw_st_fill_private_loader_data in Mesa sets has_alpha for every window. Games leave any alpha in
# their picture, so the desktop would show through. The function also exists inlined a second time.
sites = {
    0x8664: ("c74728 01000000 4883c4205fc3", "b9 01000000 898dc8000000eb04"),
    0x014C: ("c74614 01000000 5ec3", "c7842484010000 01000000 eb03"),
}
machine = int.from_bytes(data[int.from_bytes(data[0x3C:0x40], "little") + 4 :][:2], "little")
for site in sites[machine]:
    old = bytes.fromhex(site)
    new = bytes.fromhex(site.replace(" 01000000 ", " 00000000 "))
    if data.count(old) != 1:
        sys.exit(f"{source} is a different version, look for has_alpha again")
    data = data.replace(old, new)
open(target, "wb").write(data)
