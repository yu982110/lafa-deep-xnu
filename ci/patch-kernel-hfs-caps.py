#!/usr/bin/env python3
"""HAKIOS-HFS-CAPS: let Foundation's atomic writes reach the kernel on the HFS data volume.

usermanagerd still failed (good35) with

    Failed to atomically write /private/var//keybags/usersession.kb:
      Failed to atomically swap writing file: Operation not supported (45)

because Foundation checks the volume's capabilities word before it calls renamex_np.  HFS
advertises VOL_CAP_INT_RENAME_EXCL but not VOL_CAP_INT_RENAME_SWAP, so Foundation gives up
with ENOTSUP without the kernel ever seeing the rename (no HAKIOS-RNSWAP line).  HFS does
support exchanging two files (hfs_vnop_exchange, what exchangedata uses), and
patch-kernel-hfs-rename-swap.py already turns RENAME_SWAP into VNOP_EXCHANGE, so advertising
the capability is what makes the path reachable.

Also the write barrier: F_BARRIERFSYNC asks hfs_fsync(..., HFS_FSYNC_BARRIER) and the loader
block device has no barrier, which answered ENOTTY.  The data is flushed and read back by the
loader anyway, so the barrier write falls back to a full fsync.

Edits:
  <hfs>/hfs_readwrite.c  F_BARRIERFSYNC: HFS_FSYNC_BARRIER -> HFS_FSYNC_FULL
  <hfs>/hfs_vfsops.c     capabilities + valid: VOL_CAP_INT_RENAME_SWAP

Idempotent.

    python3 ci/patch-kernel-hfs-caps.py <xnu tree>
"""
import pathlib
import sys

MARK = "HAKIOS-HFS-CAPS"


def find(root: pathlib.Path, name: str):
    hits = [p for p in root.rglob(name) if p.is_file()]
    return hits[0] if hits else None


def patch_barrier(root: pathlib.Path) -> bool:
    f = find(root, "hfs_readwrite.c")
    if f is None:
        print("patch-hfs-caps: MISS hfs_readwrite.c")
        return False
    t = f.read_text(encoding="utf-8", errors="replace")
    if MARK + "-BARRIER" in t:
        print("patch-hfs-caps: hfs_readwrite.c already patched")
        return True
    old = "\t\terror = hfs_fsync(vp, MNT_WAIT, HFS_FSYNC_BARRIER, p);\n"
    if old not in t:
        print("patch-hfs-caps: MISS F_BARRIERFSYNC fsync call")
        return False
    new = (
        "\t\t/* %s-BARRIER: the loader block device has no barrier ioctl; the write is\n"
        "\t\t * flushed and read back there, so a full fsync is enough. */\n"
        "\t\terror = hfs_fsync(vp, MNT_WAIT, HFS_FSYNC_FULL, p);\n" % MARK
    )
    t = t.replace(old, new, 1)
    f.write_text(t, encoding="utf-8")
    print("patch-hfs-caps: F_BARRIERFSYNC falls back to a full fsync")
    return True


def patch_caps(root: pathlib.Path) -> bool:
    f = find(root, "hfs_vfsops.c")
    if f is None:
        print("patch-hfs-caps: MISS hfs_vfsops.c")
        return False
    t = f.read_text(encoding="utf-8", errors="replace")
    if MARK + "-CAPS" in t:
        print("patch-hfs-caps: hfs_vfsops.c already patched")
        return True
    old = "\t\t\tVOL_CAP_INT_VOL_RENAME |\n"
    if t.count(old) < 2:
        print("patch-hfs-caps: MISS VOL_CAP_INT_VOL_RENAME anchors (found %d)" % t.count(old))
        return False
    new = (
        "\t\t\tVOL_CAP_INT_VOL_RENAME |\n"
        "\t\t\t/* %s-CAPS: HFS exchanges two files (hfs_vnop_exchange), and\n"
        "\t\t\t * patch-kernel-hfs-rename-swap.py routes RENAME_SWAP there; advertise it so\n"
        "\t\t\t * Foundation's atomic writes call it instead of refusing with ENOTSUP. */\n"
        "\t\t\tVOL_CAP_INT_RENAME_SWAP |\n" % MARK
    )
    t = t.replace(old, new, 2)
    f.write_text(t, encoding="utf-8")
    print("patch-hfs-caps: VOL_CAP_INT_RENAME_SWAP advertised (capabilities + valid)")
    return True


def main() -> int:
    root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "xnu")
    ok = patch_barrier(root) and patch_caps(root)
    print("patch-hfs-caps: installed" if ok else "patch-hfs-caps: NOT installed")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
