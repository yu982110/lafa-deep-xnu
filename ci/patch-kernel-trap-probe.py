#!/usr/bin/env python3
"""HAKIOS-TRAP-PROBE: log the userspace pc/lr of a signal-generating Mach exception.

tccd (and others) die with exit reason rv 133 = SIGTRAP, and nothing in the log says where.
Every userspace crash on iOS is delivered through bsd/uxkern/ux_exception.c:

    handle_ux_exception(thread, exception, code, subcode)  -> ux_exception() -> SIGTRAP / SIGSEGV / ...

so this patch prints exception, code, pc and lr from the thread's saved state for the faulting
exceptions.  The user pc can then be turned into a symbol offline against the dyld shared cache.

Idempotent.

    python3 ci/patch-kernel-trap-probe.py <xnu tree>
"""
import pathlib
import sys

MARK = "HAKIOS-TRAP-PROBE"

# inserted right after the signal is translated, where `thread`, `p` and the saved state are live
ANCHOR = "\tint ux_signal = ux_exception(exception, code, subcode);\n"

PROBE = (
    "\n\t/* " + MARK + ": where did userspace fault? */\n"
    "\tif (exception == EXC_BREAKPOINT || exception == EXC_BAD_INSTRUCTION ||\n"
    "\t    exception == EXC_BAD_ACCESS) {\n"
    "\t\tstruct arm_saved_state *trap_st = get_user_regs(thread);\n"
    "\t\tuint64_t trap_pc = trap_st ? (uint64_t)get_saved_state_pc(trap_st) : 0;\n"
    "\t\tuint64_t trap_lr = trap_st ? (uint64_t)get_saved_state_lr(trap_st) : 0;\n"
    "\t\tprintf(\"" + MARK + ": pid=%d exc=%d code=%lld sub=%lld pc=%llx lr=%llx\\n\",\n"
    "\t\t    proc_pid(p), exception, (long long)code, (long long)subcode,\n"
    "\t\t    (unsigned long long)trap_pc, (unsigned long long)trap_lr);\n"
    "\t}\n"
)

EXTERN_DECL = (
    "\n/* " + MARK + ": the arm64 thread saved state, for the fault address probe */\n"
    "#include <mach/arm/thread_status.h>\n"
    "extern struct arm_saved_state *get_user_regs(thread_t);\n"
)


def main() -> int:
    root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "xnu")
    f = root / "bsd" / "uxkern" / "ux_exception.c"
    if not f.exists():
        hits = list(root.rglob("bsd/uxkern/ux_exception.c"))
        if not hits:
            print("patch-trap-probe: MISS ux_exception.c")
            return 1
        f = hits[0]
    t = f.read_text(encoding="utf-8", errors="replace")
    if MARK in t:
        print("patch-trap-probe: already applied")
        return 0
    if ANCHOR not in t:
        print("patch-trap-probe: MISS ux_signal anchor")
        return 1
    t = t.replace(ANCHOR, ANCHOR + PROBE, 1)
    anchor2 = "#include <sys/ux_exception.h>\n"
    if anchor2 in t and "mach/arm/thread_status.h" not in t:
        t = t.replace(anchor2, anchor2 + EXTERN_DECL, 1)
    f.write_text(t, encoding="utf-8")
    print("patch-trap-probe: userspace fault pc/lr logging added")
    return 0


if __name__ == "__main__":
    sys.exit(main())
