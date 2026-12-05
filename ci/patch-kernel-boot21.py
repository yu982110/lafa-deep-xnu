#!/usr/bin/env python3
"""HAKIOS-BOOT21: finer boot-progress stages between S6e (root vnode) and S6f.

boot20 showed the BootProgress console stop at `S6e root vnode`: the black
screen comes from something between the root vnode being installed and
`bsd_utaskbootstrap()`.  The repaint timer keeps redrawing, so the panel is
being switched off, not painted over.

This patch only *observes*: it inserts `hakios_bp_stage()` calls (rendered by
ci/patch-kernel-bootprogress.py's console, which must be applied first) between
the statements of that region, so the last stage on the panel names the
statement that turns the screen off.

Applied after `ci/patch-kernel-bootprogress.py` (it declares the extern and
provides hakios_bp_stage()).  Idempotent; any missing anchor exits 1 so a
drifted tree cannot ship a build that silently loses the stages.

    python3 ci/patch-kernel-boot21.py hakios/xnu-src/xnu-8796.121.2
"""
import sys
from pathlib import Path

MARK = "HAKIOS-BP STAGE21"

# (anchor, insert_before, text)
SITES = [
    # after the root vnode is installed (the S6e hook lives there too)
    ("\tinit_rootvnode = NULLVP;  /* use rootvnode after this point */\n",
     False, "\thakios_bp_stage(\"S6e1 rootvnode installed\");\n"),
    # the root-auth ioctl (FSIOC_KERNEL_ROOTAUTH) happens in this block
    ("\tif (!bsd_rooted_ramdisk()) {\n",
     True, "\thakios_bp_stage(\"S6e2 pre-rootauth\");\n"),
    # after rootauth + netboot + imageboot, before the time stamp
    ("\t/* set initial time; all other resource data is  already zero'ed */\n",
     True, "\thakios_bp_stage(\"S6e3 post-rootauth\");\n"),
    # devfs mount
    ("\t\tbsd_init_kprintf(\"calling devfs_kernel_mount\\n\");\n",
     True, "\t\thakios_bp_stage(\"S6e4 pre-devfs\");\n"),
    ("\t\thakios_apfs_check_init();\n#endif\n\t}\n#endif /* DEVFS */\n",
     False, "\thakios_bp_stage(\"S6e5 devfs done\");\n"),
    # signal init
    ("\t/* Initialize signal state for process 0. */\n",
     True, "\thakios_bp_stage(\"S6e6 pre-siginit\");\n"),
    ("\tsiginit(kernproc);\n",
     False, "\thakios_bp_stage(\"S6e7 siginit done\");\n"),
]


def main() -> int:
    root = Path(sys.argv[1] if len(sys.argv) > 1 else "xnu")
    src = None
    for cand in root.rglob("bsd/kern/bsd_init.c"):
        src = cand
        break
    if src is None:
        print("patch-boot21: MISS bsd/kern/bsd_init.c", file=sys.stderr)
        return 1
    text = src.read_text(encoding="utf-8")
    if MARK in text:
        print("patch-boot21: already applied")
        return 0
    if "hakios_bp_stage" not in text:
        print("patch-boot21: MISS hakios_bp_stage (patch-kernel-bootprogress.py first)",
              file=sys.stderr)
        return 1

    planned = []
    for anchor, before, ins in SITES:
        n = text.count(anchor)
        if n != 1:
            print(f"patch-boot21: MISS anchor x{n}: {anchor.strip()!r}", file=sys.stderr)
            return 1
        planned.append((anchor, before, ins))

    for anchor, before, ins in planned:
        if before:
            text = text.replace(anchor, ins + anchor, 1)
        else:
            text = text.replace(anchor, anchor + ins, 1)

    # one marker note for idempotency
    text = text.replace("hakios_bp_stage(\"S6e1 rootvnode installed\");\n",
                        f"/* {MARK}: finer stages S6e1..S6e7 */\n"
                        "\thakios_bp_stage(\"S6e1 rootvnode installed\");\n", 1)
    src.write_text(text, encoding="utf-8")
    print("patch-boot21: inserted 7 finer stages (S6e1..S6e7)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
