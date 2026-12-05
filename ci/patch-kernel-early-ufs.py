#!/usr/bin/env python3
"""patch-kernel-early-ufs.py -- bring the native UFS path up from bsd_init, write one boot marker.

On the no-computer chain the root is the ramdisk (md0); the storage is only reached later, and in
boot15 the ring-persist timer (hooked at the end of hakios_ufs_init()) never wrote anything -- the
flash kept the old loader's ring. So the storage has to be brought up from bsd_init itself, right
after vfsinit() and long before load_init_program(), and the proof of the write path has to be put
on the flash at that point, not later:

  * bsd/kern/bsd_init.c        one call, `hakios_ufs_early_boot()`, after `vfsinit();`
  * hakios/drivers/storage/hakios.ufs.c
      - `hakios_ufs_early_boot()`: only with ufs_native= set, and only once (the driver's own
        `ufs_ready`/`ufs_page` state decides). With the loader's page (ufs_shared_pa=) it runs the
        driver's normal init (hakios_ufs_init, now guarded against a second run); without it it
        brings the controller up directly with a list of this kernel's own (ufshc_probe_own()).
        Every failure prints and returns: the boot goes on, nothing panics or waits.
      - `ufs_persist_boot_mark()`: one 4 KB block ("HAKIOS-BOOT-MARK 2026-11-27 ringlog-probe" +
        boot time) through the native write window into hybridswap's ring start -- if the flash
        reads that back in Android, the landing channel is alive even if the timer never runs.
      - the ring timer is started from here as well; ufs_persist_start() is made a no-op after the
        first start, so the later call at the end of hakios_ufs_init cannot start it twice.

Marker/print lines (go to the kernel log and the loader ring):

    HAKIOS-BOOT-MARK: bringing up native UFS early (ring_persist=1)
    HAKIOS-BOOT-MARK: native UFS early bring-up returned ready=.. native=.. controller=..
    HAKIOS-BOOT-MARK: the native one-block write at LUN 0 block 385260: 0
    HAKIOS-BOOT-MARK: the ring persist timer is started

Idempotent (MARK in both files); every anchor must occur exactly once else MISS + exit 1.

    python3 ci/patch-kernel-early-ufs.py <xnu tree>
"""
import pathlib
import sys

MARK = "HAKIOS-EARLY-UFS"

# ------------------------------------------------------------------------------------------------
# hakios/drivers/storage/hakios.ufs.c

INIT_GUARD_OLD = """void
hakios_ufs_init(void)
{
	uint64_t pa = 0, buffer_pa;
"""
INIT_GUARD_NEW = """void
hakios_ufs_init(void)
{
	uint64_t pa = 0, buffer_pa;

	/* """ + MARK + """: bsd_init may have brought the driver up already; one bring-up only. */
	if (ufs_ready) {
		return;
	}
"""

START_GUARD_OLD = """static void
ufs_persist_start(void)
{
	uint64_t deadline;

"""
START_GUARD_NEW = """static void
ufs_persist_start(void)
{
	uint64_t deadline;

	/* """ + MARK + """: started once, from bsd_init; the end of hakios_ufs_init() may ask again. */
	if (ufs_persist_call != NULL) {
		return;
	}
"""

EARLY_ANCHOR = """/* ring_persist=1, read once: the log ring is kept on the storage from this boot on. */
static bool
ufs_ring_persist_requested(void)
{
	uint32_t on = 0;

	return PE_parse_boot_argn("ring_persist", &on, sizeof(on)) && on != 0;
}
"""

EARLY_CODE = EARLY_ANCHOR + r'''
/* ---- HAKIOS-EARLY-UFS (ci/patch-kernel-early-ufs.py): the UFS path up from bsd_init ---- */

static void ufs_persist_start(void);   /* the ring's timer, one start (defined below) */

/*
 * The boot marker goes into the ring window's first block through the native write window, so an
 * Android dd of hybridswap + 261632*4096 either shows it (the landing channel works) or the
 * kernel printed why not. One block, one command; nothing else on the flash is touched.
 */
int
ufs_persist_boot_mark(void)
{
	static char mark[4096];
	uint64_t now = mach_absolute_time();
	int error;

	memset(mark, 0, sizeof(mark));
	snprintf(mark, sizeof(mark), "HAKIOS-BOOT-MARK 2026-11-27 ringlog-probe boottime=%llu\n",
	    (unsigned long long)now);
	ufshc_write_window(UFS_PERSIST_NATIVE_LUN, UFS_PERSIST_NATIVE_BLOCK, 1);
	error = ufshc_write(UFS_PERSIST_NATIVE_LUN, UFS_PERSIST_NATIVE_BLOCK * 4096,
	    (const uint8_t *)mark, sizeof(mark));
	printf("HAKIOS-BOOT-MARK: the native one-block write at LUN %u block %llu: %d\n",
	    UFS_PERSIST_NATIVE_LUN, (unsigned long long)UFS_PERSIST_NATIVE_BLOCK, error);
	return error;
}

/*
 * Called from bsd_init, right after vfsinit(): every failure prints and returns, the boot goes on.
 */
void
hakios_ufs_early_boot(void)
{
	uint32_t on = 0, ring;
	uint64_t pa = 0;
	int error;

	if (!PE_parse_boot_argn("ufs_native", &on, sizeof(on)) || on == 0) {
		return;
	}
	ring = ufs_ring_persist_requested() ? 1 : 0;
	printf("HAKIOS-BOOT-MARK: bringing up native UFS early (ring_persist=%u)\n", ring);
	if (!ufs_ready && ufs_page == NULL) {
		if (PE_parse_boot_argn("ufs_shared_pa", &pa, sizeof(pa)) && pa != 0) {
			printf("HAKIOS-BOOT-MARK: the loader published a page (ufs_shared_pa=0x%llx): the "
			    "driver's own init\n", pa);
			hakios_ufs_init();
		} else {
			printf("HAKIOS-BOOT-MARK: no ufs_shared_pa: bringing the controller up directly\n");
			if (ufshc_available() || ufshc_probe_own()) {
				ufs_native_mapped = true;
				ufs_native_luns = 1;
				ufs_native_on = true;
			}
		}
	} else {
		printf("HAKIOS-BOOT-MARK: the UFS driver was already up\n");
	}
	printf("HAKIOS-BOOT-MARK: native UFS early bring-up returned ready=%d native=%d controller=%d\n",
	    (int)ufs_ready, (int)ufs_native_on, (int)ufshc_available());
	if (ring == 0) {
		return;
	}
	error = ufs_persist_boot_mark();
	printf("HAKIOS-BOOT-MARK: the boot marker write returned %d\n", error);
	ufs_persist_start();
	printf("HAKIOS-BOOT-MARK: the ring persist timer is started\n");
}

'''

# ------------------------------------------------------------------------------------------------
# bsd/kern/bsd_init.c

BSD_ANCHOR = """	/* Initialize the file systems. */
	bsd_init_kprintf("calling vfsinit\\n");
	vfsinit();
"""

BSD_CODE = BSD_ANCHOR + r'''
	/*
	 * HAKIOS-EARLY-UFS (ci/patch-kernel-early-ufs.py): the no-computer chain boots from the
	 * ramdisk and needs the storage only later, but the kernel log has to reach the flash as
	 * early as possible: bring the native UFS path up now, write one boot marker block into
	 * hybridswap's ring window and start the ring timer.  Every failure only prints.
	 */
	{
		extern void hakios_ufs_early_boot(void);

		hakios_ufs_early_boot();
	}
'''


def find_source(root: pathlib.Path, name: str):
    for candidate in (
        root.parent.parent.parent / "drivers/storage" / name,
        root.parent.parent / "drivers/storage" / name,
        root / "drivers/storage" / name,
        root / "bsd/dev" / name,
    ):
        if candidate.is_file():
            return candidate
    return None


def find_tree_file(root: pathlib.Path, rel: str):
    f = root / rel
    return f if f.is_file() else None


def main(root_arg):
    root = pathlib.Path(root_arg)
    ufs = find_source(root, "hakios.ufs.c")
    bsd = find_tree_file(root, "bsd/kern/bsd_init.c")
    if ufs is None:
        print("patch-early-ufs: MISS hakios.ufs.c (searched from %s)" % root)
        return 1
    if bsd is None:
        print("patch-early-ufs: MISS bsd/kern/bsd_init.c under %s" % root)
        return 1

    utext = ufs.read_text(encoding="utf-8", errors="surrogateescape")
    btext = bsd.read_text(encoding="utf-8", errors="surrogateescape")
    if MARK in utext and MARK in btext:
        print("patch-early-ufs: already applied (%s, %s)" % (ufs, bsd))
        return 0
    if "HAKIOS-RING-PERSIST-NATIVE" not in utext:
        print("patch-early-ufs: MISS: %s has no ring-persist native write (run the ringpersist step "
              "first)" % ufs)
        return 1

    problems = []
    for label, old, new in (
            ("hakios_ufs_init()'s opening", INIT_GUARD_OLD, INIT_GUARD_NEW),
            ("ufs_persist_start()'s opening", START_GUARD_OLD, START_GUARD_NEW),
            ("ufs_ring_persist_requested()", EARLY_ANCHOR, EARLY_CODE)):
        found = utext.count(old)
        if found != 1:
            problems.append("%s: %s appears %d times" % (ufs.name, label, found))
            continue
        utext = utext.replace(old, new, 1)
    found = btext.count(BSD_ANCHOR)
    if found != 1:
        problems.append("%s: the vfsinit() anchor appears %d times" % (bsd.name, found))
    else:
        btext = btext.replace(BSD_ANCHOR, BSD_CODE, 1)
    if problems:
        print("patch-early-ufs: MISS: " + "; ".join(problems))
        return 1
    if MARK not in utext or MARK not in btext:
        print("patch-early-ufs: MISS: the mark is not in both files")
        return 1
    for what, needle in (
            ("hakios_ufs_early_boot()", "hakios_ufs_early_boot(void)"),
            ("ufs_persist_boot_mark()", "ufs_persist_boot_mark(void)"),
            ("the marker text", "HAKIOS-BOOT-MARK 2026-11-27 ringlog-probe"),
            ("the init guard", "if (ufs_ready) {")):
        if needle not in utext:
            print("patch-early-ufs: MISS: %s was not inserted" % what)
            return 1
    if "hakios_ufs_early_boot();" not in btext:
        print("patch-early-ufs: MISS: bsd_init.c has no call")
        return 1

    ufs.write_text(utext, encoding="utf-8", errors="surrogateescape")
    bsd.write_text(btext, encoding="utf-8", errors="surrogateescape")
    print("patch-early-ufs: %s: hakios_ufs_early_boot()/ufs_persist_boot_mark(), timer start once" % ufs)
    print("patch-early-ufs: %s: the call goes in after vfsinit()" % bsd)
    print("patch-early-ufs: the UFS path comes up from bsd_init, one HAKIOS-BOOT-MARK block is written")
    return 0


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        raise SystemExit(2)
    raise SystemExit(main(sys.argv[1]))
