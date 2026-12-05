#!/usr/bin/env python3
"""patch-kernel-ufshc-write.py -- one restricted write window in this kernel's own UFS driver.

The driver (hakios/drivers/storage/hakios.ufshc.c, synced to bsd/dev/hakios.ufshc.c) could only
read: its whitelist refuses every command with data host-to-device. The ring-persist timer needs
one write -- the kernel's log ring, into the last 2 MiB of the hybridswap partition -- and there is
no loader block service on the no-computer boot chain to do it.

This adds, and nothing else:

  * a write window: `ufshc_write_window(lun, first_block, blocks)` registers the one absolute
    block range on the one logical unit that may be written (the ring-persist timer calls it with
    hybridswap's own LBA run: first block 123628 + 261632 = 385260, 64 blocks). Until it is
    registered, no write passes the whitelist at all;
  * `hc_write_allowed()`: the complete check of a WRITE(10) candidate -- UFS command type, data
    direction host-to-device, command UPIU, W flag set, SCSI command set, not a well-known LUN,
    the window's lun, LBA and length inside the registered block run, and the CDB's block count
    equal to the UPIU's expected length. It is the only way a write gets past `hc_refusal()`;
  * `hc_make_write()`: the WRITE(10) UPIU (cdb 0x2a, W flag 0x20, `dw0 = UTRD_CT_UFS | UTRD_DD_OUT`);
  * `ufshc_write()`: the twin of ufshc_read() -- whole blocks from this kernel's memory, a slot's
    buffer at a time (a 256 KB ring snapshot is one command), the buffer cleaned before the
    doorbell rings (so nothing of this kernel's cache can be written back over it) and cleaned
    and invalidated again after the completion.

Everything else stays read-only: the probe's whitelist selftest runs with no window registered and
still asserts that WRITE(10) is refused; a write with no window, another lun, another LBA run or a
misaligned length is refused before it can reach a slot.

Idempotent (MARK); every anchor is checked before a byte is written; MISS exits 1.

    python3 ci/patch-kernel-ufshc-write.py <xnu tree>
"""
import pathlib
import sys

MARK = "HAKIOS-UFSHC-WRITE"

# ------------------------------------------------------------------------------------------------
# hakios.ufshc.h: the two entry points.

HEADER_OLD = "void ufshc_set_luns(uint32_t mask);\n"
HEADER_NEW = HEADER_OLD + (
    "/* " + MARK + ": the one write window (the log ring's), and the write itself */\n"
    "void ufshc_write_window(uint8_t lun, uint64_t first_block, uint64_t blocks);\n"
    "int ufshc_write(uint8_t lun, uint64_t offset, const uint8_t *src, uint64_t len);\n"
)

# ------------------------------------------------------------------------------------------------
# hakios.ufshc.c: the window, the check, the command, the transfer.

DEFINES_OLD = "struct hc_cmd {\n"
DEFINES_NEW = (
    "/* " + MARK + ": the one write window -- hybridswap's last 2 MiB, set by the ring-persist\n"
    " * timer; 0 blocks: no write passes this driver at all */\n"
    "static bool hc_write_window_set;\n"
    "static uint8_t hc_write_window_lun;\n"
    "static uint64_t hc_write_window_first, hc_write_window_blocks;\n"
    "\n"
    "struct hc_cmd {\n"
)

REFUSAL_ANCHOR = (
    "static const char *\n"
    "hc_refusal(const uint8_t *upiu, uint32_t dw0, uint32_t lun_mask, bool any_command_type)\n"
    "{\n"
)

WRITE_CHECK = r'''/*
 * HAKIOS-UFSHC-WRITE: what a command may be if it is the one write this driver allows: a
 * WRITE(10) of whole blocks, on the window's logical unit, its LBA run inside the window's.
 * Everything the read-only whitelist checks still applies (UFS command type, SCSI command set,
 * not a well-known LUN); the direction and the W flag are required, not refused.
 */
static bool
hc_write_allowed(const uint8_t *upiu, uint32_t dw0)
{
	const uint8_t *cdb = upiu + 16;
	uint64_t lba, expected, blocks;

	if (!hc_write_window_set) {
		return false;
	}
	if ((dw0 & UTRD_CT_MASK) != UTRD_CT_UFS || (dw0 & UTRD_DD_MASK) != UTRD_DD_OUT) {
		return false;
	}
	if ((upiu[0] & 0x3f) != UPIU_COMMAND || upiu[1] != UPIU_FLAG_WRITE || upiu[2] != hc_write_window_lun) {
		return false;
	}
	if (upiu[4] & 0x0f) {
		return false;
	}
	if ((upiu[2] & LUN_WELL_KNOWN) || upiu[2] >= 8) {
		return false;
	}
	if (cdb[0] != 0x2a) {                   /* WRITE(10) only */
		return false;
	}
	lba = (uint64_t)cdb[2] << 24 | (uint64_t)cdb[3] << 16 | (uint64_t)cdb[4] << 8 | cdb[5];
	blocks = (uint64_t)cdb[7] << 8 | cdb[8];
	expected = (uint64_t)upiu[12] << 24 | (uint64_t)upiu[13] << 16 | (uint64_t)upiu[14] << 8 | upiu[15];
	if (blocks == 0 || expected != blocks * BLOCK) {
		return false;
	}
	if (lba < hc_write_window_first || lba - hc_write_window_first > hc_write_window_blocks) {
		return false;
	}
	if (blocks > hc_write_window_blocks - (lba - hc_write_window_first)) {
		return false;
	}
	return true;
}

static void
hc_make_write(struct hc_cmd *c, uint8_t lun, uint8_t tag, uint32_t lba, uint32_t blocks)
{
	uint32_t bytes = blocks * BLOCK;

	bzero(c, sizeof(*c));
	c->upiu[0] = UPIU_COMMAND;
	c->upiu[1] = UPIU_FLAG_WRITE;           /* simple task attribute, W set: host to device */
	c->upiu[2] = lun;
	c->upiu[3] = tag;
	c->upiu[12] = (uint8_t)(bytes >> 24);
	c->upiu[13] = (uint8_t)(bytes >> 16);
	c->upiu[14] = (uint8_t)(bytes >> 8);
	c->upiu[15] = (uint8_t)bytes;
	c->upiu[16] = 0x2a;                     /* WRITE(10) */
	c->upiu[18] = (uint8_t)(lba >> 24);
	c->upiu[19] = (uint8_t)(lba >> 16);
	c->upiu[20] = (uint8_t)(lba >> 8);
	c->upiu[21] = (uint8_t)lba;
	c->upiu[23] = (uint8_t)(blocks >> 8);
	c->upiu[24] = (uint8_t)blocks;
	c->dw0 = UTRD_CT_UFS | UTRD_DD_OUT;     /* no interrupt, no inline encryption */
}

'''

REFUSAL_NEW = (
    WRITE_CHECK
    + REFUSAL_ANCHOR
    + "\t/* " + MARK + ": the registered window is the one write this driver lets out. */\n"
    + "\tif (hc_write_allowed(upiu, dw0)) {\n"
    + "\t\treturn NULL;\n"
    + "\t}\n"
)

READ_END_ANCHOR = "	return error;\n}\n\n/* ---- the proof, and the switches ---- */\n"

WRITE_FUNC = r'''/*
 * HAKIOS-UFSHC-WRITE: whole blocks [offset, offset + len) of the window's logical unit from src --
 * the write twin of ufshc_read(), one slot's buffer at a time. For a block the controller reads,
 * the slot's buffer is cleaned before the doorbell rings; after the completion the same buffer is
 * cleaned and invalidated again, so no line of this kernel's cache can later be written back over
 * what the controller put on the flash.
 */
int
ufshc_write(uint8_t lun, uint64_t offset, const uint8_t *src, uint64_t len)
{
	uint32_t per = hc_slot_buffer / BLOCK;
	int error = 0;

	if (!hc_usable || !hc_in || hc_dead || hc_closed) {
		return ENXIO;
	}
	if (!hc_write_window_set || lun != hc_write_window_lun || len == 0 ||
	    offset % BLOCK != 0 || len % BLOCK != 0) {
		return EINVAL;
	}
	while (len > 0 && error == 0) {
		uint64_t first = offset / BLOCK;
		uint32_t blocks = (uint32_t)(len / BLOCK), take;
		struct hc_slot *s;
		struct hc_cmd c;
		char what[64];
		int e;

		if (blocks > per) {
			blocks = per;
		}
		if (first + blocks > 0xffffffffULL) {
			return EINVAL;
		}
		if (first < hc_write_window_first ||
		    blocks > hc_write_window_blocks - (first - hc_write_window_first)) {
			return EROFS;
		}
		s = hc_take(true);
		if (s == NULL) {
			return ENXIO;
		}
		take = blocks * BLOCK;
		memcpy(s->data, src, (size_t)take);
		FlushPoC_DcacheRegion((vm_offset_t)s->data, (size_t)take);
		hc_make_write(&c, lun, (uint8_t)s->number, (uint32_t)first, blocks);
		e = hc_place(s, &c, take);
		if (e == 0) {
			e = hc_ring(s);
		}
		if (e == 0) {
			snprintf(what, sizeof(what), "LUN %u, write blocks %u..%u", lun,
			    (uint32_t)first, (uint32_t)(first + blocks - 1));
			e = hc_complete(s, what, false);
			if (e == 0) {
				/* (the controller has the blocks; discard anything of them left here) */
				FlushPoC_DcacheRegion((vm_offset_t)s->data, (size_t)take);
			}
		}
		if (e != ETIMEDOUT) {
			hc_give(s);                     /* (a slot that never came back is not used again) */
		}
		if (e != 0) {
			error = e;
			break;
		}
		offset += take;
		src += take;
		len -= take;
	}
	return error;
}

void
ufshc_write_window(uint8_t lun, uint64_t first_block, uint64_t blocks)
{
	hc_write_window_lun = lun;
	hc_write_window_first = first_block;
	hc_write_window_blocks = blocks;
	hc_write_window_set = blocks != 0;
	hc_say("ufs: native: the one write window: LUN %u, blocks %llu..%llu (%llu blocks)\n",
	    lun, first_block, first_block + blocks - 1, blocks);
}

/* ---- the proof, and the switches ---- */
'''

READ_END_NEW = "	return error;\n}\n\n" + WRITE_FUNC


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


def main(root_arg):
    root = pathlib.Path(root_arg)
    ufshc = find_source(root, "hakios.ufshc.c")
    header = find_source(root, "hakios.ufshc.h")
    if ufshc is None or header is None:
        print("patch-ufshc-write: MISS hakios.ufshc.c/hakios.ufshc.h (searched from %s)" % root)
        return 1

    ctext = ufshc.read_text(encoding="utf-8", errors="surrogateescape")
    htext = header.read_text(encoding="utf-8", errors="surrogateescape")
    if MARK in ctext and MARK in htext:
        print("patch-ufshc-write: already applied (%s, %s)" % (ufshc, header))
        return 0

    problems = []
    for label, old, new, is_header in (
            ("the header's entry points", HEADER_OLD, HEADER_NEW, True),
            ("the window's statics", DEFINES_OLD, DEFINES_NEW, False),
            ("hc_refusal()'s definition", REFUSAL_ANCHOR, REFUSAL_NEW, False),
            ("the end of ufshc_read()", READ_END_ANCHOR, READ_END_NEW, False)):
        target, text = (header, htext) if is_header else (ufshc, ctext)
        found = text.count(old)
        if found != 1:
            problems.append("%s: %s appears %d times" % (target.name, label, found))
            continue
        text = text.replace(old, new, 1)
        if is_header:
            htext = text
        else:
            ctext = text
    if problems:
        print("patch-ufshc-write: MISS: " + "; ".join(problems))
        return 1
    if MARK not in ctext or MARK not in htext:
        print("patch-ufshc-write: MISS: the mark is not in both files")
        return 1

    for what, needle in (
            ("ufshc_write()", "ufshc_write(uint8_t lun, uint64_t offset, const uint8_t *src, uint64_t len)"),
            ("ufshc_write_window()", "ufshc_write_window(uint8_t lun, uint64_t first_block, uint64_t blocks)"),
            ("hc_make_write()", "hc_make_write(struct hc_cmd *c"),
            ("hc_write_allowed()", "hc_write_allowed(const uint8_t *upiu, uint32_t dw0)"),
            ("the window's statics", "hc_write_window_blocks"),
            ("the one check", "if (hc_write_allowed(upiu, dw0)) {")):
        if needle not in ctext:
            print("patch-ufshc-write: MISS: %s was not inserted" % what)
            return 1
    for needle in ("ufshc_write(uint8_t lun", "ufshc_write_window(uint8_t lun"):
        if needle not in htext:
            print("patch-ufshc-write: MISS: the header does not declare %s" % needle)
            return 1

    ufshc.write_text(ctext, encoding="utf-8", errors="surrogateescape")
    header.write_text(htext, encoding="utf-8", errors="surrogateescape")
    print("patch-ufshc-write: %s: one write window (WRITE(10), DD_OUT, the registered LUN/LBA run only)"
          % ufshc)
    print("patch-ufshc-write: %s: ufshc_write()/ufshc_write_window() declared" % header)
    print("patch-ufshc-write: the log ring can now be written by this kernel's own UFS driver")
    return 0


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        raise SystemExit(2)
    raise SystemExit(main(sys.argv[1]))
