#!/usr/bin/env python3
"""HAKIOS-BOOT22: name the statement inside the DEVFS block that blanks the panel.

boot21 showed the BootProgress console stop between `S6e4 pre-devfs` and
`S6e5 devfs done`: the panel is switched off during the DEVFS block of
bsd_init() (devfs_kernel_mount plus this port's own /dev devices).  This patch
puts a stage after each statement of that block, so the last stage on the panel
names the call.

Applied after `ci/patch-kernel-boot21.py` (it provides the earlier stages) and
after `ci/patch-kernel-bootprogress.py` (extern + renderer).  Idempotent; a
missing anchor exits 1 so the build cannot silently lose the stages.

    python3 ci/patch-kernel-boot22.py hakios/xnu-src/xnu-8796.121.2
"""
import sys
from pathlib import Path

MARK = "HAKIOS-BP STAGE22"

SITES = [
    ("\t\tdevfs_kernel_mount(mounthere);\n",
     "\t\thakios_bp_stage(\"S6e4a devfs mounted\");\n"),
    ("\t\thakios_version_init();         /* kern.hakios.version, and the version in the boot log */\n",
     "\t\thakios_bp_stage(\"S6e4b version init done\");\n"),
    ("\t\thakios_input_init();           /* /dev/hakios-touch */\n",
     "\t\thakios_bp_stage(\"S6e4c input init done\");\n"),
    ("\t\thakios_audio_init();           /* /dev/hakios-audio */\n",
     "\t\thakios_bp_stage(\"S6e4d audio init done\");\n"),
    ("\t\thakios_virtio_blk_init();      /* /dev/rvblk0, a disk image of the host (QEMU) */\n",
     "\t\thakios_bp_stage(\"S6e4e virtio_blk init done\");\n"),
    ("\t\thakios_sparse_init();          /* /dev/rsp0, part of an image too big to hold */\n",
     "\t\thakios_bp_stage(\"S6e4f sparse init done\");\n"),
    ("\t\thakios_apfs_check_init();\n",
     "\t\thakios_bp_stage(\"S6e4g apfs_check init done\");\n"),
]


def main() -> int:
    root = Path(sys.argv[1] if len(sys.argv) > 1 else "xnu")
    src = None
    for cand in root.rglob("bsd/kern/bsd_init.c"):
        src = cand
        break
    if src is None:
        print("patch-boot22: MISS bsd/kern/bsd_init.c", file=sys.stderr)
        return 1
    text = src.read_text(encoding="utf-8")
    if MARK in text:
        print("patch-boot22: already applied")
        return 0
    if "S6e4 pre-devfs" not in text:
        print("patch-boot22: MISS S6e4 stage (patch-kernel-boot21.py first)", file=sys.stderr)
        return 1

    planned = []
    for anchor, ins in SITES:
        n = text.count(anchor)
        if n != 1:
            print(f"patch-boot22: MISS anchor x{n}: {anchor.strip()!r}", file=sys.stderr)
            return 1
        planned.append((anchor, ins))

    for anchor, ins in planned:
        text = text.replace(anchor, anchor + ins, 1)
    text = text.replace("hakios_bp_stage(\"S6e4a devfs mounted\");\n",
                        f"/* {MARK}: one stage per statement of the DEVFS block */\n"
                        "\t\thakios_bp_stage(\"S6e4a devfs mounted\");\n", 1)
    src.write_text(text, encoding="utf-8")
    print("patch-boot22: inserted 7 finer stages inside the DEVFS block (S6e4a..S6e4g)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
