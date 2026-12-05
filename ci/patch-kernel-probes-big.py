#!/usr/bin/env python3
"""Big, photo-visible execution probes for the XNU arm64 start path.

The small probes of patch-kernel-probes.py paint one 64-pixel line, which a
phone camera cannot resolve.  This patch paints a 256x64 solid block instead,
one colour per milestone, at rows below the loader's own text:

    P0 blue   y=1000..1063   start_first_cpu  (the very first kernel instruction)
    P1 green  y=1100..1163   common_start
    P2 red    y=1200..1263   arm_init_tramp (just before the MMU is enabled)

Because the blocks are painted with the MMU still off, they survive; a block
that does not appear means the kernel never reached that milestone.

Idempotent: a tree that already has the marker is left alone.

    python3 ci/patch-kernel-probes-big.py <xnu tree>
"""
import sys
from pathlib import Path

FRAMEBUFFER = 0xFC800000
STRIDE = 5760            # 1440 px * 4 bytes, the lafa panel
WIDTH_PX = 256
HEIGHT = 64

PROBES = [
    ("LEXT(start_first_cpu)\n", 0, 0x0000FF, 1000),
    ("common_start:\n", 1, 0x00FF00, 1100),
    ("arm_init_tramp:\n", 2, 0xFF0000, 1200),
]


def paint(idx: int, color: int, row: int) -> str:
    base = FRAMEBUFFER + row * STRIDE
    return f"""	/* HAKIOS BIGPROBE {idx}: row {row}, {WIDTH_PX}x{HEIGHT} colour 0x{color:06X} */
	movz	x10, #0x{base >> 16:04X}, lsl #16
	movk	x10, #0x{base & 0xFFFF:04X}
	mov	x11, #{HEIGHT}
	movz	w12, #0x{color & 0xFFFF:04X}
	movk	w12, #0x{(color >> 16) & 0xFFFF:04X}, lsl #16
1:	mov	x13, x10
	mov	x14, #{WIDTH_PX}
2:	str	w12, [x13], #4
	subs	x14, x14, #1
	b.ne	2b
	movz	x15, #{STRIDE}
	add	x10, x10, x15
	subs	x11, x11, #1
	b.ne	1b
"""


def main() -> int:
    root = Path(sys.argv[1] if len(sys.argv) > 1 else "xnu")
    src = None
    for cand in root.rglob("osfmk/arm64/start.s"):
        src = cand
        break
    if src is None:
        print("patch-bigprobe: MISS osfmk/arm64/start.s", file=sys.stderr)
        return 1
    text = src.read_text(encoding="utf-8")
    if "HAKIOS BIGPROBE" in text:
        print("patch-bigprobe: already patched")
        return 0
    for anchor, idx, color, row in PROBES:
        if anchor not in text:
            print(f"patch-bigprobe: anchor not found: {anchor.strip()!r}", file=sys.stderr)
            return 1
    for anchor, idx, color, row in PROBES:
        # the probe goes AFTER the label: a `b label` lands on the label and then
        # runs the probe, while a probe placed before the label would be skipped.
        text = text.replace(anchor, anchor + paint(idx, color, row), 1)
    src.write_text(text, encoding="utf-8")
    print("patch-bigprobe: three 256x64 blocks inserted at rows 1000/1100/1200")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
