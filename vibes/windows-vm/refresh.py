"""refresh.py <viogpu3d.sys> <new file>: raises the fixed 60 Hz of the driver to 165 Hz."""

import struct
import sys

source, target = sys.argv[1:]
data = open(source, "rb").read()
# The timer counts in 100 ns. Windows is told the rate as 148500000 divided by the last number.
for old, new, count in (
    (166666, 60606, 5),
    (-166666, -60606, 1),
    (2475000, 900000, 2),
):
    old, new = struct.pack("<i", old), struct.pack("<i", new)
    if data.count(old) != count:
        sys.exit(f"{source} is a different version, look for the refresh rate again")
    data = data.replace(old, new)
open(target, "wb").write(data)
