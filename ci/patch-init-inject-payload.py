#!/usr/bin/env python3
"""HAKIOS-INJECT-PAYLOAD: read the injection list from our payload, not the system image.

init printed at boot (good41):

    init: library insertion: /redwood/lib/libhakios.dylib backboardd containermanagerd
      containermanagerd_system;/redwood/lib/libhakios.sb.dylib SpringBoard;...

while the payload's etc/inject.conf carries the atomic-write shim for keybagd and
usermanagerd.  The list read comes from the system volume, so the payload's file never takes
effect and the shim never reaches those daemons.

configure_inject() reads in_image(path); on this boot in_image points at the switched-to system
root, not at the payload (mounted as /redwood).  Read /redwood first and fall back to the old
path; the payload is the copy each test can edit.

Idempotent.

    python3 ci/patch-init-inject-payload.py <userland dir>
"""
import pathlib
import sys

MARK = "HAKIOS-INJECT-PAYLOAD"

OLD = '\tlong n = (long)read_whole(in_image("/etc/inject.conf"), conf, sizeof(conf));\n'

NEW = (
    "\t/* " + MARK + ": the payload's list is the one this port edits; on a boot whose\n"
    "\t * in_image() points at the system volume the payload is at /redwood, so try that\n"
    "\t * first and fall back to the old path. */\n"
    "\tlong n = (long)read_whole(\"/redwood/etc/inject.conf\", conf, sizeof(conf));\n"
    "\n"
    "\tif (n < 0) {\n"
    "\t\tn = (long)read_whole(in_image(\"/etc/inject.conf\"), conf, sizeof(conf));\n"
    "\t}\n"
)


def main() -> int:
    root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "hakios/userland")
    init = root / "src" / "init.c"
    if not init.exists():
        hits = list(root.rglob("src/init.c"))
        init = hits[0] if hits else None
    if init is None:
        print("patch-init-inject-payload: MISS init.c")
        return 1
    t = init.read_text(encoding="utf-8", errors="replace")
    if MARK in t:
        print("patch-init-inject-payload: already applied")
        return 0
    if OLD not in t:
        print("patch-init-inject-payload: MISS read_whole anchor")
        return 1
    t = t.replace(OLD, NEW, 1)
    init.write_text(t, encoding="utf-8")
    print("patch-init-inject-payload: injection list read from /redwood first")
    return 0


if __name__ == "__main__":
    sys.exit(main())
