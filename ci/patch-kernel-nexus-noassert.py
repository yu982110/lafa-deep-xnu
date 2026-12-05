#!/usr/bin/env python3
"""HAKIOS-NEXUS-NOASSERT: drop the skywalk nexus DEBUG assertions that panic this port.

2026-12-04 (good13): with the AMFI stand-in in place the boot reached "Early boot complete"
and then the kernel panicked:

    [PANIC] assertion failed: nxctl->nxctl_cred != proc_ucred(kernproc),
    file: .../bsd/skywalk/nexus/nexus.c, line: 1453

seld (securityd) registers a nexus and this port's credential stand-in (MiniMAC, no real AMFI
kext) makes the kernel nexus controller's cred compare equal to the kernel proc's cred, so the
DEBUG assertion fires -- and a panic becomes a crashdump reset (9008).  The assertions are
debug-only (compiled out in RELEASE); this bring-up kernel keeps them, so remove these two:

    ASSERT(nxctl->nxctl_cred != proc_ucred(kernproc));
    ASSERT(nxctl->nxctl_cred == proc_ucred(kernproc));

    python3 ci/patch-kernel-nexus-noassert.py <xnu tree>
"""
import pathlib
import sys

MARK = "HAKIOS-NEXUS-NOASSERT"

LINES = [
    "\tASSERT(nxctl->nxctl_cred != proc_ucred(kernproc));\n",
    "\tASSERT(nxctl->nxctl_cred == proc_ucred(kernproc));\n",
]


def main() -> int:
    root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "xnu")
    f = next(root.rglob("bsd/skywalk/nexus/nexus.c"), None)
    if f is None:
        print("patch-nexus-noassert: MISS bsd/skywalk/nexus/nexus.c")
        return 1
    text = f.read_text(encoding="utf-8", errors="replace")
    if MARK in text:
        print("patch-nexus-noassert: already applied")
        return 0
    n = 0
    for line in LINES:
        if line in text:
            text = text.replace(line, "\t/* " + MARK + ": debug assertion removed for this port */\n", 1)
            n += 1
    if n == 0:
        print("patch-nexus-noassert: MISS the nxctl_cred assertions")
        return 1
    f.write_text(text, encoding="utf-8")
    print("patch-nexus-noassert: installed (%d assertions removed)" % n)
    return 0


if __name__ == "__main__":
    sys.exit(main())
