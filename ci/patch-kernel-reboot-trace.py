#!/usr/bin/env python3
"""HAKIOS-REBOOT-TRACE: name whoever asks the kernel to reset, and do not actually reset.

The loader alone survives 663 s (2026-11-22 16:16), so the platform has no timer that kills the
machine: every 56-89 s death comes from the guest.  The kernel is idle (launchd in kevent) when
it happens, the reset is PS_HOLD and the ABL records "kernel crash Fulldump", and the per-syscall
log only watches launchd/backboardd/logd -- a reboot(2) from any other daemon leaves no trace.

Two guest paths reach the reset:

  * bsd/kern/kern_shutdown.c, reboot_kernel(int howto, char *message) -- the reboot(2) syscall;
  * osfmk/kern/machine.c, host_reboot(host_priv_t, int options)    -- the MACH host_priv call,
    which a privileged daemon (watchdogd, logd, libignition) can make directly; it calls
    halt_all_cpus()/PEHaltRestart(), i.e. PS_HOLD, and bypasses reboot(2) entirely.

Patch both: log the caller (pid + comm + howto/options) through the loader's log hook and return
without resetting.  If a userspace daemon is the killer the run survives and the line names it;
if the machine still resets, neither path is it and the next step is the SMC audit.

Idempotent; exits 0 when already applied, 1 when no anchor is found.

    python3 ci/patch-kernel-reboot-trace.py <xnu tree>
"""
import pathlib
import re
import sys

MARK = "HAKIOS-REBOOT-TRACE"

DECL = "extern void loader_log_line(const char *line);   /* " + MARK + " */\n"

# --- reboot(2): bsd/kern/kern_shutdown.c -----------------------------------
KERNEL_ANCHOR = "reboot_kernel(int howto, char *message)\n{\n"

KERNEL_BLOCK = (
    "\t/* " + MARK + ": who is asking for the reset?  Print it and do not reset. */\n"
    "\t{\n"
    "\t\tchar lafa_rb[192];\n"
    "\t\tproc_t lafa_p = current_proc();\n"
    "\t\tint lafa_pid = (lafa_p != NULL) ? proc_pid(lafa_p) : 0;\n"
    "\t\tconst char *lafa_comm = (lafa_p != NULL) ? lafa_p->p_comm : \"?\";\n"
    "\n"
    "\t\tsnprintf(lafa_rb, sizeof(lafa_rb), "
    "\"HAKIOS-REBOOT syscall pid=%d comm=%s howto=%x msg=%s\\n\",\n"
    "\t\t    lafa_pid, lafa_comm, (unsigned)howto, (message != NULL) ? message : \"\");\n"
    "\t\tloader_log_line(lafa_rb);\n"
    "\t\treturn 0;\n"
    "\t}\n"
)

# older trees: the reboot(2) wrapper itself.
WRAPPER_ANCHORS = [
    "int\nreboot(proc_t p, struct reboot_args *uap, int32_t *retval)\n{\n",
    "int\nreboot(proc_t p, struct reboot_args *uap, __unused int32_t *retval)\n{\n",
]

WRAPPER_BLOCK = (
    "\t/* " + MARK + ": who is rebooting the machine?  Print it and do not reset. */\n"
    "\t{\n"
    "\t\tchar lafa_rb[160];\n"
    "\t\tint lafa_rbp = 0;\n"
    "\n"
    "\t\tif (p != NULL) {\n"
    "\t\t\tlafa_rbp = proc_pid(p);\n"
    "\t\t}\n"
    "\t\tsnprintf(lafa_rb, sizeof(lafa_rb), "
    "\"HAKIOS-REBOOT wrapper pid=%d comm=%s howto=%x\\n\",\n"
    "\t\t    lafa_rbp, (p != NULL) ? p->p_comm : \"?\", (unsigned)uap->opt);\n"
    "\t\tloader_log_line(lafa_rb);\n"
    "\t\treturn 0;\n"
    "\t}\n"
)

# --- host_reboot MACH call: osfmk/kern/machine.c ---------------------------
HOST_BLOCK = (
    "\t/* " + MARK + ": the MACH host_priv reset path (watchdogd, logd) -- block it. */\n"
    "\tloader_log_line(\"HAKIOS-REBOOT host: host_reboot() called -- reset blocked\\n\");\n"
    "\treturn KERN_SUCCESS;\n"
)


def patch_reboot_kernel(f: pathlib.Path) -> bool:
    text = f.read_text(encoding="utf-8", errors="replace")
    if MARK in text:
        return True
    for a in [KERNEL_ANCHOR] + WRAPPER_ANCHORS:
        if a in text:
            blk = KERNEL_BLOCK if a == KERNEL_ANCHOR else WRAPPER_BLOCK
            text = text.replace(a, a + blk, 1)
            if DECL not in text:
                text = DECL + text
            f.write_text(text, encoding="utf-8")
            print("patch-reboot-trace: reboot_kernel patched")
            return True
    m = re.search(r"\nreboot_kernel\([^\n]*\n\{\n", text)
    if m is not None:
        text = text[:m.end()] + KERNEL_BLOCK + text[m.end():]
        if DECL not in text:
            text = DECL + text
        f.write_text(text, encoding="utf-8")
        print("patch-reboot-trace: reboot_kernel patched (loose anchor)")
        return True
    print("patch-reboot-trace: MISS reboot_kernel")
    return False


def patch_host_reboot(f: pathlib.Path) -> bool:
    text = f.read_text(encoding="utf-8", errors="replace")
    if MARK + " host" in text:
        return True
    m = re.search(r"\nhost_reboot\(\n\thost_priv_t[^\n]*\n\t[^\n]*\)\n\{\n", text)
    if m is None:
        # single-line signature variant: host_reboot(host_priv_t host_priv, int options)
        m = re.search(r"\nhost_reboot\(host_priv_t[^\n]*\n\{\n", text)
    if m is None:
        print("patch-reboot-trace: MISS host_reboot")
        return False
    text = text[:m.end()] + HOST_BLOCK + text[m.end():]
    if DECL not in text:
        text = DECL + text
    f.write_text(text, encoding="utf-8")
    print("patch-reboot-trace: host_reboot patched")
    return True


def main() -> int:
    root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "xnu")
    ok = True
    kf = next(root.rglob("bsd/kern/kern_shutdown.c"), None)
    if kf is None:
        print("patch-reboot-trace: MISS bsd/kern/kern_shutdown.c")
        ok = False
    else:
        ok = patch_reboot_kernel(kf) and ok
    mf = next(root.rglob("osfmk/kern/machine.c"), None)
    if mf is None:
        print("patch-reboot-trace: MISS osfmk/kern/machine.c")
        ok = False
    else:
        ok = patch_host_reboot(mf) and ok
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
