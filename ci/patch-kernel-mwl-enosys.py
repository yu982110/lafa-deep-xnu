#!/usr/bin/env python3
"""HAKIOS-MWL: make map_with_linking_np report ENOSYS instead of EINVAL.

dyld4 optimises page-table sharing with the new `map_with_linking_np` syscall.
xnu returns EINVAL for every generic failure of that call (the switch at the end
of map_with_linking_np maps KERN_FAILURE -> EINVAL), and dyld treats EINVAL as
fatal: SpringBoard is spawned, hits it and aborts (rv 6) five times in a row on
the 2026-11-27 19:20 boot.

dyld falls back to plain mmap only for ENOSYS.  Until the reason this kernel
cannot satisfy the call is understood, report ENOSYS and log it, so the loader
ring says when the fallback was taken.

Idempotent; a missing anchor exits 1 so a drifted tree cannot silently lose it.

    python3 ci/patch-kernel-mwl-enosys.py hakios/xnu-src/xnu-8796.121.2
"""
import sys
from pathlib import Path

MARK = "HAKIOS-MWL"

LOCALS_ANCHOR = """\
	int                             error;
	kern_return_t                   kr = KERN_SUCCESS;
"""

LOCALS_INSERT = """\
	int                             error;
	kern_return_t                   kr = KERN_SUCCESS;

	/* HAKIOS-MWL: the loader ring is the only console this port has. */
	extern void loader_log_line(const char *line);
"""

SWITCH_ANCHOR = """\
	switch (kr) {
	case KERN_SUCCESS:
		return 0;
	case KERN_RESOURCE_SHORTAGE:
		return ENOMEM;
	default:
		return EINVAL;
	}
"""

SWITCH_INSERT = """\
	switch (kr) {
	case KERN_SUCCESS:
		return 0;
	case KERN_RESOURCE_SHORTAGE:
		return ENOMEM;
	default:
		/* HAKIOS-MWL: EINVAL is fatal to dyld; ENOSYS makes it fall back
		 * to plain mapping.  See ci/patch-kernel-mwl-enosys.py. */
		loader_log_line("HAKIOS-MWL: map_with_linking_np failed, ENOSYS fallback\\n");
		return ENOSYS;
	}
"""


def main() -> int:
    root = Path(sys.argv[1] if len(sys.argv) > 1 else "xnu")
    src = None
    for cand in root.rglob("bsd/vm/vm_unix.c"):
        src = cand
        break
    if src is None:
        print("patch-mwl: MISS bsd/vm/vm_unix.c", file=sys.stderr)
        return 1
    text = src.read_text(encoding="utf-8")
    if MARK in text:
        print("patch-mwl: already applied")
        return 0
    if "map_with_linking_np" not in text:
        print("patch-mwl: MISS map_with_linking_np", file=sys.stderr)
        return 1
    for name, anchor in (("locals", LOCALS_ANCHOR), ("switch", SWITCH_ANCHOR)):
        n = text.count(anchor)
        if n != 1:
            print(f"patch-mwl: MISS {name} anchor x{n}", file=sys.stderr)
            return 1
    text = text.replace(LOCALS_ANCHOR, LOCALS_INSERT, 1)
    text = text.replace(SWITCH_ANCHOR, SWITCH_INSERT, 1)
    src.write_text(text, encoding="utf-8")
    print("patch-mwl: map_with_linking_np now returns ENOSYS (dyld mmap fallback)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
