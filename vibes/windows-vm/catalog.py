"""catalog.py <catalog> <old file> <new file>: replaces the hash of a driver file in a catalog."""

import hashlib
import struct
import sys


def authenticode(data, algorithm):
    digest = hashlib.new(algorithm)
    if data[:2] != b"MZ":
        digest.update(data)
        return digest.digest()
    optional = struct.unpack_from("<I", data, 0x3C)[0] + 24
    checksum = optional + 64
    directories = optional + (112 if struct.unpack_from("<H", data, optional)[0] == 0x20B else 96)
    certificate = directories + 4 * 8
    end = struct.unpack_from("<I", data, certificate)[0] or len(data)
    digest.update(data[:checksum])
    digest.update(data[checksum + 4 : certificate])
    digest.update(data[certificate + 8 : end])
    digest.update(bytes(-end % 8))
    return digest.digest()


def children(data, start, end):
    while start < end:
        size, content = data[start + 1], start + 2
        if size & 0x80:
            content += size & 0x7F
            size = int.from_bytes(data[start + 2 : content])
        yield start, content, content + size
        start = content + size


def members(data, start, end):
    """The list of hashes: a sequence of pairs that start with the hash as an octet string."""
    for child, content, stop in children(data, start, end):
        if data[child] == 0x30:
            entries = list(children(data, content, stop))
            if len(entries) > 1 and all(data[entry] == 0x30 and data[first] == 0x04 for entry, first, _ in entries):
                return entries
        if data[child] & 0x20 and (found := members(data, content, stop)):
            return found


path, *files = sys.argv[1:]
old, new = (open(file, "rb").read() for file in files)
catalog = open(path, "rb").read()
replaced = 0
for algorithm in ("sha1", "sha256"):
    before, after = authenticode(old, algorithm), authenticode(new, algorithm)
    for encode in (bytes, lambda value: value.hex().upper().encode("utf-16-le"), lambda value: value.hex().upper().encode("utf-16-be")):
        replaced += catalog.count(encode(before))
        catalog = catalog.replace(encode(before), encode(after))
if not replaced:
    sys.exit(f"{files[0]} is not in {path}")
# Windows looks the hashes up with a binary search.
entries = members(catalog, 0, len(catalog))
ordered = sorted(entries, key=lambda entry: catalog[entry[1] + 2 : entry[1] + 2 + catalog[entry[1] + 1]])
start, end = entries[0][0], entries[-1][2]
catalog = catalog[:start] + b"".join(catalog[first:last] for first, _, last in ordered) + catalog[end:]
open(path, "wb").write(catalog)
