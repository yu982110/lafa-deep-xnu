#!/usr/bin/env python3
"""HAKIOS-WDT-SVC: a real watchdog service thread (ported from UniXNU-sheng BootReset.c).

Why: the firmware (ABL/Gunyah) hands over an *armed* 30 s virtual watchdog.  UniXNU documents the
protocol (UniXNU/UniXNU-sheng/package/BootReset.c):

    "Gunyah accepts watchdog timeouts up to 32000 ms.  Firmware hands over an armed 30000 ms
     timer; this kernel pings it every 10 s until the unattended deadline."

and services it from a dedicated MAXPRI_KERNEL thread that PINGs every 10 s.  This port's
hv_wdt_pet is a low-priority thread_call feeding PET every 10 s and (since patch-hv-wdt-settime)
SET_TIME every 5 s; it is not the same discipline and the 56-89 s PS_HOLD resets remain.

This patch adds that service next to it, behind new boot args, so the run can switch to it without
touching the existing code:

    wdt_svc=1            enable the service
    uefi_watchdog=1      the firmware armed it: only PING (do not disable/set/enable)

It also logs the SMC return codes (status/set/enable) and the ping count into the loader ring, so
the black box says whether the hypervisor accepted the feed.

    python3 ci/patch-kernel-wdt-service.py <xnu tree>
"""
import pathlib
import sys

MARK = "HAKIOS-WDT-SVC"

INCLUDE_ANCHOR = "#include <kern/thread_call.h>\n"

CODE = r'''
/*
 * HAKIOS-WDT-SVC: the Gunyah inherited watchdog, serviced the way UniXNU does it
 * (UniXNU-sheng package/BootReset.c): STATUS once, then either PING-only when the firmware armed
 * the timer (uefi_watchdog=1), or disable + SET_TIME(30000) + enable when it did not; then a
 * MAXPRI_KERNEL thread PINGs every 10 s.  Boot arg wdt_svc=1.
 */
#define WDT_SVC_CONTROL   0x86000005u
#define WDT_SVC_STATUS    0x86000006u
#define WDT_SVC_PET       0x86000007u
#define WDT_SVC_SET_TIME  0x86000008u
#define WDT_SVC_MS        30000u
#define WDT_SVC_DISABLE   2u
#define WDT_SVC_ENABLE    3u

static volatile uint32_t wdt_svc_stats[5];      /* status, set, enable, pings, reserved */
static thread_t wdt_svc_threadp;

static uint64_t
wdt_svc_smc(uint64_t fid, uint64_t a1, uint64_t a2, uint64_t *r2)
{
	register uint64_t x0 __asm__("x0") = fid;
	register uint64_t x1 __asm__("x1") = a1;
	register uint64_t x2 __asm__("x2") = a2;
	register uint64_t x3 __asm__("x3") = 0;

	__asm__ volatile ("smc #0" : "+r" (x0), "+r" (x1), "+r" (x2), "+r" (x3) : :
	    "memory", "x4", "x5", "x6", "x7", "x8", "x9", "x10", "x11", "x12", "x13", "x14", "x15",
	    "x16", "x17");
	if (r2 != NULL) {
		*r2 = x2;
	}
	return x0;
}

static void
wdt_svc_thread(void *arg, wait_result_t wr)
{
	char line[160];

	(void)arg;
	(void)wr;
	thread_set_thread_name(current_thread(), "hakios_wdt");
	for (;;) {
		wdt_svc_smc(WDT_SVC_PET, 0, 0, NULL);
		wdt_svc_stats[3]++;
		if ((wdt_svc_stats[3] % 6u) == 0) {
			snprintf(line, sizeof(line),
			    "HAKIOS-WDT-SVC pings=%u status=%d set=%d en=%d\n",
			    (unsigned)wdt_svc_stats[3], (int)wdt_svc_stats[0],
			    (int)wdt_svc_stats[1], (int)wdt_svc_stats[2]);
			loader_log_line(line);
		}
		delay_for_interval(10, NSEC_PER_SEC);
	}
}

__startup_func
static void
wdt_svc_init(void)
{
	uint32_t svc = 0, inherited = 0;
	uint64_t r, st;
	thread_t thread;

	PE_parse_boot_argn("wdt_svc", &svc, sizeof(svc));
	if (!svc) {
		return;
	}
	PE_parse_boot_argn("uefi_watchdog", &inherited, sizeof(inherited));
	st = wdt_svc_smc(WDT_SVC_STATUS, 0, 0, NULL);
	wdt_svc_stats[0] = (uint32_t)st;
	if (!inherited) {
		wdt_svc_smc(WDT_SVC_CONTROL, WDT_SVC_DISABLE, 0, NULL);
		r = wdt_svc_smc(WDT_SVC_SET_TIME, WDT_SVC_MS, WDT_SVC_MS, NULL);
		wdt_svc_stats[1] = (uint32_t)r;
		r = wdt_svc_smc(WDT_SVC_CONTROL, WDT_SVC_ENABLE, 0, NULL);
		wdt_svc_stats[2] = (uint32_t)r;
	} else {
		wdt_svc_smc(WDT_SVC_PET, 0, 0, NULL);
	}
	{
		char line[128];

		snprintf(line, sizeof(line), "HAKIOS-WDT-SVC start status=%d set=%d en=%d inherited=%u\n",
		    (int)wdt_svc_stats[0], (int)wdt_svc_stats[1], (int)wdt_svc_stats[2],
		    (unsigned)inherited);
		loader_log_line(line);
	}
	/* MAXPRI_KERNEL: the ping must run even while userland boot hogs the CPU. */
	if (kernel_thread_start_priority(wdt_svc_thread, NULL, MAXPRI_KERNEL, &thread) == KERN_SUCCESS) {
		wdt_svc_threadp = thread;
		thread_deallocate(thread);
	} else {
		loader_log_line("HAKIOS-WDT-SVC: kernel_thread_start_priority failed\n");
	}
}
STARTUP(EARLY_BOOT, STARTUP_RANK_LAST, wdt_svc_init);
'''


def main() -> int:
    root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "xnu")
    f = next(root.rglob("osfmk/arm64/loader_return.c"), None)
    if f is None:
        print("patch-wdt-service: MISS osfmk/arm64/loader_return.c")
        return 1
    text = f.read_text(encoding="utf-8", errors="replace")
    if MARK in text:
        print("patch-wdt-service: already applied")
        return 0
    if INCLUDE_ANCHOR not in text:
        print("patch-wdt-service: MISS include anchor")
        return 1
    text = text.replace(INCLUDE_ANCHOR, INCLUDE_ANCHOR + "#include <kern/thread.h>   /* HAKIOS-WDT-SVC */\n", 1)
    text = text + CODE
    f.write_text(text, encoding="utf-8")
    print("patch-wdt-service: installed (MAXPRI kernel thread, 10 s PING, stat line)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
