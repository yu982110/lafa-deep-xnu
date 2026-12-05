#!/usr/bin/env python3
"""HAKIOS-LAFA-UFS-COLDSTART: power the UFS controller up and wake the HIBERN8 link.

hakios/drivers/storage/hakios.ufshc.c assumes that UEFI already brought the UFS controller
up: the probe reads CAP/HCS/HCE and expects the transfer list UEFI left running, and every path
after it only ever adds a list of its own.  A phone that starts without a computer is handed over
with that power gone -- ABL collapses the UFS PHY's GDSC (PWR_ON bit31 = 0, HCE = 0) and leaves
the UniPro link in HIBERN8 -- so the probe reads zeros and the first command never leaves the
host.  The kernel has to power the controller itself.

This patch adds to hakios/drivers/storage/hakios.ufshc.c the two steps Linux takes on the same
SoC (gdsc_enable() + ufshcd_hba_enable(), then ufshcd_uic_hibern8_exit()) and the boot-argument
branch that runs them:

  hc_ufs_poweron()       GCC: GDSCR SW_COLLAPSE (bit0) 0 and RETAIN_FF_ENABLE (bit11) 1, then the
                         AXI/AHB clock branches (bit0 EN 1, which clears CLK_OFF bit31), then poll
                         GDSCR.PWR_ON (bit31); then HCE (HC 0x34) = 1 and poll bit0.  Every
                         register transition goes out through hc_say().
  hc_ufs_hibern8_exit()  one UIC DME_HIBERNATE_EXIT (UICCMD 0x90 = 0x18, UICCMDARG1/2/3
                         (0x94/0x98/0x9c) = 0, IS (0x20) W1C (1<<10)|(1<<5)): wait IS.UCCS
                         (bit10), check the result code in UICCMDARG2[7:0], wait IS.UHXS (bit5),
                         and require HCS (0x30) UPMCRS (bits 10:8) == 1 (PWR_LOCAL).  HCS.UCRDY
                         (bit3) is waited for before anything is written.
  hc_ufs_coldstart()     the boot argument: 0/unset: nothing at all; 1: power on + wake;
                         2: wake the link only (a controller that is powered but left in HIBERN8).
                         It is called once, at the top of ufshc_probe(), before the first HC
                         register is read, and the probe's own ml_io_map() is made idempotent so
                         the mapping the cold start made is reused.

Boot arguments (the loader passes them next to ufs_native=; ufs_native= must be set too, because
ufshc_probe() is where the cold start is read from):

    ufs_coldstart=0    (or unset) nothing happens -- not one register is touched and the driver
                       behaves exactly as it did before.  This is the default.
    ufs_coldstart=1    power the controller (GCC clocks + GDSC + HCE), then wake the link.
    ufs_coldstart=2    only wake the link with DME_HIBERNATE_EXIT (the controller is up).

Expected lines in the kernel log (hc_say: the kernel console, and the kept lines are said again
into the loader's ring at hakios_ufs_quiesce() as "> ufs: coldstart: ..."):

    ufs: coldstart: ufs_coldstart=1: the controller is powered on, then the link is woken
    ufs: coldstart: GDSCR 00000000 before (PWR_ON 0, POWER_UP_COMPLETE 0, RETAIN_FF_ENABLE 0, SW_COLLAPSE 1)
    ufs: coldstart: GDSCR 88000800 written (SW_COLLAPSE 0, RETAIN_FF_ENABLE 1); AXI 20000000 -> 00000001, AHB 20000000 -> 00000001
    ufs: coldstart: GDSCR 88000801 after 153 us (PWR_ON 1)
    ufs: coldstart: HCE 00000000 -> 00000001 after 84 us
    ufs: coldstart: DME_HIBERNATE_EXIT: HCS 0000010f, IS 00000000 before
    ufs: coldstart: DME_HIBERNATE_EXIT done in 312 us: IS 00000400, HCS 0000010f (UPMCRS 1 = PWR_LOCAL)
    ufs: coldstart: the controller is up and the UniPro link is awake (UPMCRS 1); device initialization is not part of this step

... or, when a step fails, the line that says which: "PWR_ON 0 after 100000 us", "UCRDY still 0",
"no IS.UCCS", "answered result N in UICCMDARG2", "UPMCRS 0 = not PWR_LOCAL", "GCC does not map".

What this does NOT do yet (the next steps of the cold start, not part of this patch): A3 SMMU
bypass, A4/A5 device initialization -- the transfer list, UIC DME_GET/DME_SET configuration, and
the device's descriptors.  Until those are in, a standalone boot still ends with the probe's
"ufs: native: not used: ..." and reads through the loader; the lines above are what says the
power-on and the link wake worked.

Idempotent.  Nothing is written unless every place the patch goes is found: a tree without the
driver, or with a driver this patch does not know, prints MISS and exits 1.

    python3 ci/patch-kernel-ufs-coldstart.py hakios
    python3 ci/patch-kernel-ufs-coldstart.py hakios/xnu-src/xnu-8796.121.2
"""
import pathlib
import sys

MARK = "HAKIOS-LAFA-UFS-COLDSTART"

# ------------------------------------------------------------------------------------------------
# The exact places of the driver this patch goes, and what it puts there.  Every "old" must occur
# exactly once: if the driver has drifted, the patch says which place it did not find and writes
# nothing.

# The register defines, after the UFSHCI register block: the UIC command registers and the bits
# one DME_HIBERNATE_EXIT needs, then GCC's GDSC and clock branches.
DEFINES_OLD = "#define UFSHC_UTMRLRSR      0x80\n"
DEFINES_NEW = DEFINES_OLD + r'''/* UIC commands (JESD223): only DME_HIBERNATE_EXIT is sent here (HAKIOS-LAFA-UFS-COLDSTART). */
#define UFSHC_UICCMD        0x90
#define UFSHC_UICCMDARG1    0x94
#define UFSHC_UICCMDARG2    0x98
#define UFSHC_UICCMDARG3    0x9c
#define UIC_DME_HIBERNATE_EXIT  0x18
#define IS_UCCS             (1u << 10)          /* a UIC command has completed */
#define IS_UHXS             (1u << 5)           /* the link's hibern8 exit status */
#define HCS_UCRDY           (1u << 3)           /* the controller takes UIC commands */
#define HCS_UPMCRS_MASK     (7u << 8)           /* the UIC power mode: 1 = PWR_LOCAL */
#define UPMCRS_PWR_LOCAL    1u

/* GCC, the clock controller: the UFS PHY's GDSC and its two clock branches (HAKIOS-LAFA-UFS-COLDSTART). */
#define GCC_PHYS            0x100000ULL         /* the clock controller's registers */
#define GCC_UFS_PHY_WINDOW  0x77000             /* where the UFS PHY's GCC registers are mapped */
#define GCC_UFS_PHY_GDSCR   0x77004             /* bit31 PWR_ON, bit16 POWER_UP_COMPLETE,
                                                 * bit11 RETAIN_FF_ENABLE, bit0 SW_COLLAPSE */
#define GCC_UFS_PHY_AXI_ENABLE  0x77018         /* a clock branch: bit31 CLK_OFF, bit0 EN */
#define GCC_UFS_PHY_AHB_ENABLE  0x77024
#define GDSCR_PWR_ON        (1u << 31)
#define GDSCR_RETAIN_FF_ENABLE  (1u << 11)
#define GDSCR_SW_COLLAPSE   (1u << 0)
#define CLK_BRANCH_EN       (1u << 0)
'''

# The file's opening comment says the driver changes nothing of the controller's power; after this
# patch that is true of every boot except the one that asks for a cold start.
HEADER_OLD = " * slots when they do not finish at the end.\n"
HEADER_NEW = HEADER_OLD + r''' *
 * One exception, and only when the boot argument ufs_coldstart= asks for it
 * (HAKIOS-LAFA-UFS-COLDSTART): before the probe reads its first register, the controller is
 * powered on over GCC and the UniPro link is woken with one UIC DME_HIBERNATE_EXIT, because a
 * phone that starts without a computer is handed over with UFS powered down.
'''

# The two cold-start steps and the boot-argument branch: after hc_us_since(), so hc_read/hc_write,
# hc_say and the time base are all in scope, and before the whitelist section.
FUNCS_OLD = (
    "\treturn ns / 1000;\n"
    "}\n"
    "\n"
    "/* ---- the whitelist: the one check every command passes before it goes into a slot ---- */\n"
)
COLDSTART_FUNCS = r'''/* ---- HAKIOS-LAFA-UFS-COLDSTART: power the controller, wake the UniPro link ---- */

/*
 * A phone that starts without a computer is handed over with UFS powered down: ABL leaves the
 * PHY's GDSC collapsed (PWR_ON bit31 = 0) and the controller disabled (HCE = 0), and the UniPro
 * link in HIBERN8.  These are the two steps Linux takes on the same SoC to bring it back --
 * gdsc_enable() + ufshcd_hba_enable(), then ufshcd_uic_hibern8_exit() -- and they run only when
 * the boot argument ufs_coldstart= asks for them; with it unset or 0 not one register is touched.
 */
static vm_offset_t hc_gcc;                      /* GCC's window, mapped the first time it is needed */

static uint32_t
hc_gcc_read(uint32_t reg)
{
	return *(volatile uint32_t *)(hc_gcc + reg);
}

static void
hc_gcc_write(uint32_t reg, uint32_t value)
{
	__asm__ volatile ("dsb sy" ::: "memory");
	*(volatile uint32_t *)(hc_gcc + reg) = value;
	__asm__ volatile ("dsb sy" ::: "memory");
}

/*
 * The controller's power: the UFS PHY GDSC out of its software collapse (SW_COLLAPSE 0,
 * RETAIN_FF_ENABLE 1), then the AXI and AHB clock branches (EN 1, clearing CLK_OFF bit31), then
 * PWR_ON (bit31) is waited for; then HCE (0x34 bit0), and the controller's own initialization
 * follows from it.  The QMP PHY is not calibrated: its registers survive the power collapse (the
 * reference on this SoC found hcs=0x100f after just this sequence).  Returns whether HCE came up.
 */
static bool
hc_ufs_poweron(void)
{
	uint32_t gdsc, axi, ahb, hce_before, hce;
	uint64_t started;

	if (hc_gcc == 0) {
		hc_gcc = ml_io_map((vm_offset_t)(GCC_PHYS + GCC_UFS_PHY_WINDOW), 0x1000);
	}
	if (hc_gcc == 0) {
		hc_say("ufs: coldstart: GCC does not map: the controller is not powered on\n");
		return false;
	}
	gdsc = hc_gcc_read(GCC_UFS_PHY_GDSCR - GCC_UFS_PHY_WINDOW);
	hc_say("ufs: coldstart: GDSCR %08x before (PWR_ON %u, POWER_UP_COMPLETE %u, RETAIN_FF_ENABLE %u, "
	    "SW_COLLAPSE %u)\n", gdsc, (gdsc >> 31) & 1u, (gdsc >> 16) & 1u, (gdsc >> 11) & 1u, gdsc & 1u);
	gdsc &= ~GDSCR_SW_COLLAPSE;
	gdsc |= GDSCR_RETAIN_FF_ENABLE;
	hc_gcc_write(GCC_UFS_PHY_GDSCR - GCC_UFS_PHY_WINDOW, gdsc);
	axi = hc_gcc_read(GCC_UFS_PHY_AXI_ENABLE - GCC_UFS_PHY_WINDOW);
	ahb = hc_gcc_read(GCC_UFS_PHY_AHB_ENABLE - GCC_UFS_PHY_WINDOW);
	hc_gcc_write(GCC_UFS_PHY_AXI_ENABLE - GCC_UFS_PHY_WINDOW, CLK_BRANCH_EN);
	hc_gcc_write(GCC_UFS_PHY_AHB_ENABLE - GCC_UFS_PHY_WINDOW, CLK_BRANCH_EN);
	hc_say("ufs: coldstart: GDSCR %08x written (SW_COLLAPSE 0, RETAIN_FF_ENABLE 1); AXI %08x -> %08x, "
	    "AHB %08x -> %08x\n", gdsc, axi, hc_gcc_read(GCC_UFS_PHY_AXI_ENABLE - GCC_UFS_PHY_WINDOW), ahb,
	    hc_gcc_read(GCC_UFS_PHY_AHB_ENABLE - GCC_UFS_PHY_WINDOW));
	started = mach_absolute_time();
	do {
		gdsc = hc_gcc_read(GCC_UFS_PHY_GDSCR - GCC_UFS_PHY_WINDOW);
		__builtin_arm_yield();
	} while ((gdsc & GDSCR_PWR_ON) == 0 && hc_us_since(started) < 100000ULL);
	hc_say("ufs: coldstart: GDSCR %08x after %llu us (PWR_ON %u)\n", gdsc, hc_us_since(started),
	    (gdsc >> 31) & 1u);
	if ((gdsc & GDSCR_PWR_ON) == 0) {
		return false;
	}
	hce_before = hc_read(UFSHC_HCE);
	hc_write(UFSHC_HCE, 1);
	started = mach_absolute_time();
	do {
		hce = hc_read(UFSHC_HCE);
		__builtin_arm_yield();
	} while ((hce & 1) == 0 && hc_us_since(started) < 100000ULL);
	hc_say("ufs: coldstart: HCE %08x -> %08x after %llu us\n", hce_before, hce, hc_us_since(started));
	return (hce & 1) != 0;
}

/*
 * The UniPro link: one UIC DME_HIBERNATE_EXIT (UFSHCI UICCMD 0x90, DME opcode 0x18), wait for
 * IS.UCCS, check the result code in UICCMDARG2[7:0], wait for IS.UHXS, and require HCS.UPMCRS
 * (bits 10:8) == 1 (PWR_LOCAL).  HCS.UCRDY (bit 3) must be up before the command is written.
 * Link layer only: no UFS command leaves the host and no data moves.
 */
static bool
hc_ufs_hibern8_exit(void)
{
	uint32_t hcs, is, rc, upmcrs;
	uint64_t started;

	if (hc == 0) {
		return false;
	}
	hcs = hc_read(UFSHC_HCS);
	started = mach_absolute_time();
	while ((hcs & HCS_UCRDY) == 0 && hc_us_since(started) < 100000ULL) {
		hcs = hc_read(UFSHC_HCS);
		__builtin_arm_yield();
	}
	if ((hcs & HCS_UCRDY) == 0) {
		hc_say("ufs: coldstart: HCS %08x: UCRDY still 0 after %llu us, no hibern8 exit\n", hcs,
		    hc_us_since(started));
		return false;
	}
	is = hc_read(UFSHC_IS);
	hc_say("ufs: coldstart: DME_HIBERNATE_EXIT: HCS %08x, IS %08x before\n", hcs, is);
	/* the two status bits the command raises are write-one-to-clear: clear them first */
	hc_write(UFSHC_IS, IS_UCCS | IS_UHXS);
	hc_write(UFSHC_UICCMDARG1, 0);
	hc_write(UFSHC_UICCMDARG2, 0);
	hc_write(UFSHC_UICCMDARG3, 0);
	hc_write(UFSHC_UICCMD, UIC_DME_HIBERNATE_EXIT);
	started = mach_absolute_time();
	do {
		is = hc_read(UFSHC_IS);
		__builtin_arm_yield();
	} while ((is & IS_UCCS) == 0 && hc_us_since(started) < 100000ULL);
	if ((is & IS_UCCS) == 0) {
		hc_say("ufs: coldstart: DME_HIBERNATE_EXIT: no IS.UCCS in %llu us (IS %08x, HCS %08x)\n",
		    hc_us_since(started), is, hc_read(UFSHC_HCS));
		return false;
	}
	rc = hc_read(UFSHC_UICCMDARG2) & 0xff;
	hc_write(UFSHC_IS, IS_UCCS);
	if (rc != 0) {
		hc_say("ufs: coldstart: DME_HIBERNATE_EXIT answered result %u in UICCMDARG2 (HCS %08x)\n", rc,
		    hc_read(UFSHC_HCS));
		return false;
	}
	started = mach_absolute_time();
	do {
		is = hc_read(UFSHC_IS);
		__builtin_arm_yield();
	} while ((is & IS_UHXS) == 0 && hc_us_since(started) < 500000ULL);
	hcs = hc_read(UFSHC_HCS);
	upmcrs = (hcs & HCS_UPMCRS_MASK) >> 8;
	hc_write(UFSHC_IS, IS_UHXS);
	hc_say("ufs: coldstart: DME_HIBERNATE_EXIT done in %llu us: IS %08x, HCS %08x (UPMCRS %u = %s)\n",
	    hc_us_since(started), is, hcs, upmcrs, upmcrs == UPMCRS_PWR_LOCAL ? "PWR_LOCAL" : "not PWR_LOCAL");
	return (is & IS_UHXS) != 0 && upmcrs == UPMCRS_PWR_LOCAL;
}

/*
 * The boot argument's values (the top of this file has them): unset or 0 -- nothing at all;
 * 1 -- power the controller, then wake the link; 2 -- only wake the link.  Called from
 * ufshc_probe() before its first register read, with wake_only = false.  A later caller that only
 * wants the link woken passes true -- the boot argument must still ask for a cold start, so a
 * default boot never reaches one of these registers.
 */
static bool
hc_ufs_coldstart(bool wake_only)
{
	uint32_t mode = 0;

	if (!PE_parse_boot_argn("ufs_coldstart", &mode, sizeof(mode)) || mode == 0) {
		return false;                   /* off: not one register is touched */
	}
	if (mode == 2) {
		wake_only = true;
	}
	if (hc == 0) {
		hc = ml_io_map(UFSHC_PHYS, UFSHC_SIZE);
	}
	if (hc == 0) {
		hc_say("ufs: coldstart: the controller's registers do not map\n");
		return false;
	}
	hc_say("ufs: coldstart: ufs_coldstart=%u: %s\n", mode, wake_only ? "only the link is woken" :
	    "the controller is powered on, then the link is woken");
	if (!wake_only && !hc_ufs_poweron()) {
		hc_say("ufs: coldstart: the controller did not power on; the probe goes on with what it has\n");
		return false;
	}
	if (!hc_ufs_hibern8_exit()) {
		hc_say("ufs: coldstart: the controller is up but the UniPro link was NOT woken\n");
		return false;
	}
	hc_say("ufs: coldstart: the controller is up and the UniPro link is awake (UPMCRS 1); device "
	    "initialization is not part of this step\n");
	return true;
}

'''
FUNCS_NEW = (
    "\treturn ns / 1000;\n"
    "}\n"
    "\n"
    + COLDSTART_FUNCS
    + "/* ---- the whitelist: the one check every command passes before it goes into a slot ---- */\n"
)

# The call: at the top of ufshc_probe(), after the locals and before the whitelist self-test (which
# touches no register), so it runs before the probe's first HC read.
CALL_OLD = (
    "\tvm_offset_t area;\n"
    "\n"
    "\tif (!hc_whitelist_selftest()) {\n"
)
CALL_NEW = (
    "\tvm_offset_t area;\n"
    "\n"
    "\t/*\n"
    "\t * HAKIOS-LAFA-UFS-COLDSTART: ufs_coldstart=: a boot that did not go through UEFI's UFS\n"
    "\t * driver is handed a controller the firmware powered down and a UniPro link in HIBERN8 --\n"
    "\t * power the controller and wake the link before anything below reads a register.  With the\n"
    "\t * boot argument unset (or 0) hc_ufs_coldstart() returns without touching anything.\n"
    "\t */\n"
    "\t(void)hc_ufs_coldstart(false);\n"
    "\n"
    "\tif (!hc_whitelist_selftest()) {\n"
)

# The probe's own mapping, later in the same function: the cold start may have mapped the
# controller already; map it only when it did not.
MAP_OLD = (
    "\thc = ml_io_map(UFSHC_PHYS, UFSHC_SIZE);\n"
    "\tcap = hc_read(UFSHC_CAP);\n"
)
MAP_NEW = (
    "\tif (hc == 0) {\n"
    "\t\thc = ml_io_map(UFSHC_PHYS, UFSHC_SIZE);        /* (ufs_coldstart= may have mapped it) */\n"
    "\t}\n"
    "\tcap = hc_read(UFSHC_CAP);\n"
)

REPLACEMENTS = [
    ("the register defines", DEFINES_OLD, DEFINES_NEW),
    ("the file's opening comment", HEADER_OLD, HEADER_NEW),
    ("the end of hc_us_since()", FUNCS_OLD, FUNCS_NEW),
    ("the top of ufshc_probe()", CALL_OLD, CALL_NEW),
    ("the probe's ml_io_map()", MAP_OLD, MAP_NEW),
]


def find_driver(argument: str):
    """The driver the kernel is built from, found from the hakios checkout (or an xnu tree in it)."""
    root = pathlib.Path(argument)
    candidates = [
        # the argument is the cloned hakios repository, as this workflow passes it ("hakios")
        root / "drivers/storage/hakios.ufshc.c",
        # the argument is the kernel tree inside that repository (hakios/xnu-src/xnu-...)
        root.parent.parent / "drivers/storage/hakios.ufshc.c",
        root.parent.parent.parent / "drivers/storage/hakios.ufshc.c",
        root.parent / "drivers/storage/hakios.ufshc.c",
        # a kernel tree that already has the driver synced into it
        root / "bsd/dev/hakios.ufshc.c",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return next((p for p in root.rglob("hakios.ufshc.c")), None)


def patch_driver(path: pathlib.Path) -> int:
    text = path.read_text(encoding="utf-8", errors="surrogateescape")
    if MARK in text:
        print("patch-ufs-coldstart: %s already has %s" % (path, MARK))
        return 0
    for what, old, new in REPLACEMENTS:
        found = text.count(old)
        if found != 1:
            print("patch-ufs-coldstart: MISS %s in %s (%d match(es) of the text this patch knows)"
                  % (what, path, found))
            return 1
        text = text.replace(old, new, 1)
    if MARK not in text:
        print("patch-ufs-coldstart: MISS the patch did not write its mark into %s" % path)
        return 1
    path.write_text(text, encoding="utf-8", errors="surrogateescape")
    print("patch-ufs-coldstart: patched %s" % path)
    print("patch-ufs-coldstart: %s added: ufs_coldstart=1 powers the controller (GCC + HCE) and wakes "
          "the HIBERN8 link over UIC; 2 wakes the link only; unset/0: unchanged" % MARK)
    return 0


def main() -> int:
    root = sys.argv[1] if len(sys.argv) > 1 else "xnu"
    driver = find_driver(root)
    if driver is None:
        print("patch-ufs-coldstart: MISS hakios/drivers/storage/hakios.ufshc.c (searched from %s)" % root)
        return 1
    return patch_driver(driver)


if __name__ == "__main__":
    sys.exit(main())
