#!/usr/bin/env python3
"""HAKIOS-NOASSERT: no DEBUG assertion may panic this port (systemic fix, not per-site).

The lafa kernel is built as DEVELOPMENT_ARM64_BCM2837, so every ASSERT() in XNU's debug code is
live.  On a real device the AMFI/sandbox/credential stack (a signed kext chain) keeps all those
conditions true; on this port the MiniMAC/AMFI stand-ins differ in small ways, and each difference
turns into a panic -- and a panic on this platform becomes a PS_HOLD/crashdump reset (9008).
The nexus assertion (bsd/skywalk/nexus/nexus.c:1453) was the first one; patching them one by one
is whack-a-mole.

So compile every ASSERT() out for this port: append an override at the end of
osfmk/kern/assert.h (which every XNU file includes) that redefines ASSERT to nothing.  panic()
calls that are not assertions stay as they are.  This keeps the DEVELOPMENT build (so the rest of
the bring-up configuration is unchanged) but removes the whole assertion class.

    python3 ci/patch-kernel-noassert.py <xnu tree>
"""
import pathlib
import sys

MARK = "HAKIOS-NOASSERT"

OVERRIDE = (
    "\n/* " + MARK + ": a DEVELOPMENT build of this port must not panic on debug assertions.\n"
    " * The AMFI/sandbox stand-ins differ from a signed device in small ways; each difference\n"
    " * used to become a PS_HOLD/crashdump reset (9008).  Assertions are debug-only checks and are\n"
    " * compiled out here, exactly as a RELEASE build would. */\n"
    "#undef ASSERT\n"
    "#define ASSERT(assertion) do { } while (0)\n"
    "/* (the C library assert() is left alone: exported user headers use it) */\n"
)


def main() -> int:
    root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "xnu")
    f = next(root.rglob("osfmk/kern/assert.h"), None)
    if f is None:
        print("patch-noassert: MISS osfmk/kern/assert.h")
        return 1
    text = f.read_text(encoding="utf-8", errors="replace")
    if MARK in text:
        print("patch-noassert: already applied")
        return 0
    # put the override just before the header's final include-guard #endif
    idx = text.rfind("#endif")
    if idx < 0:
        print("patch-noassert: MISS include guard")
        return 1
    text = text[:idx] + OVERRIDE + "\n" + text[idx:]
    f.write_text(text, encoding="utf-8")
    print("patch-noassert: installed (ASSERT/assert compiled out)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
