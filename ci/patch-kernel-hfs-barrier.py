#!/usr/bin/env python3
"""HAKIOS-HFS-BARRIER: let a file on the HFS data volume be written the way usermanagerd needs.

What the phone prints once usermanagerd runs (good34):

    Failed to set write barrier when writing /private/var//keybags/usersession.kb:
      fcntl(fd, F_BARRIERFSYNC) failed: Inappropriate ioctl for device (25)
    Failed to atomically write /private/var//keybags/usersession.kb:
      Failed to atomically swap writing file: Operation not supported (45)

and then usermanagerd never gets to create the user session, so libinfo's
com.apple.system.libinfo.muser is never answered and containermanagerd fails with
"Could not generate posix user details for uid=0" / error=91 (DURING_STARTUP).

Two kernel-level facts make it fail, both about the data volume being HFS on a block device
whose driver (the loader's) advertises no barrier:

  1. F_BARRIERFSYNC becomes VNOP_IOCTL(F_BARRIERFSYNC); HFS/the device answers ENOTTY (25).
     The fsync itself is what matters for us (the loader writes are already flushed and read
     back), so an unsupported barrier is treated as a completed fsync here.
  2. atomic writes use renamex_np(RENAME_SWAP); with no destination (first boot, usersession.kb
     does not exist yet) that is a plain rename, so a missing target falls back to a normal
     rename instead of ENOTSUP.

Edits:
  bsd/kern/kern_descrip.c   F_BARRIERFSYNC/F_FULLFSYNC: ENOTTY/EINVAL/ENOTSUP -> success (once logged)
  bsd/vfs/kpi_vfs.c         RENAME_SWAP with no target: retry as a plain rename (HAKIOS-RNSWAP-NOTGT)

Idempotent.

    python3 ci/patch-kernel-hfs-barrier.py <xnu tree>
"""
import pathlib
import sys

MARK = "HAKIOS-HFS-BARRIER"


def find(root: pathlib.Path, name: str):
    hits = [p for p in root.rglob(name) if p.is_file()]
    return hits[0] if hits else None


def patch_descrip(root: pathlib.Path) -> bool:
    f = find(root, "kern_descrip.c")
    if f is None:
        print("patch-hfs-barrier: MISS kern_descrip.c")
        return False
    t = f.read_text(encoding="utf-8", errors="replace")
    if MARK + "-FSYNC" in t:
        print("patch-hfs-barrier: kern_descrip.c already patched")
        return True
    anchor = "\t\t\terror = VNOP_IOCTL(vp, cmd, (caddr_t)NULL, 0, &context);\n\n\t\t\t(void)vnode_put(vp);\n"
    if anchor not in t:
        print("patch-hfs-barrier: MISS VNOP_IOCTL anchor in kern_descrip.c")
        return False
    add = (
        "\t\t\terror = VNOP_IOCTL(vp, cmd, (caddr_t)NULL, 0, &context);\n"
        "\t\t\t/* @MARK@-FSYNC: the data volume's block driver (the loader's) has no barrier ioctl,\n"
        "\t\t\t * and the write itself is already flushed and read back there; treat an unsupported\n"
        "\t\t\t * barrier as a completed fsync so usermanagerd can write its session keybag. */\n"
        "\t\t\tif (error != 0 && (cmd == F_BARRIERFSYNC || cmd == F_FULLFSYNC) &&\n"
        "\t\t\t    (error == ENOTTY || error == EINVAL || error == ENOTSUP)) {\n"
        "\t\t\t\tprintf(\"@MARK@: fcntl %d unsupported by the volume, treated as fsync (errno %d)\\n\",\n"
        "\t\t\t\t    cmd, error);\n"
        "\t\t\t\terror = 0;\n"
        "\t\t\t}\n\n\t\t\t(void)vnode_put(vp);\n"
    ).replace("@MARK@", MARK)
    t = t.replace(anchor, add, 1)
    f.write_text(t, encoding="utf-8")
    print("patch-hfs-barrier: kern_descrip.c barrier fcntl falls back to fsync")
    return True


def patch_rename(root: pathlib.Path) -> bool:
    f = find(root, "kpi_vfs.c")
    if f is None:
        print("patch-hfs-barrier: MISS kpi_vfs.c")
        return False
    t = f.read_text(encoding="utf-8", errors="replace")
    if MARK + "-NOTGT" in t:
        print("patch-hfs-barrier: kpi_vfs.c already patched")
        return True
    anchor = "\t\t\tif (_err == ENOTSUP && (flags & VFS_RENAME_SWAP)) {\n"
    if anchor not in t:
        print("patch-hfs-barrier: MISS RENAME_SWAP block (apply patch-kernel-hfs-rename-swap.py first)")
        return False
    add = (
        "\t\t\t/* @MARK@-NOTGT: swapping with a name that does not exist yet is a plain rename\n"
        "\t\t\t * (first boot: the atomic writer's destination is new). */\n"
        "\t\t\tif (_err == ENOTSUP && (flags & VFS_RENAME_SWAP) && *tvpp == NULLVP) {\n"
        "\t\t\t\t_err = VNOP_RENAME(fdvp, *fvpp, fcnp, tdvp, NULLVP, tcnp, ctx);\n"
        "\t\t\t\tprintf(\"HAKIOS-RNSWAP-NOTGT: plain rename err=%d\\n\", _err);\n"
        "\t\t\t}\n"
    ).replace("@MARK@", MARK)
    t = t.replace(anchor, add + anchor, 1)
    f.write_text(t, encoding="utf-8")
    print("patch-hfs-barrier: kpi_vfs.c RENAME_SWAP without target becomes rename")
    return True


def main() -> int:
    root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "xnu")
    ok = patch_descrip(root) and patch_rename(root)
    print("patch-hfs-barrier: installed" if ok else "patch-hfs-barrier: NOT installed")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
