#!/usr/bin/env python3
"""HAKIOS-BP-BLACK: black screen, white text in the middle, clear on a 5 s stall.

The AMOLED panel burns in anything static and bright, and the blue frame the
loader paints for HAKIOS-FBFILL used to stay behind the block all boot.  Three
changes, as asked for on 2026-11-27:

  1. the block is drawn white, in the middle of the panel, on black (the whole
     framebuffer is cleared to black once at init, so the fill_screen colour is
     gone);
  2. when no new stage has arrived for 5 seconds (a stall), the whole screen is
     cleared to black and the repaint thread stops -- a hung boot leaves nothing
     glowing on the panel;
  3. the same "no new stage for 5 s" rule replaces the old fixed 20 s hide.

Applied after ci/patch-kernel-bootprogress.py (and replaces
patch-kernel-bp-hide.py).  Idempotent; MISS exits 1.

    python3 ci/patch-kernel-bp-hide.py hakios/xnu-src/xnu-8796.121.2
"""
import sys
from pathlib import Path

MARK = "HAKIOS-BP-BLACK"

COLOR_ANCHORS = [
    ("#define HAKIOS_BP_YELLOW        0xFFFFFF00u",
     "#define HAKIOS_BP_YELLOW        0xFFFFFFFFu"),
    ("#define HAKIOS_BP_GREEN         0xFF00FF00u",
     "#define HAKIOS_BP_GREEN         0xFFFFFFFFu"),
]

STATICS_ANCHOR = "static uint32_t hakios_bp_stage_count;\n"
STATICS_INSERT = """\
static uint32_t hakios_bp_stage_count;
/* HAKIOS-BP-BLACK: where the block starts (middle of the panel), and the stall count */
static uint32_t hakios_bp_row_origin;
static uint32_t hakios_bp_stall;
static int hakios_bp_hidden;
"""

FILL_ANCHOR = """\
static void
hakios_bp_fill_row(uint32_t row, uint32_t color)
{
	uint32_t y, x;
"""

FILL_INSERT = """\
static void
hakios_bp_fill_row(uint32_t row, uint32_t color)
{
	uint32_t y, x;

	row += hakios_bp_row_origin;   /* HAKIOS-BP-BLACK: middle of the panel */
"""

INIT_ANCHOR = """\
	hakios_bp_width = (uint32_t)width;
	hakios_bp_height = (uint32_t)height;
"""

INIT_INSERT = """\
	/* HAKIOS-BP-OFF (2026-11-27): the loader log page owns the panel; boot-arg
	 * hakios_nobp=1 turns this block off completely (no drawing, no repaint thread). */
	{
		uint64_t lafa_nobp = 0;

		if (PE_parse_boot_argn("hakios_nobp", &lafa_nobp, sizeof(lafa_nobp)) && lafa_nobp != 0) {
			return;
		}
	}
	hakios_bp_width = (uint32_t)width;
	hakios_bp_height = (uint32_t)height;
	/* HAKIOS-BP-BLACK: middle of a black screen (the fill_screen colour and any
	 * earlier graphics are erased here), so nothing but the block is lit. */
	hakios_bp_row_origin =
	    (hakios_bp_height / HAKIOS_BP_LINE - (HAKIOS_BP_LOG_ROW + 1)) / 2;
	{
		uint64_t lafa_pixels = (uint64_t)hakios_bp_stride * (uint64_t)hakios_bp_height;
		uint64_t lafa_i;

		for (lafa_i = 0; lafa_i < lafa_pixels; lafa_i++) {
			hakios_bp_fb[lafa_i] = HAKIOS_BP_BLACK;
		}
	}
"""

Y_ANCHOR = "\ty = row * HAKIOS_BP_LINE;\n"
Y_INSERT = "\ty = (row + hakios_bp_row_origin) * HAKIOS_BP_LINE;\n"

PUTC_ANCHOR = ("\thakios_bp_glyph(c, hakios_bp_column * HAKIOS_BP_CELL, hakios_bp_row * HAKIOS_BP_LINE,\n"
               "\t    HAKIOS_BP_WHITE);\n")
PUTC_INSERT = ("\thakios_bp_glyph(c, hakios_bp_column * HAKIOS_BP_CELL,\n"
               "\t    (hakios_bp_row + hakios_bp_row_origin) * HAKIOS_BP_LINE, HAKIOS_BP_WHITE);\n")

TICK_ANCHOR = """\
static void
hakios_bp_tick(__unused thread_call_param_t p0, __unused thread_call_param_t p1)
{
	uint64_t flags, deadline;

	if (hakios_bp_panic_mode) {
		return;
	}
	flags = hakios_bp_daif();
	if (!hakios_bp_busy) {
		hakios_bp_busy = 1;
		hakios_bp_redraws++;
		hakios_bp_draw_history();
		hakios_bp_busy = 0;
	}
	hakios_bp_daif_restore(flags);
	if (!hakios_bp_panic_mode && hakios_bp_call != NULL) {
		clock_interval_to_deadline(1, NSEC_PER_SEC, &deadline);
		thread_call_enter_delayed(hakios_bp_call, deadline);
	}
}
"""

TICK_INSERT = """\
/* HAKIOS-BP-BLACK: clear the whole panel (the block has no background of its own) */
static void
hakios_bp_hide_screen(void)
{
	uint64_t lafa_pixels, lafa_i;

	if (hakios_bp_fb == NULL) {
		return;
	}
	lafa_pixels = (uint64_t)hakios_bp_stride * (uint64_t)hakios_bp_height;
	for (lafa_i = 0; lafa_i < lafa_pixels; lafa_i++) {
		hakios_bp_fb[lafa_i] = HAKIOS_BP_BLACK;
	}
	hakios_bp_barrier();
}

static void
hakios_bp_tick(__unused thread_call_param_t p0, __unused thread_call_param_t p1)
{
	static uint32_t lafa_last_stage;
	uint64_t flags, deadline;

	if (hakios_bp_panic_mode || hakios_bp_hidden) {
		return;
	}
	/* HAKIOS-BP-BLACK: five seconds without a new stage means the boot stalled:
	 * clear the panel and stop the repaint, so a hang cannot burn the panel. */
	if (hakios_bp_stage_count != lafa_last_stage) {
		lafa_last_stage = hakios_bp_stage_count;
		hakios_bp_stall = 0;
		hakios_bp_hidden = 0;
	} else if (++hakios_bp_stall >= 5) {
		hakios_bp_hidden = 1;
	}
	/* HAKIOS-BP-BLACK: five seconds without a stage means nothing is going to change; keep the
	 * panel black until a new stage arrives (not just one clear, which a repaint could undo). */
	if (hakios_bp_hidden) {
		hakios_bp_hide_screen();
		if (!hakios_bp_panic_mode && hakios_bp_call != NULL) {
			clock_interval_to_deadline(1, NSEC_PER_SEC, &deadline);
			thread_call_enter_delayed(hakios_bp_call, deadline);
		}
		return;
	}
	flags = hakios_bp_daif();
	if (!hakios_bp_busy) {
		hakios_bp_busy = 1;
		hakios_bp_redraws++;
		hakios_bp_draw_history();
		hakios_bp_busy = 0;
	}
	hakios_bp_daif_restore(flags);
	if (!hakios_bp_panic_mode && hakios_bp_call != NULL) {
		clock_interval_to_deadline(1, NSEC_PER_SEC, &deadline);
		thread_call_enter_delayed(hakios_bp_call, deadline);
	}
}
"""


def main() -> int:
    root = Path(sys.argv[1] if len(sys.argv) > 1 else "xnu")
    src = next(iter(root.rglob("bsd/kern/hakios_bootprogress.c")), None)
    if src is None:
        print("patch-bp-hide: MISS bsd/kern/hakios_bootprogress.c (bootprogress first)", file=sys.stderr)
        return 1
    text = src.read_text(encoding="utf-8")
    if MARK in text:
        print("patch-bp-hide: already applied")
        return 0
    if "HAKIOS-BP-HIDE" in text:
        print("patch-bp-hide: the 20 s hide (v1) is already in the tree; refusing to mix", file=sys.stderr)
        return 1
    for name, anchor in (("statics", STATICS_ANCHOR), ("fill", FILL_ANCHOR),
                         ("init", INIT_ANCHOR), ("tick", TICK_ANCHOR)):
        n = text.count(anchor)
        if n != 1:
            print(f"patch-bp-hide: MISS {name} anchor x{n}", file=sys.stderr)
            return 1
    for old, new in COLOR_ANCHORS:
        if text.count(old) != 1:
            print(f"patch-bp-hide: MISS colour anchor {old!r}", file=sys.stderr)
            return 1
        text = text.replace(old, new, 1)
    text = text.replace(STATICS_ANCHOR, STATICS_INSERT, 1)
    text = text.replace(FILL_ANCHOR, FILL_INSERT, 1)
    if text.count(Y_ANCHOR) != 1 or text.count(PUTC_ANCHOR) != 1:
        print("patch-bp-hide: MISS centred-text anchors", file=sys.stderr)
        return 1
    text = text.replace(Y_ANCHOR, Y_INSERT, 1)
    text = text.replace(PUTC_ANCHOR, PUTC_INSERT, 1)
    text = text.replace(INIT_ANCHOR, INIT_INSERT, 1)
    text = text.replace(TICK_ANCHOR, TICK_INSERT, 1)
    src.write_text(text, encoding="utf-8")
    print("patch-bp-hide: black screen, white text in the middle, 5 s stall clears it")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
