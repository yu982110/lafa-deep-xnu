#!/usr/bin/env python3
"""HAKIOS-SIGTRAP-PROBE: who sends SIGTRAP to a process?

tccd (and other daemons) die with exit reason rv 133 = SIGTRAP, but the userspace-fault probe in
bsd/uxkern/ux_exception.c never fires, so the signal does not come from a user Mach exception
converted by handle_ux_exception.  Print every SIGTRAP handed to psignal_internal(), with the
kernel return address of the sender so it can be symbolized offline:

    HAKIOS-SIGTRAP: pid=%d caller=%p

Idempotent.

    python3 ci/patch-kernel-sigtrap-probe.py <xnu tree>
"""
import pathlib
import sys

MARK = "HAKIOS-SIGTRAP-PROBE"

# first statement of psignal_internal's body
ANCHOR = (
    "psignal_internal(proc_t p, task_t task, thread_t thread, int flavor, int signum, os_reason_t signal_reason)\n"
    "{\n"
)

PROBE = (
    "\t/* " + MARK + ": record who raises SIGTRAP (tccd dies with rv 133 and no ux trace) */\n"
    "\tif (signum == SIGTRAP) {\n"
    "\t\tprintf(\"" + MARK + ": pid=%d caller=%p\\n\", proc_pid(p), __builtin_return_address(0));\n"
    "\t}\n"
)


def main() -> int:
    root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "xnu")
    f = root / "bsd" / "kern" / "kern_sig.c"
    if not f.exists():
        hits = list(root.rglob("bsd/kern/kern_sig.c"))
        if not hits:
            print("patch-sigtrap-probe: MISS kern_sig.c")
            return 1
        f = hits[0]
    t = f.read_text(encoding="utf-8", errors="replace")
    if MARK in t:
        print("patch-sigtrap-probe: already applied")
        return 0
    if ANCHOR not in t:
        print("patch-sigtrap-probe: MISS psignal_internal anchor")
        return 1
    t = t.replace(ANCHOR, ANCHOR + PROBE, 1)
    f.write_text(t, encoding="utf-8")
    print("patch-sigtrap-probe: SIGTRAP senders instrumented")
    return 0


if __name__ == "__main__":
    sys.exit(main())
