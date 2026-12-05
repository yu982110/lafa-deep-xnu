#!/usr/bin/env python3
"""HAKIOS-KALLOC-DBG: print which prelink layout the kalloc type parser sees.

The prelinked kernel (tools/mkprelink.py) puts Apple's original kexts in __PRELINK_TEXT with
a sparse __macho_list section; the parser walks that list when it finds the section and falls
back to a contiguous walk otherwise.  On our image it took the contiguous path and tripped

    kalloc.c:964 Assertion failed: memcmp_zero_ptr_aligned((void *)kext_mh, end - cur) == 0

so print kc_format / header pointers / section pointer / slide once at boot.

Tolerant: locates the macho_list assignment by regex, so small context/indent differences
between the local tree and the CI tree do not matter.

    python3 ci/patch-kernel-kalloc-dbg.py <xnu tree>
"""
import pathlib
import re
import sys

MARK = "HAKIOS-KALLOC-DBG"

PATTERN = re.compile(
    r'(kernel_section_t\s*\*\s*macho_list\s*=\s*getsectbynamefromheader\(\s*'
    r'xnu_mh\s*,\s*kPrelinkTextSegment\s*,\s*"__macho_list"\s*\)\s*;)',
    re.S,
)

DIAG = (
    "\n\t\t/* " + MARK + ": which prelink layout the parser sees */\n"
    "\t\tprintf(\"" + MARK + ": kc_format=%d xnu_mh=%p prelink=%p list=%p slide=%lx%s\\n\",\n"
    "\t\t    (int)kc_format, xnu_mh, prelink_sect, macho_list, (unsigned long)vm_kernel_slide,\n"
    "\t\t    macho_list ? \" found\" : \" MISSING\");\n"
)


def main() -> int:
    root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "xnu")
    f = root / "osfmk" / "kern" / "kalloc.c"
    if not f.exists():
        hits = list(root.rglob("osfmk/kern/kalloc.c"))
        if not hits:
            print("patch-kalloc-dbg: MISS kalloc.c")
            return 1
        f = hits[0]
    t = f.read_text(encoding="utf-8", errors="replace")
    if MARK in t:
        print("patch-kalloc-dbg: already applied")
        return 0
    m = PATTERN.search(t)
    if not m:
        print("patch-kalloc-dbg: MISS macho_list assignment")
        return 1
    t = t[:m.end()] + DIAG + t[m.end():]
    f.write_text(t, encoding="utf-8")
    print("patch-kalloc-dbg: diagnostics added (matched at %d)" % m.start())
    return 0


if __name__ == "__main__":
    sys.exit(main())
