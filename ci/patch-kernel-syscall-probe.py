#!/usr/bin/env python3
"""HAKIOS-SYSCALL-PROBE: do csops / csops_audittoken syscalls reach the kernel at all?

The csops probes inside bsd/kern/kern_proc.c never printed even though the kernel that booted
disassembles with them (build 108), while userspace keeps reporting

    SecTaskLoadEntitlements failed error=22 cs_flags=26000001

Instrument the syscall entry (bsd/dev/arm/systemcalls.c): print codes 169 (csops) and
170 (csops_audittoken) with the caller pid.  Also print a build marker at the top of bsd_init
so a log can be tied to this build.

    python3 ci/patch-kernel-syscall-probe.py <xnu tree>
"""
import pathlib
import sys

MARK = "HAKIOS-SYSCALL-PROBE"
BUILD_MARK = "HAKIOS-BUILD: syscall probe"


def find(root, name):
    hits = [p for p in root.rglob(name) if p.is_file()]
    return hits[0] if hits else None


def main() -> int:
    root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "xnu")
    ok = True

    f = root / "bsd" / "dev" / "arm" / "systemcalls.c"
    if not f.exists():
        f = find(root, "systemcalls.c")
    if f is None:
        print("patch-syscall-probe: MISS systemcalls.c")
        ok = False
    else:
        t = f.read_text(encoding="utf-8", errors="replace")
        if MARK in t:
            print("patch-syscall-probe: already applied")
        else:
            anchor = "\tcode = arm_get_syscall_number(state);\n"
            if anchor not in t:
                print("patch-syscall-probe: MISS syscall-number anchor")
                ok = False
            else:
                t = t.replace(anchor, anchor + (
                    "\t/* @MARK@: which csops edges reach the kernel */\n"
                    "\tif (code == 169 || code == 170) {\n"
                    "\t\tprintf(\"HAKIOS-SYS: code=%d pid=%d\\n\", (int)code, proc_pid(proc));\n"
                    "\t}\n"
                ).replace("@MARK@", MARK), 1)
                f.write_text(t, encoding="utf-8")
                print("patch-syscall-probe: syscall entry instrumented")

    g = root / "bsd" / "kern" / "bsd_init.c"
    if g.exists():
        t = g.read_text(encoding="utf-8", errors="replace")
        if BUILD_MARK not in t:
            anchor = "\tprintf(copyright);\n"
            if anchor in t:
                t = t.replace(anchor, "\tprintf(\"" + BUILD_MARK + "\\n\");\n" + anchor, 1)
                g.write_text(t, encoding="utf-8")
                print("patch-syscall-probe: build marker added")
            else:
                print("patch-syscall-probe: MISS copyright anchor")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
