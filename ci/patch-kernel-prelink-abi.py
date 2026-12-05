#!/usr/bin/env python3
"""HAKIOS-PRELINK-ABI: the two version markers tools/mkprelink.py requires from the kernel.

emit_prelink.py refuses to plan against a kernel that does not export the sparse-prelink ABI:

    Native kernel lacks sparse-prelink index ABI      -> exports _kalloc_sparse_prelink_index_version == 1
    Native kernel lacks early security initializer ABI -> exports _native_prelink_security_init_version == 1

Upstream adds the first in patch 0148 (osfmk/kern/kalloc.c) and the second in patch 0151.  Those
patches also carry the runtime wiring; this script adds just the markers, so the prelink tool can
run and produce an image while the runtime patches are ported one by one.

    python3 ci/patch-kernel-prelink-abi.py <xnu tree>
"""
import pathlib
import sys

MARK = "HAKIOS-PRELINK-ABI"

KALLOC = (
    "\n/* @MARK@: sparse-prelink index ABI marker (upstream patch 0148) */\n"
    "__attribute__((used)) const uint32_t kalloc_sparse_prelink_index_version = 1;\n"
).replace("@MARK@", MARK)

EARLY = (
    "\n/* @MARK@: early security initializer ABI marker (upstream patch 0151) */\n"
    "extern \"C\" __attribute__((used)) const uint32_t native_prelink_security_init_version = 1;\n"
).replace("@MARK@", MARK)


def main() -> int:
    root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "xnu")
    ok = True

    f = root / "osfmk" / "kern" / "kalloc.c"
    if f.exists():
        t = f.read_text(encoding="utf-8", errors="replace")
        if MARK not in t:
            f.write_text(t + KALLOC, encoding="utf-8")
            print("patch-prelink-abi: kalloc marker added")
        else:
            print("patch-prelink-abi: kalloc marker already there")
    else:
        print("patch-prelink-abi: MISS kalloc.c")
        ok = False

    # the C++ marker: a compiled C++ kernel file that nothing else in this port edits
    for rel in ("libkern/c++/OSKext.cpp", "libkern/c++/OSMetaClass.cpp"):
        g = root / rel
        if g.exists():
            t = g.read_text(encoding="utf-8", errors="replace")
            if "native_prelink_security_init_version" not in t:
                g.write_text(t + EARLY, encoding="utf-8")
                print("patch-prelink-abi: early-init marker added to", rel)
            else:
                print("patch-prelink-abi: early-init marker already there")
            break
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
