#!/usr/bin/env python3
"""HAKIOS-NOCOREDUMP: no core files for crashed processes (bring-up).

Every crashed daemon made the kernel try to write a core file: the loader's write window is
slow and the segments are hundreds of megabytes, so each attempt costs ~10 s
("coredump (launchd_cache_lo, pid 24): failed to write segment ... took 9.8 seconds",
"Failed to generate core file for pid: 24: error 14") and the boot stalls or resets long
before the daemons get going.  During bring-up the core files are not readable anyway
(ReportCrash cannot write them to our data volume): skip them outright.

Patches coredump() in bsd/kern/kern_core.c to return 0 before doing anything.

    python3 ci/patch-kernel-nocoredump.py <xnu tree>
"""
import pathlib
import sys

MARK = "HAKIOS-NOCOREDUMP"

ANCHORS = [
    "int\ncoredump(proc_t core_proc, uint32_t reserve_mb, int coredump_flags)\n{\n",
]

BLOCK = (
    "\t/* " + MARK + ": no core files during bring-up (each one cost ~10 s of the boot) */\n"
    "\treturn 0;\n"
)


def main() -> int:
    root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "xnu")
    f = next(root.rglob("bsd/kern/kern_core.c"), None)
    if f is None:
        print("patch-nocoredump: MISS bsd/kern/kern_core.c")
        return 1
    text = f.read_text(encoding="utf-8", errors="replace")
    if MARK in text:
        print("patch-nocoredump: already applied")
        return 0
    installed = False
    for a in ANCHORS:
        if a in text:
            text = text.replace(a, a + BLOCK, 1)
            installed = True
            break
    if not installed:
        # tolerate a changed parameter list: coredump(proc_t...) then its opening brace
        import re
        m = re.search(r"\ncoredump\(proc_t[^\n]*\n\{\n", text)
        if m is not None:
            text = text[:m.end()] + BLOCK + text[m.end():]
            installed = True
    if not installed:
        print("patch-nocoredump: MISS coredump() definition")
        return 1
    f.write_text(text, encoding="utf-8")
    print("patch-nocoredump: installed (coredump() returns 0)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
