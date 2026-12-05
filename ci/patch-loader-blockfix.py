#!/usr/bin/env python3
"""HAKIOS-BLOCKFIX: stop the loader's run loop from writing the log to the flash on every pass.

The block service itself (block_poll(): request/answered sequence, dmb, dc civac on the ask lines,
dc cvac on the answer, an 8 KB-aligned 4 MB DMA buffer, bounds checks) audits clean: it answers
the kernel one request at a time and the kernel's side (hakios.ufs.c: one mutex, one request in
flight, FlushPoC before the copy-out) is written the same way.  What is NOT clean is the rest of
the run loop: every PHa/PHb/PHc/PHd marker (and the ALIVE line) calls flush_log(), and flush_log()
-> write_logs() -> persist_log() + persist_live() writes, per call,

  - the whole staged log (~0.3-1 MB) to the hybridswap partition with WriteBlocks + FlushBlocks,
  - up to 1 MB of the loader's own log ring again (persist_live), plus a heartbeat block.

The markers fire once a second, so four full log writes and four FlushBlocks go through the same
UEFI UFS driver that has to answer the kernel's block requests, from the same core, in the middle
of the run.  no_persist=1 does not stop any of it: that argument only gates the explicit
persist_live() call inside the run loop's persist_due() block, so "persist write excluded" was
never actually measured.

A reset's last second is still wanted on the flash, so this patch does not remove the writes; it
spaces them: at most one per BLOCKFIX_LOG_SECONDS while the kernel is running (run_active).
Boot, the handoff flush, the command loop and the kernel's return path are untouched.

Idempotent; prints MISS and exits 1 when the source is not where its anchors are.

    python3 ci/patch-loader-blockfix.py hakios                                  # CI tree
    python3 ci-repo/ci/patch-loader-blockfix.py src/hakios-xnu-kernel-main     # this workspace
"""
import pathlib
import sys

MARK = "HAKIOS-BLOCKFIX"

DECL = (
    "/*\n"
    " * HAKIOS-BLOCKFIX (ci/patch-loader-blockfix.py): every PH/ALIVE marker in the run loop calls\n"
    " * flush_log(), and each call used to write the whole staged log (plus, through\n"
    " * persist_live(), up to a megabyte of the log ring and a heartbeat block) to the hybridswap\n"
    " * partition with WriteBlocks + FlushBlocks -- through the same UEFI UFS driver that answers\n"
    " * the kernel's block requests, four times a second.  no_persist=1 does not gate that path.\n"
    " * Keep the last second on the flash, but write at most once per BLOCKFIX_LOG_SECONDS.\n"
    " */\n"
    "#define BLOCKFIX_LOG_SECONDS 5\n"
    "static int blockfix_run_logs_reduced;\n"
    "\n"
    "static void\n"
    "flush_log(void)\n"
    "{\n"
    "\tif (blockfix_run_logs_reduced) {\n"
    "\t\tstatic uint64_t blockfix_last;\n"
    "\t\tuint64_t blockfix_now = READ_SYSREG(CNTVCT_EL0);\n"
    "\n"
    "\t\tif (blockfix_last != 0 &&\n"
    "\t\t    blockfix_now - blockfix_last < (uint64_t)BLOCKFIX_LOG_SECONDS * READ_SYSREG(CNTFRQ_EL0)) {\n"
    "\t\t\treturn;\n"
    "\t\t}\n"
    "\t\tblockfix_last = blockfix_now;\n"
    "\t}\n"
    "\twrite_logs(NULL, 0);\n"
    "}\n"
)

OLD_FLUSH = (
    "static void\n"
    "flush_log(void)\n"
    "{\n"
    "\twrite_logs(NULL, 0);\n"
    "}\n"
)

RUN_ON = "\trun_active = 1;\n"
RUN_ON_NEW = (
    "\trun_active = 1;\t\t\t/* HAKIOS-BLOCKFIX: the run loop's log writes are spaced from here */\n"
    "\tblockfix_run_logs_reduced = 1;\n"
)
RUN_OFF = "\trun_active = 0;\n"
RUN_OFF_NEW = "\trun_active = 0;\n\tblockfix_run_logs_reduced = 0;\n"


def find_loader(root: pathlib.Path):
    """Where xnuloader/loader.c is, from the tree a CI step hands this script (never from cwd:
    a wrong root must MISS, not patch some other checkout that happens to be the working dir)."""
    if root.is_file() and root.name == "loader.c":
        return root
    for c in (
        root / "xnuloader" / "loader.c",
        root / "src" / "hakios-xnu-kernel-main" / "xnuloader" / "loader.c",
    ):
        if c.is_file():
            return c
    if root.is_dir():
        return next(root.rglob("xnuloader/loader.c"), None)
    return None


def main() -> int:
    root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "hakios")
    src = find_loader(root)
    if src is None:
        print("patch-loader-blockfix: MISS xnuloader/loader.c under %s" % root)
        return 1
    text = src.read_text(encoding="utf-8", errors="surrogateescape")
    if MARK in text:
        print("patch-loader-blockfix: already applied (%s)" % src)
        return 0

    # every anchor has to be there exactly once, before anything is written
    for anchor, what in ((OLD_FLUSH, "flush_log() definition"), (RUN_ON, "run_active = 1"),
                         (RUN_OFF, "run_active = 0")):
        n = text.count(anchor)
        if n != 1:
            print("patch-loader-blockfix: MISS %s (%d matches) in %s" % (what, n, src))
            return 1

    text = text.replace(OLD_FLUSH, DECL, 1)
    text = text.replace(RUN_ON, RUN_ON_NEW, 1)
    text = text.replace(RUN_OFF, RUN_OFF_NEW, 1)
    src.write_text(text, encoding="utf-8", errors="surrogateescape")
    print("patch-loader-blockfix: flush_log() spaced to <= 1 flash write / 5s while the kernel runs (%s)"
          % src)
    return 0


if __name__ == "__main__":
    sys.exit(main())
