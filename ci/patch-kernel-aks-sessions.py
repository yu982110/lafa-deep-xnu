#!/usr/bin/env python3
"""HAKIOS-AKS-SESSIONS: answer the bag selectors usermanagerd needs, so its keybags never
touch the data volume.

What the probes showed (kernel99): usermanagerd's "Failed to atomically swap writing file:
Operation not supported (45)" comes with NO renameatx_np and NO exchangedata in the kernel --
foundation gives up in userspace.  The write is the fallback for a keybag store the
AppleKeyStore did not answer.  The K90 Pro Max / data-a-live SweetKeyStore.cpp answers the
whole libaks selector set; our MiniAppleKeyStore only answers the init/query ones, so
keybagd --init succeeds (rv 0) and then usermanagerd falls back to files for
usersession.kb / persona.kb.

This adds the bag-lifecycle selectors of libaks (iOS 16 numbering, as in
data-a-live/xnu/patches/0038-sweet-applekeystore.patch) to the existing switch: the stand-in
has no SEP and no passcode, so a bag handle is all the caller needs.  Each call is logged so
the next missing selector is visible.

Edits:
  iokit/Kernel/MiniAppleKeyStore.cpp   cases 2,3,4,5,6,12,13,55 -> success (+handle)

Idempotent.

    python3 ci/patch-kernel-aks-sessions.py <xnu tree>
"""
import pathlib
import sys

MARK = "HAKIOS-AKS-SESSIONS"

CASES = (
    "\t/* @MARK@: the bag-lifecycle selectors of libaks (data-a-live SweetKeyStore.cpp, iOS 16\n"
    "\t * numbering): keybagd/usermanagerd keep the system and session keybags in this stand-in\n"
    "\t * instead of files, so its atomic replaces (which Foundation gives up on for this\n"
    "\t * volume) are never reached.  No SEP, no passcode: a handle is the whole answer. */\n"
    "\tcase 2:  /* CreateBag */\n"
    "\tcase 3:  /* SaveBag */\n"
    "\tcase 4:  /* UnloadBag */\n"
    "\tcase 5:  /* SetSystem */\n"
    "\tcase 6:  /* LoadBag */\n"
    "\tcase 12: /* UnlockBag */\n"
    "\tcase 13: /* LockBag */\n"
    "\tcase 55: /* UnloadSessionBags */\n"
    "\t{\n"
    "\t\tstatic int logged[256 / 8];\n"
    "\n"
    "\t\tif (selector < 256 && !(logged[selector / 8] & (1 << (selector % 8)))) {\n"
    "\t\t\tchar procname[32] = \"?\";\n"
    "\n"
    "\t\t\tlogged[selector / 8] |= 1 << (selector % 8);\n"
    "\t\t\tproc_selfname(procname, sizeof(procname));\n"
    "\t\t\tIOLog(\"MiniAppleKeyStore: %s[%d] bag selector 0x%x -> success (structure %u in, %u out)\\n\",\n"
    "\t\t\t    procname, proc_selfpid(), selector, args->structureInputSize, args->structureOutputSize);\n"
    "\t\t}\n"
    "\t\tif (args->scalarOutputCount >= 1) {\n"
    "\t\t\tout[0] = 0x1000u + selector;\n"
    "\t\t\targs->scalarOutputCount = 1;\n"
    "\t\t}\n"
    "\t\treturn kIOReturnSuccess;\n"
    "\t}\n\n"
).replace("@MARK@", MARK)

ANCHOR = "\tdefault:\n\t\tbreak;\n"


def main() -> int:
    root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "xnu")
    hits = [p for p in root.rglob("MiniAppleKeyStore.cpp") if p.is_file()]
    if not hits:
        print("patch-aks-sessions: MISS MiniAppleKeyStore.cpp")
        return 1
    f = hits[0]
    t = f.read_text(encoding="utf-8", errors="replace")
    if MARK in t:
        print("patch-aks-sessions: already applied")
        return 0
    if t.count(ANCHOR) != 1:
        print("patch-aks-sessions: MISS default anchor (found %d)" % t.count(ANCHOR))
        return 1
    t = t.replace(ANCHOR, CASES + ANCHOR, 1)
    f.write_text(t, encoding="utf-8")
    print("patch-aks-sessions: bag selectors answered by the stand-in")
    return 0


if __name__ == "__main__":
    sys.exit(main())
