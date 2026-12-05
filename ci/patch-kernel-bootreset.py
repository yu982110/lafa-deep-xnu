#!/usr/bin/env python3
"""HAKIOS-BOOTRESET: reuse the same-SoC watchdog implementation, verbatim.

Not invented here: this appends the watchdog half of `xl8757/myron-ios26`
package/BootReset.c (MIT) -- the SM8850 (Redmi K90 Pro Max "myron") iOS 26 port -- which itself
matches UniXNU-sheng's BootReset.c.  It is the Gunyah protocol for this SoC family:

    STATUS (0x86000006) once; with uefi-watchdog=1 (firmware handed over an armed 30 s timer)
    only PING (0x86000007); otherwise CONTROL(0x86000005, DISABLE=2) + SET_TIME(0x86000008,
    30000 ms) + CONTROL(ENABLE=3); then a MAXPRI_KERNEL thread PINGs every IOSleep(10000).

The code is appended to osfmk/arm64/loader_return.c (it already has loader_log_line, PE_parse_boot_argn,
kernel threads and delay helpers) and started from a late EARLY_BOOT startup when the device is
booted with uefi-watchdog=1.  The same-SoC source is kept byte-for-byte in
ci/bootreset_wdt_ref.inc (only its file includes are stripped; the header files are already in scope).

    python3 ci/patch-kernel-bootreset.py <xnu tree>
"""
import pathlib
import sys

MARK = "HAKIOS-BOOTRESET"

INCLUDES = (
    "#include <kern/thread.h>        /* " + MARK + " */\n"
    "#include <machine/machine_routines.h>  /* " + MARK + ": ml_io_map_unmappable/ml_io_unmap */\n"
    "#include <IOKit/IOLib.h>        /* " + MARK + ": IOSleep, IOLog */\n"
)
INCLUDE_ANCHOR = "#include <kern/thread_call.h>\n"

HOOK = r'''
/* HAKIOS-BOOTRESET: start the same-SoC (myron/UniXNU) Gunyah watchdog service. */
__startup_func
static void
hakios_bootreset_init(void)
{
	char text[192];
	uint32_t inherited = 0;
	int rc;

	PE_parse_boot_argn("uefi-watchdog", &inherited, sizeof(inherited));
	if (!inherited) {
		return;
	}
	rc = boot_reset_watchdog(0, text, sizeof(text));
	loader_log_line(text);
	if (rc != 0) {
		loader_log_line("HAKIOS-BOOTRESET: watchdog service did not start\n");
	}
	/* HAKIOS-BOOTRESET: read the PMIC SDAM reboot-reason cell (the same-SoC
	 * boot_reset_probe): the black box then says what went around last time. */
	{
		char ptext[256];
		int prc = boot_reset_probe(ptext, sizeof(ptext));
		(char)prc;
		loader_log_line(ptext);
	}
}
STARTUP(EARLY_BOOT, STARTUP_RANK_LAST, hakios_bootreset_init);
'''


def main() -> int:
    root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "xnu")
    ref = pathlib.Path(__file__).resolve().parent / "bootreset_full_ref.inc"
    if not ref.exists():
        print("patch-bootreset: MISS ci/bootreset_wdt_ref.inc")
        return 1
    f = next(root.rglob("osfmk/arm64/loader_return.c"), None)
    if f is None:
        print("patch-bootreset: MISS osfmk/arm64/loader_return.c")
        return 1
    text = f.read_text(encoding="utf-8", errors="replace")
    if MARK in text:
        print("patch-bootreset: already applied")
        return 0
    if INCLUDE_ANCHOR not in text:
        print("patch-bootreset: MISS include anchor")
        return 1
    refcode = ref.read_text(encoding="utf-8", errors="replace")
    text = text.replace(INCLUDE_ANCHOR, INCLUDE_ANCHOR + INCLUDES, 1)
    text = text + "\n" + refcode + "\n" + HOOK
    f.write_text(text, encoding="utf-8")
    print("patch-bootreset: installed (myron/UniXNU Gunyah watchdog, uefi-watchdog=1)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
