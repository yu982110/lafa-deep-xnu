#!/usr/bin/env python3
"""patch-kernel-bootprogress.py -- BootProgress: the kernel paints its own boot log on the panel.

Same-machine upstream UniXNU-lafa carries a kernel-side "BootProgress" console
(drivers/BootProgress/BootProgress.c): an 8x16-font text console on the boot
framebuffer whose last lines say how far the kernel got, repainted by its own timer,
with the panic message dumped to the panel.  This port's boot has the same problem it
solves: the panel goes black after the loader hands over and there is no UART, so a
kernel that stops (or execs the wrong launchd) leaves nothing to read.

This patch installs a cut-down version of it in this tree:

  bsd/kern/hakios_bootprogress.c   (new file)
      * an embedded 8x16 ASCII font, scaled 2x: 16x32 px cells, 90 columns;
      * hakios_bp_init(): take the geometry the loader passed in boot_args.Video
        (PE_init_platform copies it to PE_state.video; depth 32 / 1440x3136 / stride
        5760 on this panel), fall back to those lafa panel constants when the loader's
        values are not usable, then map the framebuffer with ml_io_map_unmappable()
        -- the mapping ci/patch-kernel-fb.py already proved on this hardware -- and
        return quietly if the map fails (nothing panics, the boot goes on);
      * hakios_bp_stage()/hakios_bp_printf(): white on black, last 8 stage lines kept
        and redrawn, a live log under them;
      * a one-second thread_call that redraws the last stages and a tick counter, so a
        later driver that clears the panel cannot leave it blank for good;
      * hakios_bp_panic(): on a panic, paint the panic text (with the last stages and
        the exception registers would be in upstream; here the message is what matters)
        and then return to the ordinary panic path unchanged.

  hooks, one anchor each (any drift prints MISS and exits 1, so a build cannot ship a
  kernel whose screen console silently disappeared):

      bsd/kern/bsd_init.c   after `vfsinit();`  -> hakios_bp_init() + stage "S6 bsd_init"
                            after the root mount loop -> stage "S6b root mounted"
                            before `load_init_program(p);` -> stage + "exec init: /sbin/launchd"
      bsd/kern/kern_exec.c  inside the init-nokill report helper (ci/patch-kernel-init-nokill.py,
                            which is why this step runs after it) -> "EXEC FAIL errno=... ns=... code=..."
      osfmk/kern/debug.c    at the top of panic_trap_to_debugger() -> hakios_bp_panic(...)
      bsd/conf/files        bsd/kern/hakios_bootprogress.c  standard

Ordering: this script edits bsd_init.c/kern_exec.c/debug.c, so the workflow runs it after
every other kernel patch and before `make kernel`.  bsd/conf/files is appended to, not
sorted, so no other patch's anchor moves.

Idempotent (HAKIOS-BP markers in every edited file): re-running on a patched tree is a
no-op.

    python3 ci/patch-kernel-bootprogress.py <xnu source tree>
"""
import pathlib
import sys

MARK = "HAKIOS-BP"

NEW_FILE = "bsd/kern/hakios_bootprogress.c"

# ------------------------------------------------------------------------------------------------
# bsd/kern/hakios_bootprogress.c

BP_C = r'''/*
 * HAKIOS-BP: an early framebuffer console for the lafa panel (realme GT8 Pro / SM8850).
 *
 * The same-machine upstream UniXNU-lafa keeps a kernel-side BootProgress console; this is
 * its cut-down port for this tree.  There is no UART on this phone and the panel goes black
 * once the loader hands over, so from bsd_init() on this file paints what the kernel is
 * doing on the boot framebuffer itself:
 *
 *   - the last eight stage lines (recorded by hakios_bp_stage()),
 *   - a log area under them (hakios_bp_printf()),
 *   - a one-second repaint of the stage block, so a later driver that clears the panel does
 *     not leave the screen blank for good,
 *   - and, on a panic, the panic text (hakios_bp_panic()).
 *
 * Framebuffer: the loader fills boot_args.Video (v_baseAddr=0xFC800000 physical, 1440x3136,
 * stride 5760, depth 32); PE_init_platform() copies those values into PE_state.video, which
 * is what this file reads.  That region is outside the kernel's physmap, so it is mapped
 * with ml_io_map_unmappable() -- the mapping ci/patch-kernel-fb.py already proved on this
 * hardware (ml_io_map()'s io_submap is only 8 MB, the buffer is 18 MB).  Mapping happens
 * in bsd_init() after vfsinit(), i.e. after vm_mem_bootstrap() made kernel_map live.  If the
 * map fails the console prints why and turns itself off; nothing here panics or waits.
 *
 * Written for the boot CPU path: draw calls take DAIF, keep a non-atomic busy flag (text
 * corruption from a concurrent draw would be cosmetic; no kernel data structure is shared)
 * and use a dsb before returning so the pixels are out before the next stage is recorded.
 */

#include <sys/param.h>
#include <sys/types.h>
#include <sys/systm.h>
#include <stdarg.h>

#include <pexpert/pexpert.h>    /* PE_state.video: boot_args.Video as PE_init_platform saved it */
#include <mach/vm_param.h>      /* round_page() */
#include <vm/pmap.h>            /* VM_WIMG_WCOMB (BSD_KERNEL_PRIVATE) */
#include <kern/clock.h>         /* clock_interval_to_deadline(), NSEC_PER_SEC */
#include <kern/thread.h>
#include <kern/thread_call.h>   /* the one-second repaint */

/*
 * <arm/machine_routines.h> guards the IO-map prototypes with MACH_KERNEL_PRIVATE and BSD
 * sources are built with only BSD_KERNEL_PRIVATE; bsd/dev/memdev.c solves that the same way
 * (by declaring what it needs itself), so do that here.
 */
extern vm_offset_t ml_io_map_unmappable(vm_offset_t phys_addr, vm_size_t size, uint32_t flags);

/* entry points (bsd_init.c, kern_exec.c and debug.c declare them again where they use them) */
void hakios_bp_init(void);
int hakios_bp_active(void);
void hakios_bp_printf(const char *format, ...);
void hakios_bp_stage(const char *text);
void hakios_bp_panic(const char *format, va_list *args);

/* the lafa panel, measured on the device and what the loader puts in boot_args.Video */
#define HAKIOS_BP_PANEL_PHYS    0xFC800000UL
#define HAKIOS_BP_PANEL_WIDTH   1440u
#define HAKIOS_BP_PANEL_HEIGHT  3136u
#define HAKIOS_BP_PANEL_STRIDE  5760u    /* bytes per row, 1440 px * 4 */

/* 8x16 font at 2x: 16x32 px cells -> 90 columns, 98 rows on this panel */
#define HAKIOS_BP_SCALE         2u
#define HAKIOS_BP_CELL          (8u * HAKIOS_BP_SCALE)
#define HAKIOS_BP_LINE          (16u * HAKIOS_BP_SCALE)

#define HAKIOS_BP_HISTORY       8u
#define HAKIOS_BP_STAGE_BYTES   96u
#define HAKIOS_BP_MAX_BYTES     240u
#define HAKIOS_BP_PANIC_BYTES   2048u

#define HAKIOS_BP_TITLE_ROW     0u
#define HAKIOS_BP_HISTORY_ROW   1u
#define HAKIOS_BP_HEARTBEAT_ROW (HAKIOS_BP_HISTORY_ROW + HAKIOS_BP_HISTORY)
#define HAKIOS_BP_LOG_ROW       (HAKIOS_BP_HEARTBEAT_ROW + 2u)

/* xRGB, opaque: the panel scans out 32 bpp with the top byte ignored */
#define HAKIOS_BP_BLACK         0xFF000000u
#define HAKIOS_BP_WHITE         0xFFFFFFFFu
#define HAKIOS_BP_YELLOW        0xFFFFFF00u
#define HAKIOS_BP_GREEN         0xFF00FF00u
#define HAKIOS_BP_RED           0xFFFF4040u
#define HAKIOS_BP_BLUE          0xFF4040FFu

/* 8x16 bitmap font, ASCII 32..126 (public-domain VGA-style glyphs; also in ci/hakios/earlyfb-font.inc) */
static const uint8_t hakios_bp_font[95][16] = {
    /*  32   */ { 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  33 ! */ { 0x00, 0x00, 0x10, 0x10, 0x10, 0x10, 0x10, 0x00, 0x10, 0x10, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  34 " */ { 0x00, 0x00, 0x68, 0x68, 0x28, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  35 # */ { 0x00, 0x00, 0x28, 0x28, 0xfc, 0x28, 0x28, 0xfc, 0x48, 0x48, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  36 $ */ { 0x00, 0x10, 0x38, 0x50, 0x50, 0x70, 0x18, 0x34, 0x3c, 0x78, 0x20, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  37 % */ { 0x00, 0x00, 0x64, 0xac, 0xb8, 0x70, 0x3c, 0x34, 0x54, 0xcc, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  38 & */ { 0x00, 0x00, 0x38, 0x48, 0x58, 0x70, 0x74, 0xdc, 0xcc, 0x7c, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  39 ' */ { 0x00, 0x00, 0x10, 0x10, 0x10, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  40 ( */ { 0x00, 0x08, 0x10, 0x30, 0x20, 0x20, 0x20, 0x20, 0x20, 0x30, 0x10, 0x08, 0x00, 0x00, 0x00, 0x00 },
    /*  41 ) */ { 0x00, 0x20, 0x30, 0x10, 0x18, 0x08, 0x08, 0x08, 0x18, 0x10, 0x30, 0x20, 0x00, 0x00, 0x00, 0x00 },
    /*  42 * */ { 0x00, 0x00, 0x10, 0x5c, 0x38, 0x58, 0x10, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  43 + */ { 0x00, 0x00, 0x00, 0x00, 0x10, 0x10, 0xfc, 0x10, 0x10, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  44 , */ { 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x30, 0x10, 0x10, 0x60, 0x00, 0x00, 0x00, 0x00 },
    /*  45 - */ { 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x78, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  46 . */ { 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x30, 0x30, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  47 / */ { 0x00, 0x00, 0x0c, 0x08, 0x18, 0x10, 0x10, 0x20, 0x20, 0x40, 0x40, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  48 0 */ { 0x00, 0x00, 0x38, 0x4c, 0x4c, 0xdc, 0xf4, 0x44, 0x4c, 0x38, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  49 1 */ { 0x00, 0x00, 0x30, 0x50, 0x10, 0x10, 0x10, 0x10, 0x10, 0x7c, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  50 2 */ { 0x00, 0x00, 0x38, 0x48, 0x0c, 0x08, 0x18, 0x30, 0x60, 0x7c, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  51 3 */ { 0x00, 0x00, 0x78, 0x08, 0x08, 0x38, 0x0c, 0x04, 0x0c, 0x78, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  52 4 */ { 0x00, 0x00, 0x18, 0x38, 0x28, 0x48, 0xc8, 0xfc, 0x08, 0x08, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  53 5 */ { 0x00, 0x00, 0x78, 0x40, 0x40, 0x78, 0x0c, 0x0c, 0x08, 0x78, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  54 6 */ { 0x00, 0x00, 0x3c, 0x60, 0x40, 0x78, 0x4c, 0x44, 0x4c, 0x38, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  55 7 */ { 0x00, 0x00, 0x7c, 0x0c, 0x08, 0x08, 0x10, 0x10, 0x20, 0x20, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  56 8 */ { 0x00, 0x00, 0x78, 0x4c, 0x6c, 0x38, 0x6c, 0x44, 0x4c, 0x78, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  57 9 */ { 0x00, 0x00, 0x38, 0x4c, 0x44, 0x4c, 0x7c, 0x0c, 0x08, 0x70, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  58 : */ { 0x00, 0x00, 0x00, 0x00, 0x30, 0x30, 0x00, 0x00, 0x30, 0x30, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  59 ; */ { 0x00, 0x00, 0x00, 0x00, 0x30, 0x30, 0x00, 0x00, 0x30, 0x10, 0x10, 0x60, 0x00, 0x00, 0x00, 0x00 },
    /*  60 < */ { 0x00, 0x00, 0x00, 0x08, 0x18, 0x20, 0x60, 0x20, 0x18, 0x08, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  61 = */ { 0x00, 0x00, 0x00, 0x00, 0x00, 0x7c, 0x00, 0x7c, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  62 > */ { 0x00, 0x00, 0x00, 0x60, 0x30, 0x18, 0x0c, 0x18, 0x30, 0x60, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  63 ? */ { 0x00, 0x00, 0x30, 0x18, 0x08, 0x08, 0x38, 0x00, 0x30, 0x30, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  64 @ */ { 0x00, 0x00, 0x38, 0x64, 0x46, 0xba, 0xaa, 0xbc, 0xbc, 0x80, 0xc0, 0x78, 0x00, 0x00, 0x00, 0x00 },
    /*  65 A */ { 0x00, 0x00, 0x30, 0x38, 0x28, 0x68, 0x4c, 0x7c, 0xc4, 0x86, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  66 B */ { 0x00, 0x00, 0x78, 0x4c, 0x4c, 0x78, 0x4c, 0x44, 0x4c, 0x78, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  67 C */ { 0x00, 0x00, 0x3c, 0x60, 0x40, 0x40, 0xc0, 0x40, 0x60, 0x3c, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  68 D */ { 0x00, 0x00, 0x78, 0x4c, 0x44, 0x44, 0x44, 0x44, 0x4c, 0x78, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  69 E */ { 0x00, 0x00, 0x7c, 0x40, 0x40, 0x7c, 0x40, 0x40, 0x40, 0x7c, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  70 F */ { 0x00, 0x00, 0x7c, 0x40, 0x40, 0x78, 0x40, 0x40, 0x40, 0x40, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  71 G */ { 0x00, 0x00, 0x3c, 0x60, 0x40, 0xdc, 0xc4, 0xc4, 0x64, 0x3c, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  72 H */ { 0x00, 0x00, 0x44, 0x44, 0x44, 0x7c, 0x44, 0x44, 0x44, 0x44, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  73 I */ { 0x00, 0x00, 0x7c, 0x10, 0x10, 0x10, 0x10, 0x10, 0x10, 0x7c, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  74 J */ { 0x00, 0x00, 0x78, 0x08, 0x08, 0x08, 0x08, 0x08, 0x48, 0x70, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  75 K */ { 0x00, 0x00, 0x4c, 0x48, 0x50, 0x70, 0x60, 0x50, 0x48, 0x4c, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  76 L */ { 0x00, 0x00, 0x60, 0x60, 0x60, 0x60, 0x60, 0x60, 0x60, 0x7c, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  77 M */ { 0x00, 0x00, 0x4c, 0xcc, 0xec, 0xb4, 0x94, 0x84, 0x84, 0x84, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  78 N */ { 0x00, 0x00, 0x44, 0x64, 0x64, 0x54, 0x54, 0x5c, 0x4c, 0x4c, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  79 O */ { 0x00, 0x00, 0x38, 0x4c, 0xc4, 0xc4, 0xc4, 0xc4, 0x4c, 0x38, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  80 P */ { 0x00, 0x00, 0x78, 0x4c, 0x44, 0x4c, 0x78, 0x40, 0x40, 0x40, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  81 Q */ { 0x00, 0x00, 0x38, 0x4c, 0xc4, 0xc4, 0xc4, 0xc4, 0x4c, 0x78, 0x10, 0x1c, 0x00, 0x00, 0x00, 0x00 },
    /*  82 R */ { 0x00, 0x00, 0x78, 0x4c, 0x4c, 0x48, 0x78, 0x58, 0x4c, 0x44, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  83 S */ { 0x00, 0x00, 0x38, 0x40, 0x40, 0x70, 0x18, 0x0c, 0x0c, 0x78, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  84 T */ { 0x00, 0x00, 0xfc, 0x10, 0x10, 0x10, 0x10, 0x10, 0x10, 0x10, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  85 U */ { 0x00, 0x00, 0x44, 0x44, 0x44, 0x44, 0x44, 0x44, 0x4c, 0x78, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  86 V */ { 0x00, 0x00, 0x86, 0xc4, 0x44, 0x4c, 0x68, 0x28, 0x38, 0x30, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  87 W */ { 0x00, 0x00, 0x84, 0x84, 0x84, 0xd4, 0xf4, 0x6c, 0x6c, 0x4c, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  88 X */ { 0x00, 0x00, 0xc4, 0x68, 0x38, 0x30, 0x30, 0x38, 0x4c, 0xc4, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  89 Y */ { 0x00, 0x00, 0xc4, 0x44, 0x68, 0x38, 0x30, 0x10, 0x10, 0x10, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  90 Z */ { 0x00, 0x00, 0x7c, 0x08, 0x08, 0x10, 0x30, 0x20, 0x40, 0x7c, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  91 [ */ { 0x00, 0x00, 0x38, 0x20, 0x20, 0x20, 0x20, 0x20, 0x20, 0x20, 0x20, 0x38, 0x00, 0x00, 0x00, 0x00 },
    /*  92 \ */ { 0x00, 0x00, 0x40, 0x60, 0x20, 0x30, 0x10, 0x10, 0x08, 0x08, 0x04, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  93 ] */ { 0x00, 0x00, 0x38, 0x18, 0x18, 0x18, 0x18, 0x18, 0x18, 0x18, 0x18, 0x38, 0x00, 0x00, 0x00, 0x00 },
    /*  94 ^ */ { 0x00, 0x00, 0x30, 0x38, 0x68, 0x44, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  95 _ */ { 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0xfe, 0x00, 0x00, 0x00, 0x00 },
    /*  96 ` */ { 0x00, 0x60, 0x30, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  97 a */ { 0x00, 0x00, 0x00, 0x00, 0x78, 0x0c, 0x7c, 0x4c, 0x4c, 0x7c, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  98 b */ { 0x00, 0x00, 0x40, 0x40, 0x78, 0x6c, 0x44, 0x44, 0x4c, 0x78, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /*  99 c */ { 0x00, 0x00, 0x00, 0x00, 0x3c, 0x60, 0x40, 0x40, 0x60, 0x3c, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /* 100 d */ { 0x00, 0x00, 0x0c, 0x0c, 0x3c, 0x4c, 0x4c, 0x4c, 0x4c, 0x7c, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /* 101 e */ { 0x00, 0x00, 0x00, 0x00, 0x38, 0x4c, 0x7c, 0x40, 0x60, 0x3c, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /* 102 f */ { 0x00, 0x00, 0x1c, 0x30, 0x30, 0xfc, 0x30, 0x30, 0x30, 0x30, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /* 103 g */ { 0x00, 0x00, 0x00, 0x00, 0x3c, 0x4c, 0x4c, 0x78, 0x40, 0x7c, 0x44, 0x78, 0x00, 0x00, 0x00, 0x00 },
    /* 104 h */ { 0x00, 0x00, 0x40, 0x40, 0x78, 0x6c, 0x44, 0x44, 0x44, 0x44, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /* 105 i */ { 0x00, 0x10, 0x10, 0x00, 0x70, 0x10, 0x10, 0x10, 0x10, 0x7c, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /* 106 j */ { 0x00, 0x08, 0x08, 0x00, 0x78, 0x08, 0x08, 0x08, 0x08, 0x08, 0x08, 0x70, 0x00, 0x00, 0x00, 0x00 },
    /* 107 k */ { 0x00, 0x00, 0x40, 0x40, 0x4c, 0x58, 0x70, 0x70, 0x58, 0x4c, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /* 108 l */ { 0x00, 0x00, 0x70, 0x10, 0x10, 0x10, 0x10, 0x10, 0x10, 0x7c, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /* 109 m */ { 0x00, 0x00, 0x00, 0x00, 0xfc, 0xd4, 0xd4, 0xd4, 0xd4, 0xd4, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /* 110 n */ { 0x00, 0x00, 0x00, 0x00, 0x78, 0x6c, 0x44, 0x44, 0x44, 0x44, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /* 111 o */ { 0x00, 0x00, 0x00, 0x00, 0x38, 0x4c, 0x44, 0xc4, 0x4c, 0x38, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /* 112 p */ { 0x00, 0x00, 0x00, 0x00, 0x78, 0x6c, 0x44, 0x44, 0x4c, 0x78, 0x40, 0x40, 0x00, 0x00, 0x00, 0x00 },
    /* 113 q */ { 0x00, 0x00, 0x00, 0x00, 0x3c, 0x4c, 0x4c, 0x4c, 0x4c, 0x7c, 0x0c, 0x0c, 0x00, 0x00, 0x00, 0x00 },
    /* 114 r */ { 0x00, 0x00, 0x00, 0x00, 0x7c, 0x64, 0x40, 0x40, 0x40, 0x40, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /* 115 s */ { 0x00, 0x00, 0x00, 0x00, 0x38, 0x40, 0x70, 0x18, 0x0c, 0x78, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /* 116 t */ { 0x00, 0x00, 0x20, 0x20, 0xfc, 0x20, 0x20, 0x20, 0x20, 0x1c, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /* 117 u */ { 0x00, 0x00, 0x00, 0x00, 0x44, 0x44, 0x44, 0x44, 0x4c, 0x7c, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /* 118 v */ { 0x00, 0x00, 0x00, 0x00, 0xc4, 0x4c, 0x48, 0x28, 0x28, 0x30, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /* 119 w */ { 0x00, 0x00, 0x00, 0x00, 0x84, 0xd4, 0xf4, 0x64, 0x6c, 0x6c, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /* 120 x */ { 0x00, 0x00, 0x00, 0x00, 0x4c, 0x68, 0x30, 0x38, 0x68, 0x4c, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /* 121 y */ { 0x00, 0x00, 0x00, 0x00, 0xc4, 0x4c, 0x48, 0x28, 0x30, 0x30, 0x20, 0xe0, 0x00, 0x00, 0x00, 0x00 },
    /* 122 z */ { 0x00, 0x00, 0x00, 0x00, 0x7c, 0x08, 0x10, 0x20, 0x20, 0x7c, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },
    /* 123 { */ { 0x00, 0x00, 0x18, 0x10, 0x30, 0x30, 0x60, 0x30, 0x30, 0x30, 0x10, 0x18, 0x00, 0x00, 0x00, 0x00 },
    /* 124 | */ { 0x10, 0x10, 0x10, 0x10, 0x10, 0x10, 0x10, 0x10, 0x10, 0x10, 0x10, 0x10, 0x00, 0x00, 0x00, 0x00 },
    /* 125 } */ { 0x00, 0x00, 0x70, 0x10, 0x10, 0x10, 0x1c, 0x10, 0x10, 0x10, 0x10, 0x70, 0x00, 0x00, 0x00, 0x00 },
    /* 126 ~ */ { 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x74, 0xdc, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00 },

};

static volatile uint32_t *hakios_bp_fb;         /* mapped framebuffer, NULL when off */
static uint32_t hakios_bp_width;                /* pixels */
static uint32_t hakios_bp_height;               /* pixels */
static uint32_t hakios_bp_stride;               /* pixels per row (32 bpp) */
static uint32_t hakios_bp_row;                  /* cursor for the log area */
static uint32_t hakios_bp_column;
static int hakios_bp_busy;
static int hakios_bp_panic_mode;
static int hakios_bp_ready;
static char hakios_bp_stages[HAKIOS_BP_HISTORY][HAKIOS_BP_STAGE_BYTES];
static uint32_t hakios_bp_stage_count;
static uint32_t hakios_bp_redraws;
static thread_call_t hakios_bp_call;
static char hakios_bp_panic_text[HAKIOS_BP_PANIC_BYTES];

static uint64_t
hakios_bp_daif(void)
{
	uint64_t flags;

	__asm__ volatile("mrs %0, daif" : "=r"(flags) :: "memory");
	__asm__ volatile("msr daifset, #15" ::: "memory");
	return flags;
}

static void
hakios_bp_daif_restore(uint64_t flags)
{
	__asm__ volatile("msr daif, %0" :: "r"(flags) : "memory");
}

static void
hakios_bp_barrier(void)
{
	__asm__ volatile("dsb sy" ::: "memory");
}

static void
hakios_bp_fill_row(uint32_t row, uint32_t color)
{
	uint32_t y, x;
	volatile uint32_t *line;

	if (hakios_bp_fb == NULL || (row + 1) * HAKIOS_BP_LINE > hakios_bp_height) {
		return;
	}
	for (y = 0; y < HAKIOS_BP_LINE; y++) {
		line = hakios_bp_fb + (uint64_t)(row * HAKIOS_BP_LINE + y) * hakios_bp_stride;
		for (x = 0; x < hakios_bp_width; x++) {
			line[x] = color;
		}
	}
}

static void
hakios_bp_clear_row(uint32_t row)
{
	hakios_bp_fill_row(row, HAKIOS_BP_BLACK);
}

static void
hakios_bp_glyph(char c, uint32_t x, uint32_t y, uint32_t color)
{
	const uint8_t *glyph;
	uint32_t gy, gx, sy, sx;

	if (hakios_bp_fb == NULL) {
		return;
	}
	if (c < 32 || c > 126) {
		c = '?';
	}
	if (x + HAKIOS_BP_CELL > hakios_bp_width || y + HAKIOS_BP_LINE > hakios_bp_height) {
		return;
	}
	glyph = hakios_bp_font[(uint32_t)c - 32];
	for (gy = 0; gy < 16; gy++) {
		uint8_t bits = glyph[gy];
		for (gx = 0; gx < 8; gx++) {
			uint32_t pixel = (bits & (0x80u >> gx)) ? color : HAKIOS_BP_BLACK;
			for (sy = 0; sy < HAKIOS_BP_SCALE; sy++) {
				volatile uint32_t *line = hakios_bp_fb +
				    (uint64_t)(y + gy * HAKIOS_BP_SCALE + sy) * hakios_bp_stride;
				for (sx = 0; sx < HAKIOS_BP_SCALE; sx++) {
					line[x + gx * HAKIOS_BP_SCALE + sx] = pixel;
				}
			}
		}
	}
}

static void
hakios_bp_draw_text_row(uint32_t row, const char *text, uint32_t color)
{
	uint32_t columns = hakios_bp_width / HAKIOS_BP_CELL;
	uint32_t column, y;

	if (hakios_bp_fb == NULL || text == NULL) {
		return;
	}
	if ((row + 1) * HAKIOS_BP_LINE > hakios_bp_height) {
		return;
	}
	hakios_bp_clear_row(row);
	y = row * HAKIOS_BP_LINE;
	for (column = 0; text[column] != 0 && column < columns; column++) {
		hakios_bp_glyph(text[column], column * HAKIOS_BP_CELL, y, color);
	}
}

static void
hakios_bp_putc(char c)
{
	uint32_t columns = hakios_bp_width / HAKIOS_BP_CELL;
	uint32_t rows = hakios_bp_height / HAKIOS_BP_LINE;

	if (c == '\r') {
		hakios_bp_column = 0;
		return;
	}
	if (c == '\n' || hakios_bp_column >= columns) {
		hakios_bp_column = 0;
		hakios_bp_row++;
		if (hakios_bp_row >= rows) {
			hakios_bp_row = HAKIOS_BP_LOG_ROW;
		}
		hakios_bp_clear_row(hakios_bp_row);
		if (c == '\n') {
			return;
		}
	}
	hakios_bp_glyph(c, hakios_bp_column * HAKIOS_BP_CELL, hakios_bp_row * HAKIOS_BP_LINE,
	    HAKIOS_BP_WHITE);
	hakios_bp_column++;
}

static void
hakios_bp_text(const char *text)
{
	if (text == NULL) {
		return;
	}
	while (*text != 0) {
		hakios_bp_putc(*text++);
	}
}

static void
hakios_bp_copy(char *dst, const char *src, size_t size)
{
	size_t i = 0;

	if (src != NULL) {
		for (; i + 1 < size && src[i] != 0; i++) {
			char c = src[i];
			dst[i] = (c >= 32 && c <= 126) ? c : ' ';
		}
	}
	dst[i] = 0;
}

static void
hakios_bp_draw_history(void)
{
	uint32_t count, first, i;
	char line[HAKIOS_BP_STAGE_BYTES + 8];

	if (hakios_bp_fb == NULL) {
		return;
	}
	/* the title is repainted with the stages: a full-screen fill after us would erase it once */
	hakios_bp_draw_text_row(HAKIOS_BP_TITLE_ROW,
	    "XNU / lafa (realme GT8 Pro, SM8850) boot progress -- HAKIOS-BP", HAKIOS_BP_WHITE);
	count = hakios_bp_stage_count < HAKIOS_BP_HISTORY ? hakios_bp_stage_count : HAKIOS_BP_HISTORY;
	first = hakios_bp_stage_count - count;
	for (i = 0; i < HAKIOS_BP_HISTORY; i++) {
		if (i < count) {
			snprintf(line, sizeof(line), "%s%s", (i + 1 == count) ? "> " : "  ",
			    hakios_bp_stages[(first + i) % HAKIOS_BP_HISTORY]);
			hakios_bp_draw_text_row(HAKIOS_BP_HISTORY_ROW + i, line,
			    (i + 1 == count) ? HAKIOS_BP_YELLOW : HAKIOS_BP_WHITE);
		} else {
			hakios_bp_clear_row(HAKIOS_BP_HISTORY_ROW + i);
		}
	}
	snprintf(line, sizeof(line), "HAKIOS-BP: %u s of boot progress logged (1 s repaint)",
	    hakios_bp_redraws);
	hakios_bp_draw_text_row(HAKIOS_BP_HEARTBEAT_ROW, line, HAKIOS_BP_GREEN);
	hakios_bp_barrier();
}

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

static int
hakios_bp_geometry_ok(uint64_t phys, uint64_t width, uint64_t height, uint64_t stride,
    uint64_t depth)
{
	if (phys == 0 || (phys & 3) != 0 || depth != 32) {
		return 0;
	}
	if (width < 8 * HAKIOS_BP_SCALE || width > 8192 ||
	    height < 8 * HAKIOS_BP_LINE || height > 8192) {
		return 0;
	}
	if (stride < width * 4 || stride > 65536 || (stride & 3) != 0) {
		return 0;
	}
	if (stride * height > (64ull << 20)) {
		return 0;
	}
	return 1;
}

int
hakios_bp_active(void)
{
	return hakios_bp_fb != NULL;
}

/*
 * Called once from bsd_init(), right after vfsinit(): kernel_map is live from
 * vm_mem_bootstrap() on, so the panel can be mapped here.  Every failure only prints.
 */
void
hakios_bp_init(void)
{
	PE_Video video;
	uint64_t phys, width, height, stride, depth;
	vm_size_t size;
	vm_offset_t mapped;
	uint64_t deadline;
	char line[128];

	if (hakios_bp_ready) {
		return;
	}
	hakios_bp_ready = 1;
	hakios_bp_panic_mode = 0;
	hakios_bp_stage_count = 0;
	hakios_bp_redraws = 0;
	hakios_bp_busy = 0;
	hakios_bp_row = HAKIOS_BP_LOG_ROW;
	hakios_bp_column = 0;

	video = PE_state.video;
	phys = ((uint64_t)video.v_baseAddr) & ~(uint64_t)3;
	width = (uint64_t)video.v_width;
	height = (uint64_t)video.v_height;
	stride = (uint64_t)video.v_rowBytes;
	depth = (uint64_t)video.v_depth;
	if (!hakios_bp_geometry_ok(phys, width, height, stride, depth)) {
		printf("HAKIOS-BP: boot video %llux%llu stride %llu depth %llu at 0x%llx is not "
		    "usable; using this panel's constants\n",
		    (unsigned long long)width, (unsigned long long)height,
		    (unsigned long long)stride, (unsigned long long)depth,
		    (unsigned long long)phys);
		phys = HAKIOS_BP_PANEL_PHYS;
		width = HAKIOS_BP_PANEL_WIDTH;
		height = HAKIOS_BP_PANEL_HEIGHT;
		stride = HAKIOS_BP_PANEL_STRIDE;
		depth = 32;
	}
	if (video.v_rotate != 0) {
		printf("HAKIOS-BP: note: the boot video is rotated (%lu); drawing linear\n",
		    (unsigned long)video.v_rotate);
	}
	size = (vm_size_t)(stride * height);
	mapped = ml_io_map_unmappable((vm_offset_t)phys, size, VM_WIMG_WCOMB);
	if (mapped == 0) {
		printf("HAKIOS-BP: ml_io_map_unmappable(0x%llx, %llu) failed: no on-screen boot "
		    "progress this boot\n", (unsigned long long)phys, (unsigned long long)size);
		return;
	}
	hakios_bp_fb = (volatile uint32_t *)(uintptr_t)mapped;
	hakios_bp_width = (uint32_t)width;
	hakios_bp_height = (uint32_t)height;
	hakios_bp_stride = (uint32_t)(stride / 4);

	snprintf(line, sizeof(line), "HAKIOS-BP: %ux%u stride %u at PA 0x%llx, VA 0x%lx",
	    (unsigned)width, (unsigned)height, (unsigned)(stride / 4),
	    (unsigned long long)phys, (unsigned long)mapped);
	printf("%s\n", line);

	/* our area starts black so the text is readable over whatever the loader/firmware left */
	{
		uint32_t row;

		for (row = 0; row <= HAKIOS_BP_LOG_ROW; row++) {
			hakios_bp_clear_row(row);
		}
	}
	hakios_bp_draw_text_row(HAKIOS_BP_TITLE_ROW,
	    "XNU / lafa (realme GT8 Pro, SM8850) boot progress -- HAKIOS-BP", HAKIOS_BP_WHITE);
	hakios_bp_barrier();

	hakios_bp_call = thread_call_allocate(hakios_bp_tick, NULL);
	if (hakios_bp_call == NULL) {
		printf("HAKIOS-BP: thread_call_allocate failed; the panel will not be repainted\n");
		return;
	}
	clock_interval_to_deadline(1, NSEC_PER_SEC, &deadline);
	thread_call_enter_delayed(hakios_bp_call, deadline);
}

void
hakios_bp_printf(const char *format, ...)
{
	va_list ap;
	char line[HAKIOS_BP_MAX_BYTES];
	uint64_t flags;

	if (format == NULL) {
		return;
	}
	va_start(ap, format);
	vsnprintf(line, sizeof(line), format, ap);
	va_end(ap);
	/* the same text goes to the kernel log ring, so the loader dump / ring_persist has it */
	printf("HAKIOS-BP: %s\n", line);
	if (hakios_bp_fb == NULL) {
		return;
	}
	flags = hakios_bp_daif();
	if (!hakios_bp_busy) {
		hakios_bp_busy = 1;
		hakios_bp_text(line);
		hakios_bp_putc('\n');
		hakios_bp_barrier();
		hakios_bp_busy = 0;
	}
	hakios_bp_daif_restore(flags);
}

void
hakios_bp_stage(const char *text)
{
	uint64_t flags;

	if (text == NULL) {
		text = "";
	}
	printf("HAKIOS-BP: %s\n", text);
	if (hakios_bp_fb == NULL) {
		return;
	}
	flags = hakios_bp_daif();
	if (!hakios_bp_busy) {
		hakios_bp_busy = 1;
		hakios_bp_copy(hakios_bp_stages[hakios_bp_stage_count % HAKIOS_BP_HISTORY],
		    text, HAKIOS_BP_STAGE_BYTES);
		hakios_bp_stage_count++;
		hakios_bp_draw_history();
		hakios_bp_busy = 0;
	}
	hakios_bp_daif_restore(flags);
}

static void
hakios_bp_draw_wrapped(uint32_t *row, const char *text, uint32_t color, uint32_t max_row)
{
	uint32_t columns = hakios_bp_width / HAKIOS_BP_CELL;
	uint32_t column, y;

	while (text != NULL && *text != 0 && *row <= max_row) {
		y = *row * HAKIOS_BP_LINE;
		hakios_bp_clear_row(*row);
		for (column = 0; column < columns && *text != 0; column++) {
			if (*text == '\n') {
				text++;
				break;
			}
			hakios_bp_glyph(*text++, column * HAKIOS_BP_CELL, y, color);
		}
		(*row)++;
	}
}

/*
 * Called from the very top of panic_trap_to_debugger(), before the ordinary panic path
 * prints anything: paint the message and the stages that led to it, then return so the
 * original panic continues unchanged (debugger/stackshot/KDP keep working).
 */
void
hakios_bp_panic(const char *format, va_list *args)
{
	va_list copy;
	uint64_t flags;
	uint32_t i, row, max_row, count, first;
	int n;

	if (hakios_bp_fb == NULL) {
		return;
	}
	flags = hakios_bp_daif();
	if (hakios_bp_panic_mode) {
		hakios_bp_busy = 1;
		hakios_bp_draw_text_row(HAKIOS_BP_HEARTBEAT_ROW,
		    "HAKIOS-BP: NESTED PANIC -- the first message is kept on screen", HAKIOS_BP_RED);
		hakios_bp_barrier();
		hakios_bp_busy = 0;
		hakios_bp_daif_restore(flags);
		return;
	}
	hakios_bp_panic_mode = 1;
	hakios_bp_busy = 1;
	hakios_bp_panic_text[0] = 0;
	if (format != NULL && args != NULL) {
		va_copy(copy, *args);
		n = vsnprintf(hakios_bp_panic_text, sizeof(hakios_bp_panic_text), format, copy);
		va_end(copy);
		if (n < 0) {
			hakios_bp_panic_text[0] = 0;
		}
	} else if (format != NULL) {
		snprintf(hakios_bp_panic_text, sizeof(hakios_bp_panic_text), "%s", format);
	}

	max_row = hakios_bp_height / HAKIOS_BP_LINE - 1;
	for (i = 0; i <= max_row; i++) {
		hakios_bp_clear_row(i);
	}
	/* three solid bars: nobody can mistake a panic for the normal black screen */
	hakios_bp_fill_row(0, HAKIOS_BP_RED);
	hakios_bp_fill_row(1, HAKIOS_BP_GREEN);
	hakios_bp_fill_row(2, HAKIOS_BP_BLUE);

	row = 4;
	hakios_bp_draw_text_row(row++, "XNU PANIC -- realme GT8 Pro / lafa (SM8850)", HAKIOS_BP_WHITE);
	hakios_bp_draw_text_row(row++, "last boot stages:", HAKIOS_BP_WHITE);
	count = hakios_bp_stage_count < HAKIOS_BP_HISTORY ? hakios_bp_stage_count : HAKIOS_BP_HISTORY;
	first = hakios_bp_stage_count - count;
	for (i = 0; i < count && row <= max_row; i++) {
		hakios_bp_draw_text_row(row++, hakios_bp_stages[(first + i) % HAKIOS_BP_HISTORY],
		    HAKIOS_BP_YELLOW);
	}
	row++;
	if (row <= max_row) {
		hakios_bp_draw_text_row(row++, "MESSAGE:", HAKIOS_BP_WHITE);
	}
	hakios_bp_draw_wrapped(&row, hakios_bp_panic_text, HAKIOS_BP_WHITE, max_row);
	if (max_row >= 2) {
		hakios_bp_draw_text_row(max_row - 1,
		    "HAKIOS-BP: this text stays on the panel; the panic path continues as usual",
		    HAKIOS_BP_RED);
	}
	hakios_bp_barrier();
	hakios_bp_busy = 0;
	hakios_bp_daif_restore(flags);
}
'''

# ------------------------------------------------------------------------------------------------
# bsd/kern/bsd_init.c -- and, for S7a, bsd/kern/kern_exec.c

INCLUDE_ANCHOR = "#include <pexpert/pexpert.h>\n"
INCLUDE_INSERT = """\
/* HAKIOS-BP: the in-kernel boot-progress console (bsd/kern/hakios_bootprogress.c) */
extern void hakios_bp_init(void);
extern void hakios_bp_stage(const char *text);
extern void hakios_bp_printf(const char *format, ...);
"""

VFSINIT_ANCHOR = """\t/* Initialize the file systems. */
\tbsd_init_kprintf("calling vfsinit\\n");
\tvfsinit();
"""
VFSINIT_INSERT = """\
\t/*
\t * HAKIOS-BP: the panel console comes up here -- kernel_map is live since
\t * vm_mem_bootstrap(), so the boot framebuffer can be mapped and the first stage
\t * painted.  Failure only prints.
\t */
\thakios_bp_init();
\thakios_bp_stage("S6 bsd_init");
"""

# Each site: label, anchor, text inserted right after the anchor (or before it), idempotency
# marker, insert-before flag.  The stages are numbered in execution order and are deliberately
# dense between mountroot and PID 1: boot18/boot19 went black after "S6b root mounted", so every
# call between there and load_init_program() gets its own line.
BSD_INIT_SITES = [
    ("S6a pre-mountroot", "\t/* Mount the root file system. */\n",
     "\t/* HAKIOS-BP: bsd_init's subsystems are up; mountroot is next */\n"
     "\thakios_bp_stage(\"S6a pre-mountroot\");\n",
     "S6a pre-mountroot", True),
    ("S6b root mounted", "\tIOSecureBSDRoot(rootdevice);\n",
     "\t/* HAKIOS-BP: the root filesystem mounted; the root-vnode/secure-root step is next */\n"
     "\thakios_bp_stage(\"S6b root mounted\");\n",
     "S6b root mounted", True),
    ("S6c pre-IOSecureBSDRoot", "\thakios_bp_stage(\"S6b root mounted\");\n",
     "\t/* HAKIOS-BP: the last line before IOSecureBSDRoot() */\n"
     "\thakios_bp_stage(\"S6c pre-IOSecureBSDRoot\");\n",
     "S6c pre-IOSecureBSDRoot", False),
    ("S6d IOSecureBSDRoot done", "\tIOSecureBSDRoot(rootdevice);\n",
     "\t/* HAKIOS-BP: IOSecureBSDRoot() returned */\n"
     "\thakios_bp_stage(\"S6d IOSecureBSDRoot done\");\n",
     "S6d IOSecureBSDRoot done", False),
    ("S6e root vnode", "\tlck_rw_unlock_exclusive(&rootvnode_rw_lock);\n",
     "\t/* HAKIOS-BP: the root vnode is installed */\n"
     "\thakios_bp_stage(\"S6e root vnode\");\n",
     "S6e root vnode", False),
    # ---- S6e1..S6e9: every major call between the root vnode and bsd_utaskbootstrap() ----
    # boot20 showed the panel going dark somewhere between "S6e root vnode" and
    # "S6f bsd_utaskbootstrap", so each call in that window gets its own line.
    ("S6e1 rootvnode cleared", "\tinit_rootvnode = NULLVP;  /* use rootvnode after this point */\n",
     "\t/* HAKIOS-BP: the root vnode has taken over from init_rootvnode */\n"
     "\thakios_bp_stage(\"S6e1 rootvnode cleared\");\n",
     "S6e1 rootvnode cleared", False),
    ("S6e2 rootauth", "#if CONFIG_NETBOOT\n\tif (netboot) {\n",
     "\t/* HAKIOS-BP: the sealed-root check (or its skip, ramdisk root) is done */\n"
     "\thakios_bp_stage(\"S6e2 rootauth done\");\n",
     "S6e2 rootauth done", True),
    ("S6e3 imageboot", "\t/* set initial time; all other resource data is  already zero'ed */\n",
     "\t/* HAKIOS-BP: the imageboot decision is done; time and devfs are next */\n"
     "\thakios_bp_stage(\"S6e3 pre-microtime\");\n",
     "S6e3 pre-microtime", True),
    ("S6e4 microtime",
     "\tmicrotime_with_abstime(&kernproc->p_start, &kernproc->p_stats->ps_start);\n",
     "\t/* HAKIOS-BP: the kernel process start time is set */\n"
     "\thakios_bp_stage(\"S6e4 microtime done\");\n",
     "S6e4 microtime done", False),
    ("S6e5 devfs", "\t\tdevfs_kernel_mount(mounthere);\n",
     "\t\t/* HAKIOS-BP: /dev is mounted */\n"
     "\t\thakios_bp_stage(\"S6e5 devfs mounted\");\n",
     "S6e5 devfs mounted", False),
    ("S6e6 version", "\t\thakios_version_init();         /* kern.hakios.version, and the version in the boot log */\n",
     "\t\t/* HAKIOS-BP: kern.hakios.version is in */\n"
     "\t\thakios_bp_stage(\"S6e6 version init\");\n",
     "S6e6 version init", False),
    ("S6e7 pre-devinit", "\t\thakios_input_init();           /* /dev/hakios-touch */\n",
     "\t\t/* HAKIOS-BP: the phone's device-init cluster (input/audio/ufs/net/... ) is next */\n"
     "\t\thakios_bp_stage(\"S6e7 pre-devinit\");\n",
     "S6e7 pre-devinit", True),
    ("S6e8 pre-siginit", "\t/* Initialize signal state for process 0. */\n",
     "\t/* HAKIOS-BP: devfs/device inits and the BaseSystem-dmg probe are behind us */\n"
     "\thakios_bp_stage(\"S6e8 pre-siginit\");\n",
     "S6e8 pre-siginit", True),
    ("S6e9 siginit", "\tsiginit(kernproc);\n",
     "\t/* HAKIOS-BP: signal state for process 0 is initialized */\n"
     "\thakios_bp_stage(\"S6e9 siginit done\");\n",
     "S6e9 siginit done", False),
    ("S6f bsd_utaskbootstrap", "\tbsd_utaskbootstrap();\n",
     "\t/* HAKIOS-BP: the last steps of bsd_init() */\n"
     "\thakios_bp_stage(\"S6f bsd_utaskbootstrap\");\n",
     "S6f bsd_utaskbootstrap", True),
    ("S6g bsd_init done", "\tbsd_init_kprintf(\"done\\n\");\n",
     "\t/* HAKIOS-BP: bsd_init() is about to return */\n"
     "\thakios_bp_stage(\"S6g bsd_init done\");\n",
     "S6g bsd_init done", True),
    ("S6h bsdinit_task", "\tux_handler_setup();\n",
     "\t/* HAKIOS-BP: bsdinit_task() is running now (bsd_init() returned) */\n"
     "\thakios_bp_stage(\"S6h bsdinit_task\");\n",
     "S6h bsdinit_task", False),
    ("S6i pre-pandora_gpu", "\tpandora_gpu_init();\n",
     "\t/* HAKIOS-BP: the Adreno bring-up starts after this line */\n"
     "\thakios_bp_stage(\"S6i pre-pandora_gpu\");\n",
     "S6i pre-pandora_gpu", True),
    ("S6j pandora_gpu done", "\tpandora_gpu_init();\n",
     "\t/* HAKIOS-BP: the Adreno bring-up call returned */\n"
     "\thakios_bp_stage(\"S6j pandora_gpu done\");\n",
     "S6j pandora_gpu done", False),
    ("S7 exec init", "\tload_init_program(p);\n",
     "\t/* HAKIOS-BP: the last line before PID 1 (launchd) gets the machine */\n"
     "\thakios_bp_stage(\"S7 exec init: /sbin/launchd\");\n"
     "\thakios_bp_printf(\"exec init: /sbin/launchd\");\n",
     "S7 exec init: /sbin/launchd", True),
]

# bsd/kern/kern_exec.c -- the init-nokill report helper (ci/patch-kernel-init-nokill.py)
EXEC_ANCHOR = ("\tchar lafa_line[220];\n"
               "\textern void loader_log_line(const char *line);   /* HAKIOS-LAFA-LIVEPROBE */\n")
EXEC_INSERT = """\

\t/* HAKIOS-BP: the same exec failure painted on the panel, before it goes to the log */
\t{
\t\textern void hakios_bp_printf(const char *format, ...);
\t\tunsigned int hakios_bp_ns = 0;
\t\tunsigned long long hakios_bp_code = 0;

\t\tif (reason != OS_REASON_NULL) {
\t\t\thakios_bp_ns = (unsigned int)reason->osr_namespace;
\t\t\thakios_bp_code = (unsigned long long)reason->osr_code;
\t\t}
\t\thakios_bp_printf("EXEC FAIL errno=%d ns=%u code=0x%llx [%s]", error,
\t\t    hakios_bp_ns, hakios_bp_code, where);
\t}
"""
EXEC_MARKER = "HAKIOS-BP: the same exec failure painted"

# bsd/kern/kern_exec.c -- inside load_init_program(), before any candidate is execve()d
LOADINIT_ANCHOR = ("\t(void) mach_vm_allocate_kernel(map, &scratch_addr, map_page_size, "
                   "VM_FLAGS_ANYWHERE, VM_KERN_MEMORY_NONE);\n")
LOADINIT_INSERT = """\
\t/* HAKIOS-BP: PID 1 reached load_init_program(); every candidate below is an execve() */
\t{
\t\textern void hakios_bp_stage(const char *text);

\t\thakios_bp_stage("S7a load_init_program");
\t}
"""
LOADINIT_MARKER = "S7a load_init_program"

# osfmk/kern/debug.c -- the top of panic_trap_to_debugger() (this tree's panic_common)
DEBUG_ANCHOR = """\
void
panic_trap_to_debugger(const char *panic_format_str, va_list *panic_args, unsigned int reason, void *ctx,
    uint64_t panic_options_mask, void *panic_data_ptr, unsigned long panic_caller)
{
#pragma clang diagnostic pop

"""
DEBUG_INSERT = """\
\t/*
\t * HAKIOS-BP: paint the panic text on the panel before anything else can clear it.
\t * Returns; the ordinary panic path (debugger, stackshot, KDP) then runs unchanged.
\t */
\t{
\t\textern void hakios_bp_panic(const char *format, va_list * args);

\t\thakios_bp_panic(panic_format_str, panic_args);
\t}

"""
DEBUG_MARKER = "HAKIOS-BP: paint the panic text"

# bsd/conf/files
CONF_ENTRY = "bsd/kern/hakios_bootprogress.c\t\t\tstandard\n"
CONF_COMMENT = "# HAKIOS-BP: the kernel's own boot-progress console (ci/patch-kernel-bootprogress.py)\n"


def apply_site(text, label, anchor, insert, marker, before, problems, applied):
    """Add one site, idempotently: a file that already has the marker is left alone."""
    if marker in text:
        applied.append(label + " (already)")
        return text
    count = text.count(anchor)
    if count != 1:
        problems.append("%s: anchor found %d times (expected 1)" % (label, count))
        return text
    applied.append(label)
    if before:
        return text.replace(anchor, insert + anchor, 1)
    return text.replace(anchor, anchor + insert, 1)


def main(root):
    root = pathlib.Path(root)
    bsd_init = root / "bsd/kern/bsd_init.c"
    kern_exec = root / "bsd/kern/kern_exec.c"
    debug_c = root / "osfmk/kern/debug.c"
    conf = root / "bsd/conf/files"
    new_file = root / NEW_FILE

    for path in (bsd_init, kern_exec, debug_c, conf):
        if not path.is_file():
            print("patch-bootprogress: MISS %s" % path)
            return 1

    problems = []
    applied = []

    # ---- 1. the new source file ---------------------------------------------------------------
    if new_file.is_file():
        body = new_file.read_text(encoding="utf-8", errors="surrogateescape")
        if MARK not in body or "hakios_bp_init" not in body:
            problems.append("%s exists but is not this console" % NEW_FILE)
    else:
        body = BP_C
        if "##FONT_TABLE##" in body:
            problems.append("the font table was not substituted into this script")
        new_file.parent.mkdir(parents=True, exist_ok=True)
        new_file.write_text(body, encoding="utf-8", errors="surrogateescape")
    if not problems:
        checks = [
            ("the HAKIOS-BP marker", MARK in body),
            ("the init entry point", "hakios_bp_init(void)" in body),
            ("the stage entry point", "hakios_bp_stage(const char *text)" in body),
            ("the printf entry point", "hakios_bp_printf(const char *format, ...)" in body),
            ("the panic entry point", "hakios_bp_panic(const char *format, va_list *args)" in body),
            ("the one-second repaint", "thread_call_enter_delayed(hakios_bp_call, deadline)" in body),
            ("the framebuffer map", "ml_io_map_unmappable((vm_offset_t)phys, size, VM_WIMG_WCOMB)" in body),
            ("the lafa panel fallback", "HAKIOS_BP_PANEL_PHYS    0xFC800000UL" in body),
            ("the 8x16 font table", "static const uint8_t hakios_bp_font[95][16]" in body),
        ]
        for label, ok in checks:
            if not ok:
                problems.append("hakios_bootprogress.c: %s is missing" % label)
        if body.count("/* ") < 95:
            problems.append("hakios_bootprogress.c: the font table has %d glyphs, expected 95"
                            % body.count("/* "))

    # ---- 2. bsd_init.c ------------------------------------------------------------------------
    text = bsd_init.read_text(encoding="utf-8", errors="surrogateescape")
    text = apply_site(text, "bsd_init.c includes", INCLUDE_ANCHOR, INCLUDE_INSERT,
                      "HAKIOS-BP: the in-kernel boot-progress console", False, problems, applied)
    text = apply_site(text, "S6 bsd_init (after vfsinit)", VFSINIT_ANCHOR, VFSINIT_INSERT,
                      'hakios_bp_stage("S6 bsd_init")', False, problems, applied)
    for label, anchor, insert, marker, before in BSD_INIT_SITES:
        text = apply_site(text, label, anchor, insert, 'hakios_bp_stage("%s")' % marker,
                          before, problems, applied)
    if not problems:
        bsd_init.write_text(text, encoding="utf-8", errors="surrogateescape")

    # ---- 3. kern_exec.c (init-nokill helper + load_init_program) ------------------------------
    text = kern_exec.read_text(encoding="utf-8", errors="surrogateescape")
    if "HAKIOS-INITNOKILL" not in text:
        problems.append("kern_exec.c: no HAKIOS-INITNOKILL helper (run the init-nokill step first)")
    else:
        text = apply_site(text, "EXEC FAIL", EXEC_ANCHOR, EXEC_INSERT, EXEC_MARKER,
                          False, problems, applied)
    text = apply_site(text, "S7a load_init_program", LOADINIT_ANCHOR, LOADINIT_INSERT,
                      LOADINIT_MARKER, False, problems, applied)
    if not problems:
        kern_exec.write_text(text, encoding="utf-8", errors="surrogateescape")

    # ---- 4. debug.c ---------------------------------------------------------------------------
    text = debug_c.read_text(encoding="utf-8", errors="surrogateescape")
    text = apply_site(text, "debug.c panic hook", DEBUG_ANCHOR, DEBUG_INSERT, DEBUG_MARKER,
                      False, problems, applied)
    if not problems:
        debug_c.write_text(text, encoding="utf-8", errors="surrogateescape")

    # ---- 5. bsd/conf/files --------------------------------------------------------------------
    text = conf.read_text(encoding="utf-8", errors="surrogateescape")
    if NEW_FILE not in text:
        if not text.endswith("\n"):
            text += "\n"
        text += CONF_COMMENT + CONF_ENTRY
        conf.write_text(text, encoding="utf-8", errors="surrogateescape")
        applied.append("bsd/conf/files += " + NEW_FILE)

    # ---- 6. final consistency checks ----------------------------------------------------------
    if problems:
        print("patch-bootprogress: MISS: " + "; ".join(problems))
        return 1

    stages = ["S6 bsd_init", "S6a pre-mountroot", "S6b root mounted",
              "S6c pre-IOSecureBSDRoot", "S6d IOSecureBSDRoot done", "S6e root vnode",
              "S6e1 rootvnode cleared", "S6e2 rootauth done", "S6e3 pre-microtime",
              "S6e4 microtime done", "S6e5 devfs mounted", "S6e6 version init",
              "S6e7 pre-devinit", "S6e8 pre-siginit", "S6e9 siginit done",
              "S6f bsd_utaskbootstrap", "S6g bsd_init done", "S6h bsdinit_task",
              "S6i pre-pandora_gpu", "S6j pandora_gpu done",
              "S7 exec init: /sbin/launchd", "S7a load_init_program"]
    btext = bsd_init.read_text(errors="surrogateescape")
    etext = kern_exec.read_text(errors="surrogateescape")
    dtext = debug_c.read_text(errors="surrogateescape")
    checks = [
        ("bsd_init.c init call", "hakios_bp_init();" in btext),
        ("kern_exec.c EXEC FAIL", "EXEC FAIL errno=%d ns=%u code=0x%llx [%s]" in etext),
        ("debug.c panic hook", "hakios_bp_panic(panic_format_str, panic_args);" in dtext),
        ("bsd/conf/files entry", NEW_FILE in conf.read_text(errors="surrogateescape")),
    ]
    for stage in stages:
        checks.append(("stage %s" % stage,
                       ('hakios_bp_stage("%s")' % stage) in btext or
                       ('hakios_bp_stage("%s")' % stage) in etext))
    for label, ok in checks:
        if not ok:
            problems.append("check failed: %s" % label)
    if problems:
        print("patch-bootprogress: MISS: " + "; ".join(problems))
        return 1

    print("patch-bootprogress: %s: 8x16 font, PE_state.video geometry with the lafa panel fallback, "
          "1 s repaint, panic dump" % NEW_FILE)
    print("patch-bootprogress: %d site(s): %s" % (len(applied), ", ".join(applied)))
    print("patch-bootprogress: stages S6/S6a/S6b/S6c/S6d/S6e/S6e1..S6e9/S6f/S6g in bsd_init, "
          "S6h/S6i/S6j in bsdinit_task, S7 before load_init_program, S7a inside it")
    print("patch-bootprogress: kern_exec.c: EXEC FAIL on the panel; debug.c: panic text on the panel")
    print("patch-bootprogress: bsd/conf/files: the new source is in the build")
    return 0


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        raise SystemExit(2)
    raise SystemExit(main(sys.argv[1]))
