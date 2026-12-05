#!/usr/bin/env python3
"""HAKIOS-RESET-HOOKS: name (and stop) the paths that halt/restart the platform.

2026-12-04 (good14): the nexus DEBUG panic is gone, no `[PANIC]` in the log, no reboot(2) and
no host_reboot line -- yet the phone still comes back in 9008.  The remaining ways for the
guest to reset the platform are the halt path (halt_all_cpus -> PEHaltRestart) and PEHaltRestart
called directly (e.g. by a watchdog).  Patch both to log who/what and then spin, so the loader
sees a silent kernel, writes the log, and the machine stays up (no PS_HOLD surprise).

Also instrument hv_wdt_pet (osfmk/arm64/loader_return.c): print the SMC return codes of
VIRT_WDT_PET / VIRT_WDT_SET_TIME once in a while, to see whether the watchdog feed is accepted.

    python3 ci/patch-kernel-reset-hooks.py <xnu tree>
"""
import pathlib
import sys

MARK = "HAKIOS-RESET-HOOKS"

DECL = "extern void loader_log_line(const char *line);   /* " + MARK + " */\n"
DECL_CPP = "extern \"C\" void loader_log_line(const char *line);   /* " + MARK + " */\n"

HALT_ANCHOR = """__attribute__((noreturn))
void
halt_all_cpus(boolean_t reboot)
{
"""
HALT_BLOCK = (
    "\t/* " + MARK + ": who asked for the halt?  Say it, then spin (do not reset). */\n"
    "\tloader_log_line(\"HAKIOS-RESET halt_all_cpus -- blocked, spinning\\n\");\n"
    "\tfor (;;) {\n"
    "\t\t;\n"
    "\t}\n"
)

PE_ANCHOR = """int
PEHaltRestart(unsigned int type)
{
"""
PE_BLOCK = (
    "\t/* " + MARK + ": PEHaltRestart blocked, spinning; the loader reports the hang */\n"
    "\tloader_log_line(\"HAKIOS-RESET PEHaltRestart -- blocked, spinning\\n\");\n"
    "\tfor (;;) {\n"
    "\t\t;\n"
    "\t}\n"
)

WDT_ANCHOR = """\t\t__asm__ volatile (\"smc #0\" : \"+r\" (x0), \"+r\" (x1), \"+r\" (x2), \"+r\" (x3) : :
\t\t    \"x4\", \"x5\", \"x6\", \"x7\", \"x8\", \"x9\", \"x10\", \"x11\", \"x12\", \"x13\", \"x14\", \"x15\", \"x16\", \"x17\");
"""
WDT_BLOCK = (
    "\t\t/* " + MARK + ": the PET's SMC return code (0 = accepted) */\n"
    "\t\t{\n"
    "\t\t\tstatic uint32_t wdt_prints;\n"
    "\n"
    "\t\t\tif ((wdt_prints++ % 30) == 0) {\n"
    "\t\t\t\tchar lafa_wb[96];\n"
    "\n"
    "\t\t\t\tsnprintf(lafa_wb, sizeof(lafa_wb), \"HAKIOS-WDT pet rc=%x\\n\", (unsigned)x0);\n"
    "\t\t\t\tloader_log_line(lafa_wb);\n"
    "\t\t\t}\n"
    "\t\t}\n"
)


def insert_after(f: pathlib.Path, anchor: str, block: str, what: str, cpp: bool = False) -> bool:
    text = f.read_text(encoding="utf-8", errors="replace")
    if MARK in text:
        print("patch-reset-hooks: already applied")
        return True
    if anchor not in text:
        print("patch-reset-hooks: MISS %s" % what)
        return False
    text = text.replace(anchor, anchor + block, 1)
    decl = DECL_CPP if cpp else DECL
    if decl not in text:
        text = decl + text
    f.write_text(text, encoding="utf-8")
    print("patch-reset-hooks: %s patched" % what)
    return True


def main() -> int:
    root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "xnu")
    ok = True
    f = next(root.rglob("osfmk/arm64/machine_routines.c"), None)
    ok = insert_after(f, HALT_ANCHOR, HALT_BLOCK, "halt_all_cpus") and ok if f else False
    f = next(root.rglob("iokit/Kernel/IOPlatformExpert.cpp"), None)
    ok = insert_after(f, PE_ANCHOR, PE_BLOCK, "PEHaltRestart", cpp=True) and ok if f else False
    f = next(root.rglob("osfmk/arm64/loader_return.c"), None)
    if f is not None:
        text = f.read_text(encoding="utf-8", errors="replace")
        if MARK not in text and WDT_ANCHOR in text:
            text = text.replace(WDT_ANCHOR, WDT_ANCHOR + WDT_BLOCK, 1)
            if DECL not in text:
                text = DECL + text
            f.write_text(text, encoding="utf-8")
            print("patch-reset-hooks: hv_wdt_pet rc print added")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
