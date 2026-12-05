#!/usr/bin/env python3
"""patch-kernel-fb-gpu-coherent.py -- the CPU-side copy must not read stale lines of a GPU surface.

Port of data-a-live patch 0188 (pandora-fb-gpu-coherent).  With a Metal client the GPU writes
IOSurfaces non-cacheably (bsd/dev/pandora_gpu.c: imported buffers are mapped non-cacheable and the
client's submission cleans/invalidates them from the CPU caches), while AppleCLCD::present() here
copies the surface with the CPU.  If the present copy reads the surface out of the CPU's cache it
can copy stale pixels -- the first frame after backboardd starts drawing is exactly the case that
matters, since the GPU just wrote it.

So when boot-arg pandora_gpu_metal=1 is on, each source row of the rect being presented is cleaned
and invalidated (flush_dcache(..., FALSE) = clean+invalidate) before it is scaled or copied.

This has to run after patch-kernel-display.py (it patches the SweetFramebuffer.cpp that patch
writes).  Idempotent; every anchor must occur exactly once, otherwise MISS and exit 1.

    python3 ci/patch-kernel-fb-gpu-coherent.py <xnu tree>
"""
import pathlib
import sys

MARK = "HAKIOS-FB-GPU-COHERENT"

INCLUDE_ANCHOR = "#include <sys/systm.h>          /* bzero(), strncmp() */\n"
HELPER = r'''
extern "C" void flush_dcache(vm_offset_t addr, unsigned count, int phys);

/* %s: does the kernel run with a Metal GPU client (boot-arg pandora_gpu_metal=1)?  The GPU writes
 * IOSurfaces non-cacheably then, so present() must clean+invalidate each source row before it
 * reads it -- otherwise the copy can take stale lines out of the CPU cache. */
static bool
sweetfb_gpu_frames(void)
{
	static int on = -1;

	if (on < 0) {
		on = 0;
		PE_parse_boot_argn("pandora_gpu_metal", &on, sizeof(on));
	}
	return on != 0;
}
''' % MARK

SRC_ANCHOR = "\t\t\tuint32_t srcStridePx = s->bytesPerRow / 4;\n"
FLUSH = r'''			/* %s: the GPU wrote this surface non-cacheably; clean+invalidate the rows this
			 * present reads before the CPU copies (or scales) them. */
			if (sweetfb_gpu_frames()) {
				const uint8_t *fsrc = (const uint8_t *)(uintptr_t)(src + s->offset +
				    (uint64_t)sy * s->bytesPerRow + (uint64_t)sx * 4);
				for (int32_t fy = 0; fy < h; fy++) {
					flush_dcache((vm_offset_t)(fsrc + (uint64_t)fy * s->bytesPerRow),
					    (unsigned)(w * 4), FALSE);
				}
			}
''' % MARK


def main(where):
    root = pathlib.Path(where)
    f = next(root.rglob("SweetFramebuffer.cpp"), None)
    if f is None:
        print("patch-kernel-fb-gpu-coherent: MISS SweetFramebuffer.cpp (run patch-kernel-display.py first)")
        return 1
    t = f.read_text(encoding="utf-8", errors="surrogateescape")
    if MARK in t:
        print("patch-kernel-fb-gpu-coherent: already applied (%s)" % f)
        return 0
    if t.count(INCLUDE_ANCHOR) != 1:
        print("patch-kernel-fb-gpu-coherent: MISS include anchor (%d hits)" % t.count(INCLUDE_ANCHOR))
        return 1
    if t.count(SRC_ANCHOR) != 1:
        print("patch-kernel-fb-gpu-coherent: MISS srcStridePx anchor (%d hits)" % t.count(SRC_ANCHOR))
        return 1
    t = t.replace(INCLUDE_ANCHOR, INCLUDE_ANCHOR + HELPER, 1)
    t = t.replace(SRC_ANCHOR, SRC_ANCHOR + FLUSH, 1)
    f.write_text(t, encoding="utf-8", errors="surrogateescape")
    print("patch-kernel-fb-gpu-coherent: present() cleans/invalidates GPU-written surface rows (%s)" % f)
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(__doc__)
        raise SystemExit(2)
    raise SystemExit(main(sys.argv[1]))
