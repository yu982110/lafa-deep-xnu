#!/usr/bin/env python3
"""HAKIOS-HFS-SWAP2: the RENAME_SWAP fallback belongs after BOTH rename paths.

kpi_vfs.c takes VNOP_COMPOUND_RENAME when vnode_compound_rename_available(), and only in
the experimental path falls back to VNOP_RENAMEX/VNOP_RENAME.  The fallback in
patch-kernel-hfs-rename-swap.py sits inside the VNOP_RENAMEX branch, so on this kernel the
RENAME_SWAP that Foundation's atomic writes issue took the batched path, answered ENOTSUP,
and never reached the fallback:

    Failed to atomically write /private/var//keybags/usersession.kb:
      Failed to atomically swap writing file: Operation not supported (45)

This puts the same fallback after the batched/else block, where both paths meet:
if the rename asked to swap two existing regular files on one volume and the filesystem
answered ENOTSUP, do what exchangedata does (HFS implements it) and exchange them.

Idempotent.

    python3 ci/patch-kernel-hfs-swap2.py <xnu tree>
"""
import pathlib
import sys

MARK = "HAKIOS-HFS-SWAP2"

ANCHOR = (
    "\t\t} else {\n"
    "\t\t\t_err = VNOP_RENAME(fdvp, *fvpp, fcnp, tdvp, *tvpp, tcnp, ctx);\n"
    "\t\t}\n"
    "\t}\n"
)

BLOCK = (
    "\n"
    "\t/* @MARK@: both rename paths above end here; HFS has no RENAME_SWAP, and the\n"
    "\t * atomic writes of Foundation (usermanagerd's keybag session files) ask for one.\n"
    "\t * Swapping two existing regular files on one volume is exchangedata's job, which\n"
    "\t * HFS implements, so do that instead of answering ENOTSUP. */\n"
    "\tif (_err == ENOTSUP && (flags & VFS_RENAME_SWAP) && *tvpp != NULLVP &&\n"
    "\t    vnode_isreg(*fvpp) && vnode_isreg(*tvpp) &&\n"
    "\t    vnode_mount(*fvpp) == vnode_mount(*tvpp)) {\n"
    "\t\t_err = VNOP_EXCHANGE(*fvpp, *tvpp, 0, ctx);\n"
    "\t\tprintf(\"HAKIOS-RNSWAP2: exchange err=%d flags=0x%x\\n\", _err, flags);\n"
    "\t}\n"
).replace("@MARK@", MARK)


def main() -> int:
    root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "xnu")
    hits = [p for p in root.rglob("kpi_vfs.c") if p.is_file()]
    if not hits:
        print("patch-hfs-swap2: MISS kpi_vfs.c")
        return 1
    f = hits[0]
    t = f.read_text(encoding="utf-8", errors="replace")
    if MARK in t:
        print("patch-hfs-swap2: already applied")
        return 0
    if t.count(ANCHOR) != 1:
        print("patch-hfs-swap2: MISS anchor (found %d)" % t.count(ANCHOR))
        return 1
    t = t.replace(ANCHOR, ANCHOR + BLOCK, 1)
    f.write_text(t, encoding="utf-8")
    print("patch-hfs-swap2: RENAME_SWAP fallback now runs after the compound-rename path too")
    return 0


if __name__ == "__main__":
    sys.exit(main())
