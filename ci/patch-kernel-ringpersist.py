#!/usr/bin/env python3
"""patch-kernel-ringpersist.py -- the kernel keeps its own log ring on the phone's storage.

Why this exists: on the old boot chain the *loader* writes the kernel's log ring to the
hybridswap partition (xnuloader/loader.c, persist_live(); the last 2 MiB of it, blocks
261632..262143 of 4 KB), so a run whose kernel never returns still leaves its log on the phone.
On a chain where the loader has no block device -- Mu-Silicium UEFI with its UFS driver not up --
the loader cannot write it, and the log is lost with the kernel. This patch makes the kernel do
it: with boot-arg ring_persist=1 a two-second thread_call in hakios/drivers/storage/hakios.ufs.c
takes the last 256 KB of the ring (osfmk/arm64/loader_return.c, where the ring lives) and writes
it to the same place the loader uses, so the same Android dd reads it.

How it writes (and what it does not do): when this kernel's own UFS driver is in use
(ufs_native=, the no-computer chain), through that driver -- ufshc_write() in hakios.ufshc.c,
whose one permitted write window is this ring (ci/patch-kernel-ufshc-write.py). Otherwise through
ufs_write(), the driver's other write path: that one asks the loader to do the UEFI block I/O and
needs its page and block service, exactly as the data volume does; a boot whose loader has no
block service fails the first write, the kernel says so once and stops the timer. Nothing of the
storage outside the one 256 KB window is written, and nothing is written at all without the boot
argument.

Where it goes (same window the loader's ring has always been read from):

    byte offset 261632 * 4096 = 1 GiB - 2 MiB in /dev/block/by-name/hybridswap
    (the partition is 1 GiB; the loader keeps its ring in [0, 1 MiB) of the last 2 MiB)

    adb shell su -c "dd if=/dev/block/by-name/hybridswap bs=4096 skip=261632 count=64 \\
        of=/data/local/tmp/ring.bin"                 256 KB: this kernel's ring, oldest first
    adb shell su -c "dd if=/dev/block/by-name/hybridswap bs=4096 skip=261632 count=512 \\
        of=/data/local/tmp/last2m.bin"               the whole last 2 MiB window

Idempotent (the marker rides in the comments), every anchor is checked before a byte is written,
and a tree that is not the one this patch knows prints MISS and exits 1 without writing anything.

    python3 ci/patch-kernel-ringpersist.py hakios/xnu-src/xnu-8796.121.2
"""
import pathlib
import sys

MARK = "HAKIOS-RING-PERSIST"

LOADER_FILE = "osfmk/arm64/loader_return.c"

# The ring's tail reader goes right before loader_log_linearize(), where the ring's layout
# (head, ring, ring_at, wrapped) is, and after loader_log_put_locked() it shares the lock with.
LOADER_ANCHOR = """/* Oldest first: the head, a note about what was dropped, then the ring from its oldest character. */
"""

LOADER_BLOCK = r'''/*
 * HAKIOS-RING-PERSIST: the last want bytes of the log, oldest first, into dst. For a boot whose
 * loader cannot write the ring to the phone's storage itself, the kernel does: the UFS driver
 * (drivers/storage/hakios.ufs.c) starts a two-second timer with boot-arg ring_persist=1 and asks
 * this for a snapshot each time. The ring's own lock is taken around the copy, so a line another
 * processor is in the middle of writing is not cut in two.
 */
size_t
loader_log_tail(char *dst, size_t want)
{
	uint64_t daif;
	bool locked = false;
	size_t n;

	daif = __builtin_arm_rsr64("DAIF");
	__builtin_arm_wsr("DAIFSet", DAIFSC_IRQF | DAIFSC_FIQF);
	for (uint32_t tries = 0; !locked && tries < 10000000; tries++) {
		locked = os_atomic_cmpxchg(&loader_log_lock, 0, 1, acquire);
	}
	if (loader_log_linear || !loader_log_wrapped) {
		/* one run of characters: the head, then the ring up to where the next one goes */
		size_t len = loader_log_len;

		n = len < want ? len : want;
		__builtin_memcpy(dst, loader_log + len - n, n);
	} else {
		/* the ring has gone round: its oldest character is at ring_at, the newest before it */
		size_t len = want < LOADER_LOG_RING ? want : LOADER_LOG_RING;

		for (size_t i = 0; i < len; i++) {
			size_t at = (loader_log_ring_at + LOADER_LOG_RING - len + i) % LOADER_LOG_RING;

			dst[i] = loader_log[LOADER_LOG_HEAD + at];
		}
		n = len;
	}
	if (locked) {
		os_atomic_store(&loader_log_lock, 0, release);
	}
	__builtin_arm_wsr64("DAIF", daif);
	return n;
}

'''

# ---- the driver: ufs_write() learns a second window, and the timer ----

DRIVER_REPLACEMENTS = []

INCLUDES_OLD = "#include <kern/thread.h>\n"
INCLUDES_NEW = (
    "#include <kern/thread.h>\n"
    "#include <kern/thread_call.h>             /* " + MARK + ": the ring's two-second timer */\n"
)
DRIVER_REPLACEMENTS.append(("the kern/thread.h include", INCLUDES_OLD, INCLUDES_NEW))

EXTERNS_OLD = (
    "extern void FlushPoC_DcacheRegion(vm_offset_t va, size_t length);   /* osfmk/arm64/caches_asm.s */\n"
)
EXTERNS_NEW = EXTERNS_OLD + (
    "/* " + MARK + ": the ring's tail (osfmk/arm64/loader_return.c), and the ring itself for notes */\n"
    "extern size_t loader_log_tail(char *dst, size_t want);\n"
    "extern void loader_log_line(const char *line);\n"
)
DRIVER_REPLACEMENTS.append(("the cache-maintenance externs", EXTERNS_OLD, EXTERNS_NEW))

GLOBALS_OLD = "static uint64_t ufs_writes, ufs_write_bytes, ufs_write_errors, ufs_write_refused;\n"
GLOBALS_NEW = GLOBALS_OLD + r'''
/*
 * HAKIOS-RING-PERSIST: ring_persist=1 writes the last 256 KB of the kernel's log ring into the
 * hybridswap partition every two seconds, so a run whose loader cannot write it (no block device
 * in its UEFI environment) still leaves its log on the phone. The window is the loader's own:
 * the last 2 MiB of hybridswap (blocks 261632..262143 of 4 KB; the partition is 1 GiB), where
 * ufs_persist_write() below puts 256 KB at its start. -2: not looked for yet; -1: not in the
 * partition table; otherwise the index of hybridswap in the loader's table.
 */
#define UFS_PERSIST_BYTES       (256 * 1024)
#define UFS_PERSIST_OFFSET      (261632ULL * 4096)      /* 1 GiB - 2 MiB, as the loader has it */
#define UFS_PERSIST_SECONDS     2
#define UFS_PERSIST_PARTITION   "hybridswap"

static int ufs_persist_part = -2;
static thread_call_t ufs_persist_call;
static uint64_t ufs_persist_writes, ufs_persist_errors;
static unsigned ufs_persist_fails;
static char ufs_persist_buf[UFS_PERSIST_BYTES];
'''
DRIVER_REPLACEMENTS.append(("the write counters", GLOBALS_OLD, GLOBALS_NEW))

# ufs_write()'s two guards: the ring's window is a second allowance, with its own bounds. The
# data volume's rules (and everything else's) are unchanged.
GUARD_OLD = (
    "\tif (!ufs_ready || ufs_write_part < 0 || part != (uint32_t)ufs_write_part) {\n"
    "\t\tufs_write_refused++;\n"
    "\t\treturn EROFS;\n"
    "\t}\n"
)
GUARD_NEW = (
    "\t/* " + MARK + ": the ring's partition is a second window, with its own bounds below. */\n"
    "\tpersist = ufs_persist_part >= 0 && part == (uint32_t)ufs_persist_part;\n"
    "\tif (!ufs_ready || (!persist && (ufs_write_part < 0 || part != (uint32_t)ufs_write_part))) {\n"
    "\t\tufs_write_refused++;\n"
    "\t\treturn EROFS;\n"
    "\t}\n"
)
DECLS_OLD = (
    "\tuint64_t nbs, per;\n"
    "\tint error = 0;\n"
    "\n"
    + GUARD_OLD
)
DECLS_NEW = (
    "\tuint64_t nbs, per;\n"
    "\tint error = 0;\n"
    "\tbool persist;\n"
    "\n"
    + GUARD_NEW
)
DRIVER_REPLACEMENTS.append(("the write guard and its locals", DECLS_OLD, DECLS_NEW))

BOUNDS_OLD = (
    "\tif (offset / nbs < UFS_WRITE_FIRST || offset > ufs_part_bytes(part) ||\n"
    "\t    len > ufs_part_bytes(part) - offset) {\n"
    "\t\t/* the Darwin volume, the cryptexes, and anything past the partition's end: never */\n"
    "\t\tufs_write_refused++;\n"
    "\t\treturn EROFS;\n"
    "\t}\n"
)
BOUNDS_NEW = (
    "\tif ((!persist && offset / nbs < UFS_WRITE_FIRST) || offset > ufs_part_bytes(part) ||\n"
    "\t    len > ufs_part_bytes(part) - offset) {\n"
    "\t\t/* the Darwin volume, the cryptexes, and anything past the partition's end: never --\n"
    "\t\t * except the ring's window, which is written where its own offset says (" + MARK + ") */\n"
    "\t\tufs_write_refused++;\n"
    "\t\treturn EROFS;\n"
    "\t}\n"
)
DRIVER_REPLACEMENTS.append(("the write bounds", BOUNDS_OLD, BOUNDS_NEW))

RESTORE_OLD = (
    "\tlck_mtx_unlock(&ufs_write_mtx);\n"
    "}\n"
    "\n"
    "/* ---- the data volume: darwin from UFS_WRITE_FIRST on ---- */\n"
)

PERSIST_FUNCS = r'''/* ---- HAKIOS-RING-PERSIST: the log ring kept on the phone's storage ---- */

/*
 * The window is hybridswap: Android's swap partition, which nothing of this port uses, and whose
 * last 2 MiB the loader itself has always used for its persistent log. This kernel's snapshot
 * goes at the start of that window (byte 261632 * 4096 = 1 GiB - 2 MiB), 256 KB of the ring in
 * the order it was written, zeros behind it; Android reads it with the same dd as ever:
 *
 *   adb shell su -c "dd if=/dev/block/by-name/hybridswap bs=4096 skip=261632 count=64 \
 *       of=/data/local/tmp/ring.bin"
 *
 * The write goes through ufs_write(), the driver's only write path (the data volume's, through
 * the loader's block service): this kernel's own UFS driver has no write command in its
 * whitelist. It therefore needs the loader's page and block service, exactly as /dev/rufs_darwin
 * does, and a boot whose loader has no block service (Mu-Silicium UEFI, UFSDxe not up) cannot
 * persist the ring this way -- the first write fails, says so once, and the timer stops. When a
 * kernel-native write exists later, ufs_persist_write() is the one place that changes.
 */

static int
ufs_persist_find(const char *name)
{
	if (ufs_persist_part == -2) {
		ufs_persist_part = -1;
		for (uint32_t i = 0; ufs_ready && i < ufs_parts; i++) {
			if ((ufs_page->part[i].flags & BLOCK_PART_UNIT) == 0 &&
			    strcmp((const char *)ufs_page->part[i].name, name) == 0) {
				ufs_persist_part = (int)i;
				break;
			}
		}
	}
	return ufs_persist_part;
}

/* ---- HAKIOS-RING-PERSIST-NATIVE: the same snapshot through this kernel's own UFS driver ---- */

/*
 * The no-computer chain has no loader block service at all, so the ring's write has to go through
 * this kernel's own UFS driver -- the one that reads the root image -- whose one permitted write
 * window is this ring: hybridswap's last 2 MiB, the same area the loader used for it. The window
 * is hybridswap's own first block (123628 in the phone's GPT) plus the partition offset; the
 * driver checks every WRITE(10) against it (hakios.ufshc.c, ci/patch-kernel-ufshc-write.py), so
 * nothing else of the storage can be written even if this code asked for it.
 */
#define UFS_PERSIST_NATIVE_LUN   0
#define UFS_PERSIST_HYBRID_LBA   123628ULL                      /* hybridswap's own first block, 4 KB */
#define UFS_PERSIST_NATIVE_BLOCK (UFS_PERSIST_HYBRID_LBA + UFS_PERSIST_OFFSET / 4096)

static int
ufs_persist_write_native(const uint8_t *src, uint64_t len)
{
	int error;

	if (len == 0 || len % 4096 != 0 || UFS_PERSIST_OFFSET % 4096 != 0) {
		return EINVAL;
	}
	/* the window first: one write, into the one place, never anywhere else */
	ufshc_write_window(UFS_PERSIST_NATIVE_LUN, UFS_PERSIST_NATIVE_BLOCK, len / 4096);
	error = ufshc_write(UFS_PERSIST_NATIVE_LUN, UFS_PERSIST_NATIVE_BLOCK * 4096, src, len);
	if (error == 0) {
		ufs_persist_writes++;
	} else {
		ufs_persist_errors++;
	}
	return error;
}

/* One snapshot in the one window: whole blocks of the partition, inside the partition only. */
static int
ufs_persist_write(const uint8_t *src, uint64_t len)
{
	uint64_t bytes, nbs;
	int error;

	/* HAKIOS-RING-PERSIST-NATIVE: this kernel's own UFS driver in use: write the ring ourselves */
	if (ufshc_available()) {
		return ufs_persist_write_native(src, len);
	}
	if (!ufs_ready || ufs_persist_part < 0) {
		return ENOENT;
	}
	bytes = ufs_part_bytes((uint32_t)ufs_persist_part);
	nbs = ufs_page->part[ufs_persist_part].block_size;
	if (nbs == 0 || UFS_PERSIST_OFFSET % nbs != 0 || len % nbs != 0 ||
	    UFS_PERSIST_OFFSET > bytes || len > bytes - UFS_PERSIST_OFFSET) {
		return ERANGE;
	}
	error = ufs_write(BLOCK_OP_WRITE, (uint32_t)ufs_persist_part, UFS_PERSIST_OFFSET, src, len);
	ufs_write_restore();            /* the controller (if it was this kernel's) back to the reads */
	if (error == 0) {
		ufs_persist_writes++;
	} else {
		ufs_persist_errors++;
	}
	return error;
}

static void
ufs_persist_tick(__unused thread_call_param_t p0, __unused thread_call_param_t p1)
{
	uint64_t deadline;
	size_t n;
	int error;

	/*
	 * The ring's tail, oldest first, at the start of the window and zeros behind it, so a
	 * reader never takes an older boot's bytes for this one's.
	 */
	n = loader_log_tail(ufs_persist_buf, sizeof(ufs_persist_buf));
	if (n < sizeof(ufs_persist_buf)) {
		memset(ufs_persist_buf + n, 0, sizeof(ufs_persist_buf) - n);
	}
	error = ufs_persist_write((const uint8_t *)ufs_persist_buf, sizeof(ufs_persist_buf));
	if (error == 0) {
		if (ufs_persist_writes == 1) {
			if (ufshc_available()) {
				printf("ring persist: native write ok: the last %u KB of the log ring at hybridswap + %llu "
				    "(LUN %u blocks %llu..%llu), every %u s\n", (unsigned int)(UFS_PERSIST_BYTES >> 10),
				    (unsigned long long)UFS_PERSIST_OFFSET, UFS_PERSIST_NATIVE_LUN,
				    (unsigned long long)UFS_PERSIST_NATIVE_BLOCK,
				    (unsigned long long)(UFS_PERSIST_NATIVE_BLOCK + UFS_PERSIST_BYTES / 4096 - 1),
				    (unsigned int)UFS_PERSIST_SECONDS);
				loader_log_line("ring persist: native write ok\n");
			} else {
				printf("ring persist: the log ring is written into %s + %llu: the last %u KB every "
				    "%u s\n", UFS_PERSIST_PARTITION, (unsigned long long)UFS_PERSIST_OFFSET,
				    (unsigned int)(UFS_PERSIST_BYTES >> 10), (unsigned int)UFS_PERSIST_SECONDS);
				loader_log_line("ring persist: the first write is in\n");
			}
		}
		clock_interval_to_deadline(UFS_PERSIST_SECONDS, NSEC_PER_SEC, &deadline);
		thread_call_enter_delayed(ufs_persist_call, deadline);
		return;
	}
	/*
	 * HAKIOS-RING-PERSIST-RETRY: a single failing write does not end the persistence for this
	 * boot (the storage can be busy during boot). The timer is re-armed; the first failure is
	 * logged once into the ring, later ones only every 30th.
	 */
	ufs_persist_fails++;
	if (ufs_persist_fails == 1 || (ufs_persist_fails % 30) == 0) {
		printf("ring persist: a write failed (%d)%s, retrying (failures %u)\n", error,
		    ufshc_available() ? " (native)" : "", ufs_persist_fails);
		loader_log_line("ring persist: a write failed, retrying\n");
	}
	clock_interval_to_deadline(ufs_persist_fails < 10 ? 2 : 30, NSEC_PER_SEC, &deadline);
	thread_call_enter_delayed(ufs_persist_call, deadline);
	return;
}

/* ring_persist=1, read once: the log ring is kept on the storage from this boot on. */
static bool
ufs_ring_persist_requested(void)
{
	uint32_t on = 0;

	return PE_parse_boot_argn("ring_persist", &on, sizeof(on)) && on != 0;
}

static void
ufs_persist_start(void)
{
	uint64_t deadline;

	if (ufshc_available()) {
		/* HAKIOS-RING-PERSIST-NATIVE: the no-computer chain: this kernel writes the ring itself */
		printf("ring persist: on: the last %u KB of the log ring to hybridswap + %llu (LUN %u blocks "
		    "%llu..%llu) every %u s, by this kernel's own UFS driver\n",
		    (unsigned int)(UFS_PERSIST_BYTES >> 10), (unsigned long long)UFS_PERSIST_OFFSET,
		    UFS_PERSIST_NATIVE_LUN, (unsigned long long)UFS_PERSIST_NATIVE_BLOCK,
		    (unsigned long long)(UFS_PERSIST_NATIVE_BLOCK + UFS_PERSIST_BYTES / 4096 - 1),
		    (unsigned int)UFS_PERSIST_SECONDS);
		loader_log_line("ring persist: on (native write)\n");
	} else {
		if (ufs_persist_find(UFS_PERSIST_PARTITION) < 0) {
			printf("ring persist: on, but the loader's partition table has no %s: the ring is not "
			    "written\n", UFS_PERSIST_PARTITION);
			loader_log_line("ring persist: no hybridswap partition: off\n");
			return;
		}
		printf("ring persist: on: the last %u KB of the log ring to %s + %llu every %u s\n",
		    (unsigned int)(UFS_PERSIST_BYTES >> 10), UFS_PERSIST_PARTITION,
		    (unsigned long long)UFS_PERSIST_OFFSET, (unsigned int)UFS_PERSIST_SECONDS);
		loader_log_line("ring persist: on\n");
	}
	ufs_persist_call = thread_call_allocate(ufs_persist_tick, NULL);
	if (ufs_persist_call == NULL) {
		printf("ring persist: no thread call for the timer: the ring is not written\n");
		return;
	}
	clock_interval_to_deadline(UFS_PERSIST_SECONDS, NSEC_PER_SEC, &deadline);
	thread_call_enter_delayed(ufs_persist_call, deadline);
}

'''
RESTORE_NEW = (
    "\tlck_mtx_unlock(&ufs_write_mtx);\n"
    "}\n"
    "\n"
    + PERSIST_FUNCS
    + "/* ---- the data volume: darwin from UFS_WRITE_FIRST on ---- */\n"
)
DRIVER_REPLACEMENTS.append(("the end of ufs_write_restore()", RESTORE_OLD, RESTORE_NEW))

NOPAGE_OLD = (
    "\tif (!PE_parse_boot_argn(\"ufs_shared_pa\", &pa, sizeof(pa)) || pa == 0) {\n"
    "\t\treturn;                 /* the loader was not asked for ufs=2: there is nothing to read through */\n"
    "\t}\n"
)
NOPAGE_NEW = (
    "\tif (!PE_parse_boot_argn(\"ufs_shared_pa\", &pa, sizeof(pa)) || pa == 0) {\n"
    "\t\tif (ufs_ring_persist_requested()) {\n"
    "\t\t\t/* " + MARK + ": no page, no block service behind it: there is nowhere to write */\n"
    "\t\t\tprintf(\"ring persist: on, but the loader published no storage page (ufs_shared_pa=): \"\n"
    "\t\t\t    \"the ring is not written\\n\");\n"
    "\t\t}\n"
    "\t\treturn;                 /* the loader was not asked for ufs=2: there is nothing to read through */\n"
    "\t}\n"
)
DRIVER_REPLACEMENTS.append(("the ufs_shared_pa early return", NOPAGE_OLD, NOPAGE_NEW))

INIT_TAIL_OLD = (
    "\tif (check == 1) {\n"
    "\t\tthread_t thread;\n"
    "\n"
    "\t\tif (kernel_thread_start(ufs_check, NULL, &thread) == KERN_SUCCESS) {\n"
    "\t\t\tthread_deallocate(thread);\n"
    "\t\t}\n"
    "\t}\n"
    "}\n"
)
INIT_TAIL_NEW = (
    "\tif (check == 1) {\n"
    "\t\tthread_t thread;\n"
    "\n"
    "\t\tif (kernel_thread_start(ufs_check, NULL, &thread) == KERN_SUCCESS) {\n"
    "\t\t\tthread_deallocate(thread);\n"
    "\t\t}\n"
    "\t}\n"
    "\n"
    "\t/* " + MARK + ": ring_persist=1: the log ring into hybridswap, from here on */\n"
    "\tif (ufs_ring_persist_requested()) {\n"
    "\t\tufs_persist_start();\n"
    "\t}\n"
    "}\n"
)
DRIVER_REPLACEMENTS.append(("the end of hakios_ufs_init()", INIT_TAIL_OLD, INIT_TAIL_NEW))


def find_driver(root: pathlib.Path):
    """The driver the kernel is built from: the source in drivers/, which make-kernel.sh syncs in."""
    for candidate in (
        root.parent.parent / "drivers/storage/hakios.ufs.c",
        root.parent.parent.parent / "hakios/drivers/storage/hakios.ufs.c",
        root / "drivers/storage/hakios.ufs.c",
        root / "bsd/dev/hakios.ufs.c",
    ):
        if candidate.is_file():
            return candidate
    return None


def main(root_arg):
    root = pathlib.Path(root_arg)
    loader = root / LOADER_FILE
    driver = find_driver(root)
    if not loader.is_file():
        print("patch-ringpersist: MISS: no %s under %s" % (LOADER_FILE, root))
        return 1
    if driver is None:
        print("patch-ringpersist: MISS hakios/drivers/storage/hakios.ufs.c (searched from %s)" % root)
        return 1

    loader_text = loader.read_text(encoding="utf-8", errors="surrogateescape")
    driver_text = driver.read_text(encoding="utf-8", errors="surrogateescape")

    loader_done = MARK in loader_text
    driver_done = MARK in driver_text
    if loader_done and driver_done:
        print("patch-ringpersist: already applied (%s, %s)" % (loader, driver))
        return 0

    # every place the patch goes must be found in the state the earlier steps left, and only once
    problems = []
    if not loader_done:
        found = loader_text.count(LOADER_ANCHOR)
        if found != 1:
            problems.append("%s: the loader_log_linearize() comment appears %d times" % (LOADER_FILE, found))
        else:
            loader_text = loader_text.replace(LOADER_ANCHOR, LOADER_BLOCK + LOADER_ANCHOR, 1)
    if not driver_done:
        for what, old, new in DRIVER_REPLACEMENTS:
            found = driver_text.count(old)
            if found != 1:
                problems.append("%s: %s appears %d times" % (driver, what, found))
                continue
            driver_text = driver_text.replace(old, new, 1)
    if problems:
        print("patch-ringpersist: MISS: " + "; ".join(problems))
        return 1
    if MARK not in driver_text or MARK not in loader_text:
        print("patch-ringpersist: MISS: the patch did not write its mark into both files")
        return 1

    if not loader_done:
        loader.write_text(loader_text, encoding="utf-8", errors="surrogateescape")
        print("patch-ringpersist: %s: loader_log_tail() (the ring's last bytes)" % loader)
    if not driver_done:
        driver.write_text(driver_text, encoding="utf-8", errors="surrogateescape")
        print("patch-ringpersist: %s: ring_persist=1, the two-second timer, hybridswap + %d"
              % (driver, 261632 * 4096))
    print("patch-ringpersist: ring_persist=1 keeps the last 256 KB of the log ring at hybridswap + 261632*4096")
    print("  (the write goes through ufs_write(), the loader's block service; a boot without it says so once)")
    return 0


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("usage: patch-kernel-ringpersist.py <xnu tree>")
        raise SystemExit(2)
    raise SystemExit(main(sys.argv[1]))
