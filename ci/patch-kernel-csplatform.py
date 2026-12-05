#!/usr/bin/env python3
"""HAKIOS-CSPLATFORM: report every process as a platform binary (only the bits the guards test).

SpringBoardUI.framework aborts any process that loads it unless the process is an
Apple platform binary:

  *** Terminating app due to uncaught exception 'NSInternalInconsistencyException',
      reason: 'This process should not be linking or loading SpringBoardUI.framework
      (<rdar://problem/26143166>)'

(the same message is reported by third-party apps that link SpringBoardUI, e.g.
github.com/nst/RuntimeBrowser#25).  SpringBoard links SpringBoardUI in the 16.5
shared cache (a STRONG LC_LOAD_DYLIB in SpringBoard.framework), so on a real phone
the guard passes only because the SDK's CS_PLATFORM_BINARY test succeeds.

This port never sets the platform bit: csops(CS_OPS_STATUS) in kern_proc.c builds
the status from csproc_get_platform_binary()/csproc_get_platform_path(), which the
kernel only sets from a real code signature -- and the port boots unsigned images
with an AMFI stand-in.  During bring-up simply report the bits for every process;
the guard (and any other "platform only" check) then passes.

Applied after the other kernel patches.  Idempotent; MISS exits 1.

    python3 ci/patch-kernel-csplatform.py hakios/xnu-src/xnu-8796.121.2
"""
import sys
from pathlib import Path

MARK = "HAKIOS-CSPLATFORM"

ANCHOR = """\
		if (csproc_get_platform_path(pt)) {
			retflags |= CS_PLATFORM_PATH;
		}
"""

INSERT = """\
		if (csproc_get_platform_path(pt)) {
			retflags |= CS_PLATFORM_PATH;
		}
		/* HAKIOS-CSPLATFORM: the bring-up images are unsigned; report the
		 * platform-binary bits anyway (SpringBoardUI's rdar 26143166 guard,
		 * and every other platform-only check, passes with them). */
		retflags |= CS_PLATFORM_BINARY | CS_VALID;
"""


def main() -> int:
    root = Path(sys.argv[1] if len(sys.argv) > 1 else "xnu")
    src = next(iter(root.rglob("bsd/kern/kern_proc.c")), None)
    if src is None:
        print("patch-csplatform: MISS bsd/kern/kern_proc.c", file=sys.stderr)
        return 1
    text = src.read_text(encoding="utf-8", errors="replace")
    if MARK in text:
        print("patch-csplatform: already applied")
        return 0
    if text.count(ANCHOR) != 1:
        print("patch-csplatform: MISS csproc_get_platform_path anchor", file=sys.stderr)
        return 1
    text = text.replace(ANCHOR, INSERT, 1)
    src.write_text(text, encoding="utf-8")
    print("patch-csplatform: csops(CS_OPS_STATUS) reports platform binary for every process")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
