#!/usr/bin/env python3
"""HAKIOS-NATIVE-DATAVOL: /dev/ufs_darwin_data from the kernel's own UFS driver.

The no-computer chain (Mu-Silicium UEFI, no host, the loader has no block device) cannot
present the Darwin data volume the way the host chain does.  There the loader publishes the
partition table in its page (block_shared.part[], loader.c "the data volume (a window into
userdata) then has no partition to be presented from" comment) and the kernel's driver makes
/dev/ufs_darwin_data out of the `darwin` entry, its writes going through the loader's block
service (ufs_write).  With no block device behind the loader:

  * the loader still publishes the table (the no-computer loader synthesizes it from the phone's
    GPT), so the `darwin` entry and its start_lba are there -- that is the userdata offset of
    the HFS+ data volume (userdata + 79500000 blocks, 4 GiB);
  * but there is no write_part_plus_one / block service, so hakios_ufs_init() never makes the
    device, /private/var falls back to a memory file system, and launchd's boot tasks fail;
  * and the firmware's UFS driver is not there either, so the kernel's native path cannot lean
    on the loader's reads (ufs_native_map() compares the loader's reads with this kernel's).

This patch, behind the boot argument datavol_native=1 (default off), makes the kernel provide
the device itself:

  * the native path is taken up without the loader's block service: the partition table's
    start_lba values are used as they are (the table is the loader's; a mapping that is wrong
    fails its first read), and the UFS controller is either taken over with the list area the
    loader offered, or -- when it offered none -- brought up with a transfer list of this
    kernel's own (ufshc_probe_own(), with the ufs_coldstart= power-up already in the tree);
  * /dev/ufs_darwin_data is created as the whole `darwin` window and read through
    hakios.ufshc.c (ufshc_read, LUN 0, start_lba * 4096 + offset);
  * writes are kept in memory (datavol_ram_mb=, default 256 MB): the device opens read-write,
    HFS+ mounts read-write and /private/var is writable, but nothing is written to the flash in
    this mode and what is written does not outlive the boot.  The flash's data volume is left
    exactly as the build wrote it.  That is the honest limit of this step: a persistent write
    needs a write command in the native driver, which does not exist yet (the driver's command
    whitelist has no write in it; see the ring-persist patch's note).

Anything unexpected prints one `ufs: native datavol:` line and leaves the old behaviour; the
host chain (a loader that offers writes) is not touched: the patch only runs when no write is
offered.  Idempotent; every anchor must occur exactly once, otherwise MISS and exit 1 with no
file written.

    python3 ci/patch-kernel-native-datavol.py <xnu tree or hakios checkout>

Expected kernel log lines (they reach the loader's live ring when ufs-diag is in the build):

    ufs: native datavol: the loader offered a list area at ...; this kernel's list goes in
    ufs: native own: usable: a list of 32 slots at ... of this kernel's, ...
    ufs: native datavol: /dev/ufs_darwin_data: 4096 MB of the darwin partition at block ..., ...
    ufs: native datavol: no darwin partition in the loader's page: /dev/ufs_darwin_data is not created
    ufs: native datavol: this kernel's own UFS driver is not usable this boot: /dev/ufs_darwin_data is not created
"""
import pathlib
import sys

MARK = "HAKIOS-NATIVE-DATAVOL"


def _c(text: str) -> str:
    """The C in this file is written with 4 spaces per level; the kernel's is tab-indented.

    A remainder of 1-3 spaces is kept: that is how the kernel writes a comment's "*" under the
    "/*" of the line above (one space after the tab).
    """
    out = []
    for line in text.split("\n"):
        n = len(line) - len(line.lstrip(" "))
        out.append("\t" * (n // 4) + " " * (n % 4) + line[n:])
    return "\n".join(out)


# ================================================================================================
# hakios.ufs.c: the driver that is actually built (xnu/sync-drivers.sh copies it into bsd/dev).

UFS_GLOBALS_OLD = "static LCK_MTX_DECLARE(ufs_data_mtx, &ufs_lck_grp);     /* one write of the data volume at a time */\n"
UFS_GLOBALS_NEW = UFS_GLOBALS_OLD + _c(r'''
/*
 * HAKIOS-NATIVE-DATAVOL (ci/patch-kernel-native-datavol.py): /dev/ufs_darwin_data from this
 * kernel's own UFS driver, for the boot whose loader has no block device to serve the data
 * volume through (the no-computer chain). The loader still publishes the partition table, so
 * the `darwin` window and its userdata offset are known; the reads go through hakios.ufshc.c
 * and the writes stay in memory. datavol_native=1 turns it on; when the loader offers writes
 * (the host chain) this is never used and the old path is exactly as it was.
 */
static bool ufs_datavol_done;                   /* datavol_native=: the classic native path is not taken */
static bool ufs_data_native;                    /* the device: native reads + a memory write overlay */
static bool ufs_data_ram_on;                    /* the overlay took its memory */
static uint32_t ufs_data_part = BLOCK_MAX_PARTS;/* the loader's darwin entry */
static uint64_t ufs_data_len;                   /* the device's bytes (the whole darwin window) */
static uint64_t ufs_data_ram_max;               /* how many dirty blocks the overlay takes */
static uint64_t ufs_data_ram_used;
static uint64_t *ufs_data_key;                  /* per used block: its number */
static uint8_t **ufs_data_ptr;                  /* per used block: its 4096 bytes */
static uint32_t *ufs_data_map;                  /* hash open addressing: index+1 into the two above, 0: free */
static uint32_t ufs_data_map_slots;
static uint32_t ufs_datavol_full;               /* the overlay is full: said once */
static int ufs_datavol_io(bool write, uint64_t offset, uint8_t *p, uint64_t len);
''')

UFS_DATA_BYTES_OLD = _c(r'''
static uint64_t
ufs_data_bytes(void)
{
    return ufs_part_bytes((uint32_t)ufs_write_part) - UFS_WRITE_FIRST * 4096;
}
''')
UFS_DATA_BYTES_NEW = _c(r'''
static uint64_t
ufs_data_bytes(void)
{
    /* HAKIOS-NATIVE-DATAVOL: the device is the whole darwin window, from its first block */
    if (ufs_data_native) {
        return ufs_data_len;
    }
    return ufs_part_bytes((uint32_t)ufs_write_part) - UFS_WRITE_FIRST * 4096;
}
''')

UFS_FLUSH_OLD = _c(r'''
    int error;

    if (ufs_data_op() != BLOCK_OP_WRITE_FAST) {
''')
UFS_FLUSH_NEW = _c(r'''
    int error;

    if (ufs_data_native) {
        return 0;               /* HAKIOS-NATIVE-DATAVOL: the writes are in memory: nothing to flush */
    }
    if (ufs_data_op() != BLOCK_OP_WRITE_FAST) {
''')

UFS_DATA_IO_OLD = _c(r'''
    if (offset > size || len > size - offset) {
        return EINVAL;
    }
    if (!write) {
''')
UFS_DATA_IO_NEW = _c(r'''
    if (offset > size || len > size - offset) {
        return EINVAL;
    }
    /* HAKIOS-NATIVE-DATAVOL: the native device's own read and overlay-write path */
    if (ufs_data_native) {
        return ufs_datavol_io(write, offset, p, len);
    }
    if (!write) {
''')

UFS_FUNCS_OLD = _c(r'''
static void
ufs_data_strategy(buf_t bp)
''')
UFS_FUNCS_NEW = _c(r'''
/* ---- HAKIOS-NATIVE-DATAVOL: the data volume from this kernel's own UFS driver ---- */

/*
 * The dirty block `block` of the data volume, if it is in memory: 2 (and its 4096 bytes), 1
 * (and its 4096 bytes, just made: the caller reads the flash into it), 0 (not in memory), or a
 * negative errno. With create, a block that is not in memory takes one of the overlay's slots;
 * the open-addressed hash always has an empty slot (its size is twice the number of blocks).
 */
static int
ufs_datavol_ram(uint64_t block, bool create, uint8_t **data)
{
    uint32_t mask = ufs_data_map_slots - 1;
    uint32_t at = (uint32_t)((block * 0x9e3779b97f4a7c15ULL) >> 40) & mask;

    for (;;) {
        uint32_t entry = ufs_data_map[at];

        if (entry == 0) {
            uint64_t slot;
            uint8_t *bytes;

            if (!create) {
                return 0;
            }
            if (ufs_data_ram_used >= ufs_data_ram_max) {
                if (ufs_datavol_full++ == 0) {
                    printf("ufs: native datavol: the %llu MB of memory for writes is full: writes are "
                        "refused from here on\n", ufs_data_ram_max * 4096 >> 20);
                }
                return ENOSPC;
            }
            slot = ufs_data_ram_used;
            bytes = kalloc_data(4096, Z_WAITOK);
            if (bytes == NULL) {
                return ENOMEM;
            }
            ufs_data_key[slot] = block;
            ufs_data_ptr[slot] = bytes;
            ufs_data_map[at] = (uint32_t)slot + 1;
            ufs_data_ram_used++;
            *data = bytes;
            return 1;
        }
        if (ufs_data_key[entry - 1] == block) {
            *data = ufs_data_ptr[entry - 1];
            return 2;
        }
        at = (at + 1) & mask;
    }
}

/*
 * Bytes [offset, offset + len) of the native data volume: a read copies the block out of the
 * overlay if it was written, else reads it from the flash through this kernel's own UFS driver;
 * a write reads the block from the flash first (so the rest of it is what the image has), then
 * patches the bytes in memory. Nothing is written to the flash.
 */
static int
ufs_datavol_io(bool write, uint64_t offset, uint8_t *p, uint64_t len)
{
    uint64_t size = ufs_data_len;
    int error = 0;

    if (offset > size || len > size - offset) {
        return EINVAL;
    }
    if (write && !ufs_data_ram_on) {
        return EROFS;           /* datavol_ram_mb=0: this boot can read the volume but not write it */
    }
    lck_mtx_lock(&ufs_data_mtx);
    while (len > 0 && error == 0) {
        uint64_t first = offset & ~4095ULL, skip = offset - first;
        uint64_t take = 4096 - skip;
        uint8_t *block = NULL;
        int have;

        if (take > len) {
            take = len;
        }
        if (!write) {
            have = ufs_datavol_ram(first / 4096, false, &block);
            if (have < 0) {
                error = have;
            } else if (have != 0) {
                memcpy(p, block + skip, (size_t)take);
            } else {
                error = ufs_read_native(ufs_data_part, offset, p, take);
            }
        } else {
            have = ufs_datavol_ram(first / 4096, true, &block);
            if (have < 0) {
                error = have;
            } else if (have == 1) {
                error = ufs_read_native(ufs_data_part, first, block, 4096);
            }
            if (error == 0) {
                memcpy(block + skip, p, (size_t)take);
            }
        }
        offset += take;
        p += take;
        len -= take;
    }
    lck_mtx_unlock(&ufs_data_mtx);
    return error;
}

/*
 * HAKIOS-NATIVE-DATAVOL: the native path without the loader's block service. ufs_native_map()
 * compares the loader's reads with this kernel's before it trusts a mapping, and this boot's
 * loader cannot read at all -- so the partition table's start_lba numbers are used as they are
 * (a wrong one fails its first read, nothing is written from them), and the UFS controller is
 * handed this kernel's list: through the area the loader offered, or -- when it offered none --
 * by ufshc_probe_own(), which brings the controller up itself (ufs_coldstart= powers it).
 */
static bool
ufs_native_trust(void)
{
    uint32_t i;

    if (ufs_native_mapped && ufshc_available()) {
        return true;
    }
    if (ufs_page->native.area_pa != 0) {
        struct ufshc_loader offer = {
            .hc_pa = ufs_page->native.hc_pa, .area_pa = ufs_page->native.area_pa,
            .area_size = ufs_page->native.area_size, .ucd_offset = ufs_page->native.ucd_offset,
            .ucd_size = ufs_page->native.ucd_size, .slots = ufs_page->native.slots,
            .uefi_lo = ufs_page->native.uefi_utrlba, .uefi_hi = ufs_page->native.uefi_utrlbau,
            .take_back = &ufs_page->loader_native.take_back, .list_in = &ufs_page->kernel_native.list_in,
            .switched_in = (uint32_t *)&ufs_page->kernel_native.switched_in,
            .switched_out = (uint32_t *)&ufs_page->kernel_native.switched_out,
            .cnr_at_switch = &ufs_page->kernel_native.cnr_at_switch,
        };
        bool in = false;

        printf("ufs: native datavol: the loader offered a list area at %llx; this kernel's list goes in\n",
            ufs_page->native.area_pa);
        if (ufshc_probe(&offer, false)) {
            in = ufs_native_in(true) == 0;
            if (!in) {
                printf("ufs: native datavol: this kernel's list did not go into the controller; trying "
                    "a list of this kernel's own\n");
            }
        } else {
            printf("ufs: native datavol: the loader's list area is not one this kernel can use; trying "
                "a list of this kernel's own\n");
        }
        if (!in) {
            if (!ufshc_probe_own()) {
                return false;
            }
        }
    } else {
        printf("ufs: native datavol: the loader offered no list area; this kernel brings the "
            "controller up itself\n");
        if (!ufshc_probe_own()) {
            return false;
        }
    }
    memset(ufs_lun, 0xff, sizeof(ufs_lun));
    for (i = 0; i < ufs_parts; i++) {
        volatile struct loader_block_part *e = &ufs_page->part[i];

        if ((e->flags & BLOCK_PART_UNIT) || e->block_size != 4096 || e->unit >= 8) {
            continue;
        }
        ufs_lun[i] = (uint8_t)e->unit;
        ufs_lun_offset[i] = e->start_lba * 4096;
    }
    ufs_native_luns = 1;
    ufs_native_mapped = true;
    ufs_native_on = true;
    printf("ufs: native datavol: the loader's partitions are read by this kernel's own UFS driver\n");
    return true;
}

/*
 * HAKIOS-NATIVE-DATAVOL: the device itself. datavol_native=1, no write offered by the loader:
 * find the darwin partition in the loader's table, take the native path (ufs_native_trust), make
 * the device, and give the overlay its memory (datavol_ram_mb=, default 256 MB; 0: read only).
 * Every failure prints one line and leaves the driver as it was.
 */
static void
ufs_datavol_native_start(void)
{
    uint32_t i, mb = 256, slots = 0;
    uint64_t blocks;

    ufs_datavol_done = true;            /* (the classic ufs_native= path is not taken after this) */
    for (i = 0; i < ufs_parts; i++) {
        volatile struct loader_block_part *e = &ufs_page->part[i];

        if ((e->flags & BLOCK_PART_UNIT) == 0 && e->block_size == 4096 &&
            strcmp((const char *)e->name, "darwin") == 0) {
            ufs_data_part = i;
            break;
        }
    }
    if (ufs_data_part >= BLOCK_MAX_PARTS) {
        printf("ufs: native datavol: no darwin partition in the loader's page: /dev/ufs_darwin_data "
            "is not created (the loader must publish the partition table)\n");
        return;
    }
    if (!ufs_native_trust()) {
        printf("ufs: native datavol: this kernel's own UFS driver is not usable this boot: "
            "/dev/ufs_darwin_data is not created\n");
        return;
    }
    ufs_write_part = (int)ufs_data_part;        /* the data path's partition: the device lengths etc. */
    ufs_data_len = ufs_part_bytes(ufs_data_part);
    PE_parse_boot_argn("datavol_ram_mb", &mb, sizeof(mb));
    if (mb > 1024) {
        mb = 1024;
    }
    if (mb >= 4) {
        blocks = (uint64_t)mb * 256;
        slots = 1024;
        while ((uint64_t)slots < blocks * 2 && slots < (1u << 20)) {
            slots <<= 1;
        }
        ufs_data_key = kalloc_data((vm_size_t)(blocks * sizeof(uint64_t)), Z_WAITOK);
        ufs_data_ptr = kalloc_data((vm_size_t)(blocks * sizeof(uint8_t *)), Z_WAITOK);
        ufs_data_map = kalloc_data((vm_size_t)slots * sizeof(uint32_t), Z_WAITOK);
        if (ufs_data_key != NULL && ufs_data_ptr != NULL && ufs_data_map != NULL) {
            memset(ufs_data_map, 0, (size_t)slots * sizeof(uint32_t));
            ufs_data_ram_max = blocks;
            ufs_data_map_slots = slots;
            ufs_data_ram_on = true;
        } else {
            printf("ufs: native datavol: no memory for the write overlay: the data volume is read only\n");
        }
    }
    ufs_data_native = true;
    if (devfs_make_node(makedev(ufs_bmajor, UFS_DATA_MINOR), DEVFS_BLOCK, UID_ROOT, GID_OPERATOR, 0640,
        "ufs_darwin_data") == NULL) {
        printf("ufs: native datavol: no node for ufs_darwin_data\n");
        return;
    }
    printf("ufs: native datavol: /dev/ufs_darwin_data: %llu MB of the darwin partition at block %llu, "
        "read by this kernel's own UFS driver; %s\n", ufs_data_len >> 20,
        ufs_page->part[ufs_data_part].start_lba,
        ufs_data_ram_on ? "writes go into memory and do not outlive this boot (datavol_ram_mb=)" :
        "read only (datavol_ram_mb=0)");
}

static void
ufs_data_strategy(buf_t bp)
''')

UFS_INIT_CALL_OLD = _c(r'''
    /*
     * ufs_native=1: through this kernel's own driver instead, its own transfer list in the
''')
UFS_INIT_CALL_NEW = _c(r'''
    /*
     * HAKIOS-NATIVE-DATAVOL: no write offered (the loader has no block device: the no-computer
     * chain) and datavol_native=1: this kernel's own driver provides the data volume.
     */
    check = 0;
    if (ufs_write_part < 0 && PE_parse_boot_argn("datavol_native", &check, sizeof(check)) && check != 0) {
        ufs_datavol_native_start();
    }

    /*
     * ufs_native=1: through this kernel's own driver instead, its own transfer list in the
''')

UFS_NATIVE_GUARD_OLD = _c(r'''
    check = 0;
    memset(ufs_lun, 0xff, sizeof(ufs_lun));
    if (PE_parse_boot_argn("ufs_native", &check, sizeof(check)) && check != 0) {
''')
UFS_NATIVE_GUARD_NEW = _c(r'''
    check = 0;
    if (!ufs_datavol_done) {
        memset(ufs_lun, 0xff, sizeof(ufs_lun));
    }
    if (!ufs_datavol_done && PE_parse_boot_argn("ufs_native", &check, sizeof(check)) && check != 0) {
''')

UFS_REPLACEMENTS = [
    ("the data volume's globals", UFS_GLOBALS_OLD, UFS_GLOBALS_NEW),
    ("ufs_data_bytes()", UFS_DATA_BYTES_OLD, UFS_DATA_BYTES_NEW),
    ("ufs_data_flush()'s first branch", UFS_FLUSH_OLD, UFS_FLUSH_NEW),
    ("ufs_data_io()'s bounds check", UFS_DATA_IO_OLD, UFS_DATA_IO_NEW),
    ("the start of ufs_data_strategy()", UFS_FUNCS_OLD, UFS_FUNCS_NEW),
    ("hakios_ufs_init()'s native block", UFS_INIT_CALL_OLD, UFS_INIT_CALL_NEW),
    ("hakios_ufs_init()'s ufs_native= guard", UFS_NATIVE_GUARD_OLD, UFS_NATIVE_GUARD_NEW),
]


# ================================================================================================
# hakios.ufshc.h: the new entry point.

HC_HEADER_OLD = "bool ufshc_available(void);\n"
HC_HEADER_NEW = (
    HC_HEADER_OLD
    + "/* " + MARK + ": the controller with a transfer list of this kernel's own (no loader area) */\n"
    + "bool ufshc_probe_own(void);\n"
)

# ================================================================================================
# hakios.ufshc.c: the list area this kernel owns, and the takeover.

HC_DEFINES_OLD = "#define TIMEOUT_MS          10000\n"
HC_DEFINES_NEW = HC_DEFINES_OLD + _c(r'''
/* HAKIOS-NATIVE-DATAVOL: this kernel's own transfer list area, for a boot whose loader offers none */
#define OWN_AREA_SIZE       0x11000u            /* the UTRLs, then one command descriptor each */
#define OWN_UCD_OFFSET      0x1000u
#define OWN_UCD_SIZE        0x800u
''')

HC_STATICS_OLD = "static uint32_t hc_in_flight;\n"
HC_STATICS_NEW = HC_STATICS_OLD + _c(r'''
/* HAKIOS-NATIVE-DATAVOL: the offer used when the loader publishes no list area (ufshc_probe_own) */
static uint32_t hc_dummy_take_back, hc_dummy_list_in, hc_dummy_switched_in, hc_dummy_switched_out;
static uint32_t hc_dummy_cnr_at_switch;
''')

HC_FUNCS_OLD = _c(r'''
/*
 * Before the kernel gives the phone back to the loader (loader_return, the other processors
 * already stopped): nothing more is sent, what is in flight is waited for, UEFI's list put back.
 * No locks (a stopped processor may hold one).
 */
void
hakios_ufs_quiesce(void)
''')
HC_FUNCS_NEW = _c(r'''
/* ---- HAKIOS-NATIVE-DATAVOL: the controller without a loader page ---- */

/*
 * This kernel's list into the controller when there is no list to go back to: wait for the
 * doorbell to be empty, stop the list, point it at this kernel's area, start it. There is no
 * UEFI list to restore in this chain (the loader never reads the flash after the handoff), so
 * the list is left in; hakios_ufs_quiesce()'s put-back writes this same address back.
 */
static int
hc_own_take(uint32_t lo, uint32_t hi)
{
    uint64_t started;
    uint32_t rsr;

    for (started = mach_absolute_time(); hc_read(UFSHC_UTRLDBR) != 0 && hc_us_since(started) < 1000000;) {
        __builtin_arm_yield();
    }
    if (hc_read(UFSHC_UTRLDBR) != 0) {
        return EBUSY;
    }
    hc_write(UFSHC_UTRLRSR, 0);
    for (started = mach_absolute_time(); (hc_read(UFSHC_UTRLRSR) & 1) && hc_us_since(started) < 5000;) {
        __builtin_arm_yield();
    }
    hc_write(UFSHC_UTRLBA, lo);
    hc_write(UFSHC_UTRLBAU, hi);
    hc_write(UFSHC_UTRLRSR, 1);
    rsr = hc_read(UFSHC_UTRLRSR);
    if (hc_read(UFSHC_UTRLBA) != lo || hc_read(UFSHC_UTRLBAU) != hi || (rsr & 1) == 0) {
        return EIO;
    }
    return 0;
}

/*
 * HAKIOS-NATIVE-DATAVOL (ci/patch-kernel-native-datavol.py): bring the UFS controller up with a
 * transfer list of this kernel's own, for a boot whose loader offers no list area. The
 * no-computer chain has no UEFI UFS driver, so the controller is first powered by ufs_coldstart=
 * (already in the kernel's arguments: gdsc + HCE + DME_HIBERNATE_EXIT), and what is left is the
 * host side of UTP: a physically contiguous area of this kernel's is the UTRL and its command
 * descriptors, the list is stopped, pointed at it, started, and slot 0's TEST UNIT READY must
 * come back -- the same proof the loader-offered path uses, and the one thing that says the
 * controller runs this list and not a stale one. False (with one hc_say line) means the storage
 * was not taken; the caller then leaves it alone. Called only with datavol_native=1.
 */
bool
ufshc_probe_own(void)
{
    uint32_t cap, ver, hcs, hce, is, slots = 31, i;
    uint64_t area_pa;
    vm_offset_t area, mem = 0;
    const char *no = NULL;

    if (hc_usable && hc_in) {
        return true;
    }
    if (!hc_whitelist_selftest()) {
        return false;
    }
    PE_parse_boot_argn("ufs_native_slots", &slots, sizeof(slots));
    if (slots < 1 || slots > SLOTS - 1) {
        slots = SLOTS - 1;
    }
    PE_parse_boot_argn("ufs_native_buffer", &hc_slot_buffer, sizeof(hc_slot_buffer));
    if (hc_slot_buffer < BLOCK || hc_slot_buffer > (4u << 20) || hc_slot_buffer % BLOCK) {
        hc_slot_buffer = SLOT_BUFFER_DEFAULT;
    }
    PE_parse_boot_argn("ufs_native_spin", &hc_spin_us, sizeof(hc_spin_us));
    if (hc_spin_us > 5000) {
        hc_spin_us = 5000;
    }
    if (kmem_alloc_contig(kernel_map, &mem, round_page(OWN_AREA_SIZE), PAGE_MASK, 0, 0,
        KMA_KOBJECT | KMA_ZERO | KMA_DATA, VM_KERN_MEMORY_IOKIT) != KERN_SUCCESS) {
        hc_say("ufs: native own: no memory for this kernel's transfer list: the storage is not taken\n");
        return false;
    }
    area_pa = kvtophys(mem);
    FlushPoC_DcacheRegion(mem, OWN_AREA_SIZE);
    area = ml_io_map_unmappable((vm_offset_t)area_pa, round_page(OWN_AREA_SIZE), VM_WIMG_WCOMB);
    if (area == 0) {
        hc_say("ufs: native own: this kernel's list area does not map\n");
        return false;
    }
    hc = ml_io_map(UFSHC_PHYS, UFSHC_SIZE);
    if (hc == 0) {
        hc_say("ufs: native own: the controller's registers do not map\n");
        return false;
    }
    (void)hc_ufs_coldstart(false);
    cap = hc_read(UFSHC_CAP);
    ver = hc_read(UFSHC_VER);
    hce = hc_read(UFSHC_HCE);
    hcs = hc_read(UFSHC_HCS);
    is = hc_read(UFSHC_IS);
    hc_say("ufs: native own: controller %llx: CAP %08x (%u slots, 64-bit %s), VER %08x, HCE %08x, "
        "HCS %08x, IS %08x\n", UFSHC_PHYS, cap, CAP_NUTRS(cap), (cap & CAP_64AS) ? "yes" : "no", ver, hce, hcs, is);
    if ((hce & 1) == 0) {
        no = "the controller is not enabled (ufs_coldstart=1 powers it)";
    } else if ((hcs & HCS_DP) == 0) {
        no = "no device present (the UniPro link is not up: ufs_coldstart=1 wakes it)";
    } else if (ver < 0x200 || ver >= 0x500) {
        no = "a controller version this driver does not know";
    } else if (CAP_NUTRS(cap) < SLOTS) {
        no = "fewer than 32 slots";
    } else if ((cap & CAP_64AS) == 0) {
        no = "no 64-bit addressing";
    } else if (is & IS_FATAL) {
        no = "an error status";
    }
    if (no != NULL) {
        hc_say("ufs: native own: not used: %s\n", no);
        return false;
    }

    /* this kernel's list and command descriptors; every slot TEST UNIT READY to begin with */
    hc_list_lo = (uint32_t)area_pa;
    hc_list_hi = (uint32_t)(area_pa >> 32);
    for (i = 0; i < SLOTS; i++) {
        struct hc_slot *s = &hc_slots[i];
        struct hc_cmd c;

        s->number = i;
        s->utrd = (volatile uint32_t *)(area + 32 * i);
        s->ucd = (volatile uint32_t *)(area + OWN_UCD_OFFSET + i * OWN_UCD_SIZE);
        s->ucd_pa = area_pa + OWN_UCD_OFFSET + i * OWN_UCD_SIZE;
        if (i >= 1 && i <= slots) {
            vm_offset_t data = 0;

            if (kmem_alloc_contig(kernel_map, &data, round_page(hc_slot_buffer), PAGE_MASK, 0, 0,
                KMA_KOBJECT | KMA_ZERO | KMA_DATA, VM_KERN_MEMORY_IOKIT) != KERN_SUCCESS) {
                hc_say("ufs: native own: no memory for the slots' buffers\n");
                return false;
            }
            s->data = (uint8_t *)data;
            s->data_pa = kvtophys(data);
            FlushPoC_DcacheRegion(data, hc_slot_buffer);
        }
        hc_make_tur(&c, 0, (uint8_t)i);
        if (hc_place(s, &c, 0) != 0) {
            hc_say("ufs: native own: slot %u would not take its TEST UNIT READY\n", i);
            return false;
        }
    }
    {
        thread_t thread;

        if (kernel_thread_start(hc_poller, NULL, &thread) != KERN_SUCCESS) {
            hc_say("ufs: native own: no poller thread\n");
            return false;
        }
        thread_deallocate(thread);
    }
    hc_nslots = slots;
    hc_free = (uint32_t)(((1ULL << (slots + 1)) - 1) & ~1ULL);
    memset(&hc_loader, 0, sizeof(hc_loader));
    hc_loader.hc_pa = UFSHC_PHYS;
    hc_loader.area_pa = area_pa;
    hc_loader.area_size = OWN_AREA_SIZE;
    hc_loader.ucd_offset = OWN_UCD_OFFSET;
    hc_loader.ucd_size = OWN_UCD_SIZE;
    hc_loader.slots = SLOTS;
    hc_loader.take_back = &hc_dummy_take_back;
    hc_loader.list_in = &hc_dummy_list_in;
    hc_loader.switched_in = &hc_dummy_switched_in;
    hc_loader.switched_out = &hc_dummy_switched_out;
    hc_loader.cnr_at_switch = &hc_dummy_cnr_at_switch;
    if (hc_own_take(hc_list_lo, hc_list_hi) != 0) {
        hc_say("ufs: native own: the controller did not take this kernel's list (doorbell %08x, run %08x)\n",
            hc_read(UFSHC_UTRLDBR), hc_read(UFSHC_UTRLRSR));
        return false;
    }
    hc_in = true;
    hc_loader.uefi_lo = hc_list_lo;             /* the put-back path writes this list back: still ours */
    hc_loader.uefi_hi = hc_list_hi;
    hc_usable = true;
    hc_say("ufs: native own: usable: a list of %u slots at %llx of this kernel's, reads in %u of them, "
        "%u KB each\n", SLOTS, area_pa, slots, hc_slot_buffer >> 10);
    if (hc_prove() != 0) {
        hc_say("ufs: native own: the controller did not run this kernel's slot 0: the storage is not taken\n");
        hc_usable = false;
        hc_in = false;
        return false;
    }
    return true;
}

/*
 * Before the kernel gives the phone back to the loader (loader_return, the other processors
 * already stopped): nothing more is sent, what is in flight is waited for, UEFI's list put back.
 * No locks (a stopped processor may hold one).
 */
void
hakios_ufs_quiesce(void)
''')

HC_REPLACEMENTS = [
    ("the TIMEOUT_MS define", HC_DEFINES_OLD, HC_DEFINES_NEW),
    ("the in-flight counter", HC_STATICS_OLD, HC_STATICS_NEW),
    ("the top of hakios_ufs_quiesce()", HC_FUNCS_OLD, HC_FUNCS_NEW),
]


# ================================================================================================

def find_driver(root: pathlib.Path, name: str):
    """The file the kernel is built from, from the xnu tree or the repository the CI cloned."""
    for candidate in (
        root.parent.parent / "drivers/storage" / name,
        root.parent.parent.parent / "drivers/storage" / name,
        root / "drivers/storage" / name,
        root / "bsd/dev" / name,
    ):
        if candidate.is_file():
            return candidate
    if root.is_dir():
        return next(root.rglob(name), None)
    return None


def plan_file(path: pathlib.Path, replacements, label: str, require=()):
    """Work out one file's new text, or say which place was not found. Never writes.

    `require`: marks an earlier CI step leaves in the file. The native data volume is written
    against the tree those steps produce (and ufshc_probe_own() calls the cold start they add),
    so a tree without them is not this patch's to change.
    """
    text = path.read_text(encoding="utf-8", errors="surrogateescape")
    if MARK in text:
        print("patch-native-datavol: %s already has %s" % (path, MARK))
        return None, []
    missing = [mark for mark in require if mark not in text]
    if missing:
        return None, ["%s: the tree has no %s (an earlier CI step did not apply)" % (path, ", ".join(missing))]
    problems = []
    for what, old, new in replacements:
        found = text.count(old)
        if found != 1:
            problems.append("%s: %s appears %d times (expected 1)" % (path, what, found))
            continue
        text = text.replace(old, new, 1)
    if problems:
        return None, problems
    if MARK not in text:
        return None, ["%s: the patch did not write its mark" % path]
    return (path, text, label), []


def main(start):
    start = pathlib.Path(start if start else "xnu")
    if start.name == "hakios.ufs.c":
        root = start
        look = start.parent.parent.parent
    else:
        root = start
        look = start
    ufs = find_driver(look, "hakios.ufs.c")
    ufshc = find_driver(look, "hakios.ufshc.c")
    header = find_driver(look, "hakios.ufshc.h")
    if ufs is None or ufshc is None or header is None:
        print("patch-native-datavol: MISS the UFS driver sources (hakios.ufs.c / hakios.ufshc.c / "
              "hakios.ufshc.h) under %s" % root)
        return 1
    # every place in every file first: nothing is written unless the whole patch fits
    plan, problems = [], []
    for args in (
        (ufs, UFS_REPLACEMENTS, "datavol_native=1: the data volume from this kernel's own UFS "
         "driver, its writes in memory", ("HAKIOS-UFS-EXTENT-ROOT",)),
        (header, [("the ufshc entry points", HC_HEADER_OLD, HC_HEADER_NEW)],
         "ufshc_probe_own() declared", ()),
        (ufshc, HC_REPLACEMENTS, "ufshc_probe_own(): the controller with a list of this kernel's own",
         ("HAKIOS-LAFA-UFS-COLDSTART",)),
    ):
        done, bad = plan_file(*args)
        if done is not None:
            plan.append(done)
        problems += bad
    if problems:
        print("patch-native-datavol: MISS: " + "; ".join(problems))
        return 1
    if not plan:
        print("patch-native-datavol: already applied")
        return 0
    for path, text, label in plan:
        path.write_text(text, encoding="utf-8", errors="surrogateescape")
        print("patch-native-datavol: %s: %s" % (path, label))
    print("patch-native-datavol: %s added: datavol_native=1 makes /dev/ufs_darwin_data out of the "
          "loader's darwin window, reads through this kernel's own UFS driver, writes into memory "
          "(volatile); the host chain is not touched" % MARK)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "xnu"))
