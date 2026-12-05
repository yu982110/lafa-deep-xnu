#!/usr/bin/env python3
"""HAKIOS-4K-BOOTSTRAP: size the bootstrap page tables for a native 4 KiB kernel.

The board is not ARM_LARGE_MEMORY, so 8796 gives the bootstrap page tables
BOOTSTRAP_TABLE_SIZE = 8 pages.  With 4 KiB pages a 6.5 GiB window needs one L2 table per
1 GiB region (two roots plus up to seven L2 pages), and the physical and virtual bases may
each straddle an extra 1 GiB boundary -- 8 pages can run out, and when it does the next
create_l1_table_entry() writes a page table over whatever follows bootstrap_pagetables.

This is the same-SoC (K90 Pro Max iOS 26 / myron) `native-4k-bootstrap-capacity.patch` ported
to 8796:
  osfmk/arm/pmap/pmap.h   BOOTSTRAP_TABLE_SIZE 16 pages for the non-large-memory case;
  osfmk/arm64/genassym.c  export BOOTSTRAP_TABLE_BYTES so start.s can bound the cursor;
  osfmk/arm64/start.s     invalidate the whole pool, and stop in a loop before a new L2 table
                          would pass the end of it (MMU is still off: hanging beats corrupting).

Idempotent.

    python3 ci/patch-kernel-4k-bootstrap.py <xnu tree>
"""
import pathlib
import sys

MARK = "HAKIOS-4K-BOOTSTRAP"


def find_one(root: pathlib.Path, suffix: str):
    hits = [p for p in root.rglob(suffix) if p.is_file()]
    return hits[0] if hits else None


def patch_pmap(root: pathlib.Path) -> bool:
    f = root / "osfmk" / "arm" / "pmap" / "pmap.h"
    if not f.exists():
        f = find_one(root, "pmap.h")
    if f is None:
        print("patch-4k-bootstrap: MISS osfmk/arm/pmap/pmap.h")
        return False
    text = f.read_text(encoding="utf-8", errors="replace")
    if MARK in text:
        print("patch-4k-bootstrap: pmap.h already patched")
        return True
    old = "#define BOOTSTRAP_TABLE_SIZE (ARM_PGBYTES * 8)"
    if old not in text:
        # hakios.patch already grew the non-large-memory pool for 4 KiB pages (20 pages), so there is
        # nothing to change; the genassym/start.s edits below still apply.
        if "(ARM_PGBYTES * 20)" in text or "(ARM_PGBYTES * 16)" in text:
            print("patch-4k-bootstrap: pmap.h already sized for 4 KiB (hakios.patch), continuing")
            return True
        print("patch-4k-bootstrap: MISS BOOTSTRAP_TABLE_SIZE (non-large-memory) anchor")
        return False
    text = text.replace(
        old,
        "#define BOOTSTRAP_TABLE_SIZE (ARM_PGBYTES * 16) /* %s: 4 KiB L2 per 1 GiB region */" % MARK,
        1,
    )
    f.write_text(text, encoding="utf-8")
    print("patch-4k-bootstrap: pmap.h bootstrap pool 8 -> 16 pages")
    return True


def patch_genassym(root: pathlib.Path) -> bool:
    f = root / "osfmk" / "arm64" / "genassym.c"
    if not f.exists():
        f = find_one(root, "genassym.c")
    if f is None:
        print("patch-4k-bootstrap: MISS genassym.c")
        return False
    text = f.read_text(encoding="utf-8", errors="replace")
    if MARK + "-ASSYM" in text:
        print("patch-4k-bootstrap: genassym already patched")
        return True
    old = '\tDECLARE("PGBYTES", ARM_PGBYTES);\n'
    if old not in text:
        print("patch-4k-bootstrap: MISS PGBYTES DECLARE anchor")
        return False
    text = text.replace(
        old,
        old + '\tDECLARE("BOOTSTRAP_TABLE_BYTES", BOOTSTRAP_TABLE_SIZE); /* %s-ASSYM */\n' % MARK,
        1,
    )
    f.write_text(text, encoding="utf-8")
    print("patch-4k-bootstrap: genassym exports BOOTSTRAP_TABLE_BYTES")
    return True


def patch_start(root: pathlib.Path) -> bool:
    f = root / "osfmk" / "arm64" / "start.s"
    if not f.exists():
        f = find_one(root, "start.s")
    if f is None:
        print("patch-4k-bootstrap: MISS osfmk/arm64/start.s")
        return False
    text = f.read_text(encoding="utf-8", errors="replace")
    if MARK in text:
        print("patch-4k-bootstrap: start.s already patched")
        return True

    # 1. invalidate the whole reserved pool (was hard-coded 4 pages), not just the first four
    old_inv = "\tmov\t\tx2, #(TTE_PGENTRIES)\t\t\t\t// Load number of entries per page\n\tlsl\t\tx2, x2, #2\t\t\t\t\t\t\t// Shift by 2 for num entries on 4 pages\n"
    new_inv = "\tmov\t\tx2, #(TTE_PGENTRIES)\t\t\t\t// Load number of entries per page\n\t/* %s: the pool is 16 pages, not the four the first mapping used */\n\tmov\t\tx2, #(BOOTSTRAP_TABLE_BYTES / ARM_PGBYTES)\n\tlsl\t\tx2, x2, #(ARM_PGSHIFT - TTE_SHIFT)\n" % MARK
    if old_inv not in text:
        print("patch-4k-bootstrap: MISS bootstrap invalidation anchor")
        return False
    text = text.replace(old_inv, new_inv, 1)

    # 2. bound the L2-table cursor inside create_bootstrap_mapping
    old_alloc = "3:\tadd\t$4, $4, PGBYTES\n"
    new_alloc = (
        "3:\tadd\t$4, $4, PGBYTES\n"
        "\t/* %s: stop before a new L2 table passes the reserved pool */\n"
        "\tadd\t$6, x25, #(BOOTSTRAP_TABLE_BYTES)\n"
        "\tcmp\t$4, $6\n"
        "\tb.hs\tLbootstrap_tables_exhausted\n" % MARK
    )
    if old_alloc not in text:
        print("patch-4k-bootstrap: MISS L2 allocation anchor")
        return False
    text = text.replace(old_alloc, new_alloc, 1)

    # 3. the exhaustion label: MMU is off, so stop rather than forge a map
    old_ready = "\t/* Ensure TTEs are visible */\n"
    new_ready = (
        "\t/* %s: one place for the exhausted case: MMU is still off, stop here */\n"
        "\tb\tLbootstrap_tables_ready\n"
        "Lbootstrap_tables_exhausted:\n"
        "\tb\tLbootstrap_tables_exhausted\n"
        "Lbootstrap_tables_ready:\n"
        "\t/* Ensure TTEs are visible */\n" % MARK
    )
    if old_ready not in text:
        print("patch-4k-bootstrap: MISS TTEs-visible anchor")
        return False
    text = text.replace(old_ready, new_ready, 1)

    f.write_text(text, encoding="utf-8")
    print("patch-4k-bootstrap: start.s invalidates 16 pages and bounds the pool")
    return True


def main() -> int:
    root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "xnu")
    ok = patch_pmap(root) and patch_genassym(root) and patch_start(root)
    print("patch-4k-bootstrap: installed" if ok else "patch-4k-bootstrap: NOT installed")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
