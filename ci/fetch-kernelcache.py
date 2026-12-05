#!/usr/bin/env python3
"""Fetch the iPhone X kernelcache out of an IPSW with HTTP range requests, decrypt-free.

The IPSW is a 5.9 GB ZIP, but its central directory can be read from the last 200 KB and the
kernelcache member is only ~18 MB stored (deflate).  This downloads just that member:

    ZIP64 EOCD -> central directory -> kernelcache.release.* member -> deflate
    -> DER IM4P (LZFSE) -> kernelcache Mach-O (FAT arm64)

Apple's file is not committed to the repository; CI calls this each build.

    pip install lzfse
    python3 ci/fetch-kernelcache.py OUT [IPSW_URL]
"""
import hashlib
import os
import struct
import sys
import urllib.request
import zlib

DEFAULT_URL = (
    "https://updates.cdn-apple.com/2025FallFCS/fullrestores/122-77006/"
    "1158E502-D76D-4226-AA06-ED5E30CD1111/iPhone10,3,iPhone10,6_16.7.16_20H392_Restore.ipsw"
)


def main() -> int:
    try:
        import lzfse
    except Exception:
        print("need: pip install lzfse")
        return 1

    out = sys.argv[1] if len(sys.argv) > 1 else "/tmp/kernelcache.macho"
    url = sys.argv[2] if len(sys.argv) > 2 else os.environ.get("IPSW_URL", DEFAULT_URL)

    def fetch(start, end):
        req = urllib.request.Request(url, headers={"Range": "bytes=%d-%d" % (start, end),
                                                   "User-Agent": "dsh"})
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.read()

    req = urllib.request.Request(url, headers={"Range": "bytes=0-0", "User-Agent": "dsh"})
    with urllib.request.urlopen(req, timeout=120) as r:
        total = int(r.headers["Content-Range"].split("/")[-1])
    print("ipsw", total, "bytes")

    tail = fetch(max(0, total - 200000), total - 1)
    eocd = tail.rfind(b"PK\x05\x06")
    cd_size, cd_off = struct.unpack_from("<II", tail, eocd + 12)
    if cd_off == 0xFFFFFFFF or cd_size == 0xFFFFFFFF:
        loc = tail.rfind(b"PK\x06\x07")
        z64_off, = struct.unpack_from("<Q", tail, loc + 8)
        z64 = fetch(z64_off, z64_off + 55)
        cd_size, = struct.unpack_from("<Q", z64, 40)
        cd_off, = struct.unpack_from("<Q", z64, 48)
    cd = fetch(cd_off, cd_off + cd_size - 1)
    print("central dir", len(cd), "bytes")

    pos = 0
    member = None
    while pos + 46 <= len(cd):
        if cd[pos:pos + 4] != b"PK\x01\x02":
            pos += 1
            continue
        method, = struct.unpack_from("<H", cd, pos + 10)
        csize, usize = struct.unpack_from("<II", cd, pos + 20)
        nlen, elen, clen = struct.unpack_from("<HHH", cd, pos + 28)
        lho, = struct.unpack_from("<I", cd, pos + 42)
        name = cd[pos + 46:pos + 46 + nlen].decode("latin-1")
        extra = cd[pos + 46 + nlen:pos + 46 + nlen + elen]
        if 0xFFFFFFFF in (csize, usize, lho):
            ep = 0
            while ep + 4 <= len(extra):
                tag, sz = struct.unpack_from("<HH", extra, ep)
                if tag == 1:
                    vals, q = [], ep + 4
                    while q + 8 <= ep + 4 + sz:
                        vals.append(struct.unpack_from("<Q", extra, q)[0])
                        q += 8
                    k = 0
                    if usize == 0xFFFFFFFF:
                        usize = vals[k]; k += 1
                    if csize == 0xFFFFFFFF:
                        csize = vals[k]; k += 1
                    if lho == 0xFFFFFFFF:
                        lho = vals[k]; k += 1
                ep += 4 + sz
        if "kernelcache.release" in name:
            member = (name, method, csize, usize, lho)
            break
        pos += 46 + nlen + elen + clen
    if member is None:
        print("kernelcache member not found")
        return 1
    name, method, csize, usize, lho = member
    print("member", name, "method", method, "csize", csize, "usize", usize)

    lh = fetch(lho, lho + 1024)
    nlen, elen = struct.unpack_from("<HH", lh, 26)
    dstart = lho + 30 + nlen + elen
    chunk = 32 * 1024 * 1024
    stored = bytearray()
    while len(stored) < csize:
        end = min(len(stored) + chunk, csize) - 1
        stored += fetch(dstart + len(stored), dstart + end)
        print("  %d / %d" % (len(stored), csize), flush=True)
    if method == 8:
        payload = zlib.decompress(bytes(stored), -15)
    else:
        payload = bytes(stored)
    print("member payload", len(payload), "bytes")

    i = payload.find(b"bvx2")
    if i < 0:
        print("no LZFSE stream in IM4P")
        return 1
    kernel = lzfse.decompress(payload[i:])
    # The decompressed image is a FAT container; prelink wants one thin arm64 Mach-O.
    if kernel[:4] == b"\xca\xfe\xba\xbe":
        n, = struct.unpack_from(">I", kernel, 4)
        thin = None
        for k in range(n):
            cpu, sub, off, size, align = struct.unpack_from(">IIIII", kernel, 8 + k * 20)
            if cpu == 0x0100000c:
                thin = kernel[off:off + size]
                break
        if thin is None:
            print("no arm64 slice in FAT")
            return 1
        kernel = thin
        print("thinned to arm64", len(kernel), "bytes")
    with open(out, "wb") as f:
        f.write(kernel)
    print("wrote", out, len(kernel), "bytes sha256", hashlib.sha256(kernel).hexdigest()[:16])
    return 0


if __name__ == "__main__":
    sys.exit(main())
