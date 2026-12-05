#!/usr/bin/env python3
"""HAKIOS-WDT-SETTIME: the kernel must SET_TIME, not just PET.

The loader arms the Qualcomm hypervisor's virtual watchdog before the kernel starts
(wdt_arm(): SMC VIRT_WDT_SET_TIME, deadline 30-65 s) and its watch loop only re-arms it for
the first seconds of a run.  The kernel's hv_wdt_pet (osfmk/arm64/loader_return.c) calls only
VIRT_WDT_PET (0x86000007) -- on this hypervisor PET is a health counter, it does NOT move the
bite deadline.  So every run dies 56-89 s in with a PS_HOLD reset and no kernel log (the ABL
records "crash Fulldump", the phone comes back in 9008).

Fix: in hv_wdt_pet also call VIRT_WDT_SET_TIME (0x86000008) with a 30 s deadline (the loader's
own wdt_set_ms(30000)), and feed it every 5 s instead of 10 s.

    python3 ci/patch-kernel-hv-wdt-settime.py <xnu tree>
"""
import pathlib
import sys

MARK = "HAKIOS-WDT-SETTIME"

OLD_SECONDS = "#define HV_WDT_PET_SECONDS      10"
NEW_SECONDS = "#define HV_WDT_PET_SECONDS      5"

OLD_PET_TAIL = """		__asm__ volatile ("smc #0" : "+r" (x0), "+r" (x1), "+r" (x2), "+r" (x3) : :
		    "x4", "x5", "x6", "x7", "x8", "x9", "x10", "x11", "x12", "x13", "x14", "x15", "x16", "x17");
	}
"""

NEW_PET_TAIL = """		__asm__ volatile ("smc #0" : "+r" (x0), "+r" (x1), "+r" (x2), "+r" (x3) : :
		    "x4", "x5", "x6", "x7", "x8", "x9", "x10", "x11", "x12", "x13", "x14", "x15", "x16", "x17");
		/*
		 * """ + MARK + """: PET does not move the bite deadline on this hypervisor -- only
		 * SET_TIME does (the loader's wdt_set_ms(30000)); call it too, or the run dies ~65 s
		 * in with a PS_HOLD reset that leaves no kernel log (the ABL says "crash Fulldump").
		 */
		{
			register uint64_t s0 __asm__("x0") = 0x86000008u;   /* VIRT_WDT_SET_TIME */
			register uint64_t s1 __asm__("x1") = 30000u;
			register uint64_t s2 __asm__("x2") = 30000u;
			register uint64_t s3 __asm__("x3") = 0;

			__asm__ volatile ("smc #0" : "+r" (s0), "+r" (s1), "+r" (s2), "+r" (s3) : :
			    "x4", "x5", "x6", "x7", "x8", "x9", "x10", "x11", "x12", "x13", "x14", "x15", "x16", "x17");
		}
	}
"""


def main() -> int:
    root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "xnu")
    f = next(root.rglob("osfmk/arm64/loader_return.c"), None)
    if f is None:
        print("patch-wdt-settime: MISS osfmk/arm64/loader_return.c")
        return 1
    text = f.read_text(encoding="utf-8", errors="replace")
    if MARK in text:
        print("patch-wdt-settime: already applied")
        return 0
    if OLD_SECONDS not in text:
        print("patch-wdt-settime: MISS HV_WDT_PET_SECONDS")
        return 1
    if OLD_PET_TAIL not in text:
        print("patch-wdt-settime: MISS hv_wdt_pet tail")
        return 1
    text = text.replace(OLD_SECONDS, NEW_SECONDS, 1)
    text = text.replace(OLD_PET_TAIL, NEW_PET_TAIL, 1)
    f.write_text(text, encoding="utf-8")
    print("patch-wdt-settime: installed (SET_TIME 30 s every 5 s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
