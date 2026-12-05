#!/usr/bin/env python3
"""HAKIOS-RENAME-PROBE: print which rename/exchange entry point Foundation reaches.

usermanagerd fails to write its keybag with

    Failed to atomically swap writing file: Operation not supported (45)

and no kernel fallback fires (no HAKIOS-RNSWAP/RNSWAP2 in the log), so the answer is not in
the filesystem layer yet: either userspace refuses before the syscall (a volume-capability
check), or it uses a different entry point than renamex_np.  This prints each entry point, so
one boot says which.  Probe only: it changes no behaviour.

  bsd/vfs/vfs_syscalls.c  renameatx_np(): print flags + both names
  bsd/vfs/vfs_syscalls.c  exchangedata(): print flags + both names

Idempotent.

    python3 ci/patch-kernel-rename-probe.py <xnu tree>
"""
import pathlib
import sys

MARK = "HAKIOS-RENAME-PROBE"


def find(root: pathlib.Path, name: str):
    hits = [p for p in root.rglob(name) if p.is_file()]
    return hits[0] if hits else None


def patch(root: pathlib.Path) -> bool:
    f = find(root, "vfs_syscalls.c")
    if f is None:
        print("patch-rename-probe: MISS vfs_syscalls.c")
        return False
    t = f.read_text(encoding="utf-8", errors="replace")
    if MARK in t:
        print("patch-rename-probe: already applied")
        return True

    # renameatx_np entry
    old_r = (
        "renameatx_np(__unused proc_t p, struct renameatx_np_args *uap, __unused int32_t *retval)\n"
        "{\n"
    )
    new_r = old_r + (
        "\t/* @MARK@: which syscall does Foundation's atomic write use, and with what flags */\n"
        "\tprintf(\"HAKIOS-RX-SYS: renameatx_np flags=0x%x fromfd=%d tofd=%d\\n\",\n"
        "\t    uap->flags, uap->fromfd, uap->tofd);\n"
    ).replace("@MARK@", MARK)
    if old_r not in t:
        print("patch-rename-probe: MISS renameatx_np")
        return False
    t = t.replace(old_r, new_r, 1)

    # exchangedata entry
    old_e = (
        "exchangedata(__unused proc_t p, struct exchangedata_args *uap, __unused int32_t *retval)\n"
        "{\n"
    )
    if old_e in t:
        new_e = old_e + (
            "\tprintf(\"HAKIOS-EX-SYS: exchangedata called (options=0x%x)\\n\", uap->options);\n"
        )
        t = t.replace(old_e, new_e, 1)
        print("patch-rename-probe: exchangedata entry instrumented")
    else:
        print("patch-rename-probe: (no exchangedata syscall entry found, skipped)")

    f.write_text(t, encoding="utf-8")
    print("patch-rename-probe: renameatx_np entry instrumented")
    return True


def main() -> int:
    root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "xnu")
    ok = patch(root)
    print("patch-rename-probe: installed" if ok else "patch-rename-probe: NOT installed")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
