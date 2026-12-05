#!/usr/bin/env python3
"""patch-launchd-keybag.py -- make launchd skip the "keybag" boot task.

Why
---
The Boot dictionary of launchd (not to be confused with the 794,675 B
/System/Library/xpc/launchd.plist, which is only the job cache and has no Boot key)
is the XML plist in launchd's own __TEXT,__config section.  Its entry for the
"keybag" boot task is:

    <key>keybag</key>
    <dict>
        <key>PerformAfterUserspaceReboot</key><true/>
        <key>Program</key><string>/usr/libexec/keybagd</string>
        <key>ProgramArguments</key><array>
            <string>keybagd</string><string>--init</string></array>
        <key>AllowCrash</key><true/>
    </dict>

so launchd spawns /usr/libexec/keybagd --init.  On this port the data volume has no
/private/var/keybags/systembag.kb, MobileKeyBag's kb_load fails, and keybagd's fatal
handler writes nvram auto-boot=false and reboots the phone into recovery mode:

    MKB_INIT: Could not open /private/var/keybags/systembag.kb: No such file or directory
    MKB_INIT: FATAL KEYBAG ERROR: kb_load
    MKB_INIT: Rebooting...
    REBOOTING INTO RECOVERY MODE.

The "keybag" dict has no RequireRun, so launchd treats a missing executable as
*optional*: posix_spawnp() returns ENOENT, the runner logs
"<name> boot task not present (optional)" and continues with the next boot task.
That is exactly what already happens for restore-datapartition, whose Program
/usr/libexec/HorizonSetup this image does not have either.

So: change one byte of the Program path, /usr/libexec/keybagd -> /usr/libexec/xeybagd,
a path that cannot exist, and the boot task is skipped instead of rebooting the phone.

Offsets (launchd.darwin, 525,088 B, SHA-256 4C61512D19B9A55A6DDAD27E23B88FC5008FBF77D0C0B5E6BDD7C7D90CEF3E06):
    __TEXT,__config        file 0x0006085F .. 0x00062EA5
    "<key>keybag</key>"    file 0x00061329
    "/usr/libexec/keybagd" file 0x0006139A   (20 bytes, no NUL: it sits in XML text)
    patch byte             file 0x000613A7   'k' (0x6B) -> 'x' (0x78)

Usage
-----
    python3 ci/patch-launchd-keybag.py <launchd.darwin> [--check]
    python3 ci/patch-launchd-keybag.py --payload-root <root dir> [--check]
    python3 ci/patch-launchd-keybag.py --sysroot <sysroot.slim dir> [--check]

--check only verifies (exit 0 = already applied or patchable, 1 = MISS).
The script is idempotent: a second run reports "already applied".

Verify after the patch (local):
    xxd -s 0x6139a -l 24 launchd.darwin
    -> /usr/libexec/xeybagd
"""
import argparse
import hashlib
import pathlib
import sys

LE_SIZE = 525088
LE_SHA256 = "4c61512d19b9a55a6ddad27e23b88fc5008fbf77d0c0b5e6bdd7c7d90cef3e06"

CONFIG_OFF = 0x6085F
CONFIG_SIZE = 0x2056
KEYBAG_KEY = b"<key>keybag</key>"
KEYBAG_KEY_OFF = 0x61329
PROGRAM_PATH = b"/usr/libexec/keybagd"
PROGRAM_PATH_PATCHED = b"/usr/libexec/xeybagd"
PROGRAM_OFF = 0x6139A
PATCH_OFF = PROGRAM_OFF + PROGRAM_PATH.index(b"keybagd") + 0  # = 0x613A7
OLD_BYTE = ord("k")
NEW_BYTE = ord("x")

CANDIDATES = {
    "payload-root": ("sbin/launchd.darwin", "usr/sbin/launchd.darwin"),
    "sysroot": ("sbin/launchd.darwin", "usr/sbin/launchd.darwin"),
}


def find_target(args):
    if args.launchd:
        return pathlib.Path(args.launchd)
    if args.payload_root:
        base, names = pathlib.Path(args.payload_root), CANDIDATES["payload-root"]
    elif args.sysroot:
        base, names = pathlib.Path(args.sysroot), CANDIDATES["sysroot"]
    else:
        return None
    for name in names:
        p = base / name
        if p.is_file():
            return p
    return None


def describe(data):
    """A readable before/after view of the keybag entry's Program string."""
    start = PROGRAM_OFF
    end = data.index(b"</string>", start)
    return data[start:end]


def main(argv):
    ap = argparse.ArgumentParser(description="skip launchd's keybag boot task (1-byte binary patch)")
    ap.add_argument("launchd", nargs="?", help="path to launchd.darwin")
    ap.add_argument("--payload-root", help="payload APFS root (contains sbin/launchd.darwin)")
    ap.add_argument("--sysroot", help="sysroot.slim directory")
    ap.add_argument("--check", action="store_true", help="only check, do not write")
    ap.add_argument("--force", action="store_true", help="ignore the size/SHA-256 check")
    args = ap.parse_args(argv)

    target = find_target(args)
    if target is None:
        print("patch-launchd-keybag: launchd.darwin not found (give a path, --payload-root or --sysroot)")
        return 2
    if not target.is_file():
        print("patch-launchd-keybag: MISS: %s is not a file" % target)
        return 1

    data = bytearray(target.read_bytes())
    if len(data) != LE_SIZE:
        print("patch-launchd-keybag: MISS: %s is %d bytes, expected %d" % (target, len(data), LE_SIZE))
        return 1

    if data[KEYBAG_KEY_OFF:KEYBAG_KEY_OFF + len(KEYBAG_KEY)] != KEYBAG_KEY:
        print("patch-launchd-keybag: MISS: no <key>keybag</key> at file offset %#x" % KEYBAG_KEY_OFF)
        return 1
    if data[PROGRAM_OFF:PROGRAM_OFF + len(PROGRAM_PATH)] not in (PROGRAM_PATH, PROGRAM_PATH_PATCHED):
        print("patch-launchd-keybag: MISS: neither %r nor %r at file offset %#x"
              % (PROGRAM_PATH.decode(), PROGRAM_PATH_PATCHED.decode(), PROGRAM_OFF))
        return 1

    current = data[PATCH_OFF]
    if current == NEW_BYTE:
        print("patch-launchd-keybag: already applied in %s" % target)
        print("  Program: %s" % describe(data).decode("ascii", "replace"))
        return 0
    if current != OLD_BYTE:
        print("patch-launchd-keybag: MISS: byte at %#x is %#04x, expected %#04x"
              % (PATCH_OFF, current, OLD_BYTE))
        return 1

    if not args.force:
        sha = hashlib.sha256(data).hexdigest()
        if sha != LE_SHA256:
            print("patch-launchd-keybag: MISS: SHA-256 %s is not the expected %s (--force to patch anyway)"
                  % (sha, LE_SHA256))
            return 1

    print("patch-launchd-keybag: %s" % target)
    print("  config section: file %#x..%#x (%d bytes)" % (CONFIG_OFF, CONFIG_OFF + CONFIG_SIZE, CONFIG_SIZE))
    print("  keybag key:     file %#x %s" % (KEYBAG_KEY_OFF, KEYBAG_KEY.decode()))
    print("  Program before: %s" % describe(data).decode("ascii", "replace"))
    if args.check:
        print("  --check: patchable (byte %#x: %#04x -> %#04x)" % (PATCH_OFF, OLD_BYTE, NEW_BYTE))
        return 0

    data[PATCH_OFF] = NEW_BYTE
    target.write_bytes(bytes(data))
    print("  Program after:  %s" % describe(data).decode("ascii", "replace"))
    print("  wrote %d bytes (byte %#x: %#04x -> %#04x)" % (len(data), PATCH_OFF, OLD_BYTE, NEW_BYTE))
    print("  byte context:   %s" % bytes(data[PROGRAM_OFF - 8:PROGRAM_OFF + 28]).hex(" "))
    print()
    print("Expect on the next boot, in place of the keybagd reboot:")
    print("  com.apple.xpc.launchd (keybag) <Notice>: optional boot task not present")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
