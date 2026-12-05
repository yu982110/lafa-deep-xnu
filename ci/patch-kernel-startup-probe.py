#!/usr/bin/env python3
"""HAKIOS-LAFA: find out which step kills the kernel after PE_init_platform(TRUE).

The log stops at

    pe_arm_init_debug: failed to find cpu-debug-interface
    Unclassified kernel abort (fault_code=0x10)

`fault_code` is ESR's FSC field: 0x10 is a Synchronous External Abort, i.e. an
MMIO read of an address the SoC does not answer.  This script does not guess
where that read is; it puts a kprintf in front of every step that could contain
one, so the last line printed names the step.

What actually runs there (xnu-8796.121.2, read from the sources, not from
memory):

  osfmk/arm/arm_init.c :: arm_init()
      PE_init_platform(TRUE, &BootCpuData)   -> pe_arm_init_interrupts(args)
                                                -> pe_arm_map_interrupt_controller()
                                                   (the "soc_phys / found ..." lines)
                                                -> pe_arm_init_timer(args)
                                                -> pe_arm_init_debug(args)   <- the last line we see
      ml_map_cpu_pio()                        -> ml_io_map() only, no dereference
      cpu_timebase_init(TRUE)                 -> system registers only
      PE_init_cpu()                           -> pe_init_fiq()
                                                -> gic_v3_irq_cpu_init()   **(ours)**
                                                     -> gic_find_redistributor()
                                                          reads GICR_TYPER at gicr_base + 0x8,
                                                          stepping 0x20000 while it fits gicr_size
      fiq_context_init(TRUE)
      machine_startup(args)                   -> machine_conf() -> kernel_bootstrap()

Two things this reading settles: `cpu_bootstrap()` in osfmk/arm64/cpu.c is an
empty function, so it cannot be the suspect it was thought to be; and
`ml_map_cpu_pio()` only calls ml_io_map (no dereference).

The suspicious one is `gic_find_redistributor()`: it re-reads a custom device
tree node "/arm-io/gic" (upstream pe_arm_map_interrupt_controller instead maps
`soc_phys + reg[0]` from the "interrupt-controller" node) and maps
`soc_base + reg[2]` for reg[3] bytes, then dereferences the first frame.  If
reg[2] was written as an absolute PA (0x17080000, derived from the Qualcomm
DT) while soc_base is 0x400000 (the log says gSocPhys is 0x400000), the first
read is at 0x17480000 - an external abort.  The probes below print the
arithmetic and each frame address *before* the read, so one boot answers it.

Usage:
    python3 ci/patch-kernel-startup-probe.py <xnu-source-tree> [--check]

Idempotent (by marker).  If any anchor does not match exactly once, nothing is
written and the script names the anchor: it never guesses a position.
"""
import sys
from pathlib import Path

MARK = "HAKIOS-LAFA-PROBE"


def probe(label: str) -> str:
    # The trailing comment is the marker: every patched file carries it, so a
    # second run reports "already patched" instead of inserting a second copy.
    return f'\tkprintf("probe: {label}\\n");   /* {MARK} */\n'


GIC_REG = ("\t\tgicd_base = ml_io_map(soc_base + reg[0], reg[1]);\n"
           "\t\tgicr_base = ml_io_map(soc_base + reg[2], reg[3]);\n")

GIC_REG_PROBE = (
    "\t\t/* " + MARK + ": the arithmetic and both mappings, before any read */\n"
    "\t\tkprintf(\"probe: gic: soc_base 0x%llx, reg 0x%llx/0x%llx + 0x%llx/0x%llx -> gicd %p gicr %p\\n\",\n"
    "\t\t    (unsigned long long)soc_base, (unsigned long long)reg[0],\n"
    "\t\t    (unsigned long long)reg[1], (unsigned long long)reg[2],\n"
    "\t\t    (unsigned long long)reg[3], (void *)gicd_base, (void *)gicr_base);\n"
)

TYPER_LINE = "\t\tuint64_t typer = *(volatile uint64_t *)(frame + GICR_TYPER);\n"
TYPER_PROBE = (
    "\t\t/* " + MARK + ": address of the very next read; a crash right after\n"
    "\t\t * this line means this frame is the one the bus does not answer. */\n"
    "\t\tkprintf(\"probe: gic: reading GICR_TYPER at %p\\n\", (void *)(frame + GICR_TYPER));\n"
)

# (relative path, anchor, text to insert, "after" | "before")
SITES = [
    # ---- osfmk/arm/arm_init.c, in arm_init() ----
    ("osfmk/arm/arm_init.c",
     "\tPE_init_platform(TRUE, &BootCpuData);\n",
     probe("arm_init: PE_init_platform(TRUE) returned"), "after"),
    ("osfmk/arm/arm_init.c",
     "\tml_map_cpu_pio();\n",
     probe("arm_init: ml_map_cpu_pio() returned"), "after"),
    ("osfmk/arm/arm_init.c",
     "\tcpu_timebase_init(TRUE);\n",
     probe("arm_init: cpu_timebase_init(TRUE) returned"), "after"),
    ("osfmk/arm/arm_init.c",
     "\tPE_init_cpu();\n\tfiq_context_init(TRUE);\n",
     probe("arm_init: PE_init_cpu() (pe_init_fiq -> gic_v3) and fiq_context_init returned"), "after"),
    ("osfmk/arm/arm_init.c",
     "\tmachine_startup(args);\n",
     probe("arm_init: about to call machine_startup(args)"), "before"),

    # ---- osfmk/arm64/machine_routines.c, in machine_startup() ----
    ("osfmk/arm64/machine_routines.c",
     "machine_startup(__unused boot_args * args)\n{\n",
     probe("machine_startup: entered"), "after"),
    ("osfmk/arm64/machine_routines.c",
     "\tmachine_conf();\n",
     probe("machine_startup: machine_conf() returned"), "after"),

    # ---- osfmk/kern/startup.c, in kernel_bootstrap() ----
    ("osfmk/kern/startup.c",
     "void\nkernel_bootstrap(void)\n{\n",
     probe("kernel_bootstrap: entered"), "after"),
    ("osfmk/kern/startup.c",
     "\tvm_mem_bootstrap();\n",
     probe("kernel_bootstrap: vm_mem_bootstrap() returned"), "after"),
    ("osfmk/kern/startup.c",
     "\tconsole_init();\n",
     probe("kernel_bootstrap: console_init() returned"), "after"),
    ("osfmk/kern/startup.c",
     "\tsched_init();\n",
     probe("kernel_bootstrap: sched_init() returned"), "after"),
    ("osfmk/kern/startup.c",
     "\tmachine_init();\n",
     probe("kernel_bootstrap: machine_init() returned"), "after"),
    ("osfmk/kern/startup.c",
     "\tclock_init();\n",
     probe("kernel_bootstrap: clock_init() returned"), "after"),

    # ---- osfmk/arm64/gic_v3_irq.c (our driver): the MMIO reads themselves ----
    ("osfmk/arm64/gic_v3_irq.c", GIC_REG, GIC_REG_PROBE, "after"),
    ("osfmk/arm64/gic_v3_irq.c",
     "\tgicr = gicr_cpu_base[cpu] = gic_find_redistributor();\n",
     "\t/* " + MARK + ": what the scan is about to walk */\n"
     "\tkprintf(\"probe: gic: scanning 0x%llx bytes from %p, frame 0x%x\\n\",\n"
     "\t    (unsigned long long)gicr_size, (void *)gicr_base, GICR_FRAME_SIZE);\n", "before"),
    ("osfmk/arm64/gic_v3_irq.c", TYPER_LINE, TYPER_PROBE, "before"),
]

# The function each probe lands in, for the report this script prints.
WHERE = {
    "osfmk/arm/arm_init.c": "arm_init()",
    "osfmk/arm64/machine_routines.c": "machine_startup()",
    "osfmk/kern/startup.c": "kernel_bootstrap()",
    "osfmk/arm64/gic_v3_irq.c": "gic_v3_irq_cpu_init() / gic_find_redistributor()",
}


def fail(message: str) -> int:
    print(f"patch-kernel-startup-probe: {message}", file=sys.stderr)
    return 1


def main() -> int:
    argv = sys.argv[1:]
    check = "--check" in argv
    args = [a for a in argv if not a.startswith("-")]
    if len(args) != 1:
        print(f"usage: {Path(sys.argv[0]).name} <xnu-source-tree> [--check]", file=sys.stderr)
        return 2

    root = Path(args[0])
    if not (root / "osfmk").is_dir():
        return fail(f"{root} has no osfmk/ (is it an xnu source tree?)")

    loaded = {}
    for rel, _anchor, _ins, _place in SITES:
        if rel in loaded:
            continue
        path = root / rel
        if not path.is_file():
            loaded[rel] = None
            continue
        with path.open("r", encoding="utf-8", errors="surrogateescape", newline="") as f:
            raw = f.read()
        crlf = "\r\n" in raw
        loaded[rel] = (path, raw.replace("\r\n", "\n") if crlf else raw, crlf)

    problems = []
    for rel, anchor, _ins, _place in SITES:
        entry = loaded[rel]
        if entry is None or MARK in entry[1]:
            continue
        if entry[1].count(anchor) != 1:
            problems.append(f"{rel}: anchor not found exactly once: {anchor.strip()!r}")

    skipped = [rel for rel, v in loaded.items() if v is None]
    for rel in skipped:
        print(f"  - {rel}: not in this tree, its probes are skipped")
    if problems:
        for p in problems:
            print(f"  ! {p}", file=sys.stderr)
        return fail("anchors do not match; nothing written (no position is guessed here)")

    if check:
        for rel, v in loaded.items():
            if v is None:
                continue
            state = "already patched" if MARK in v[1] else "would patch"
            n = sum(1 for s in SITES if s[0] == rel)
            print(f"  {rel}: {state}, {n} probe(s) -> {WHERE[rel]}")
        print("patch-kernel-startup-probe: --check, nothing written")
        return 0

    touched = 0
    for rel, v in loaded.items():
        if v is None:
            continue
        path, text, crlf = v
        if MARK in text:
            print(f"  = {rel}: already patched, left alone")
            continue
        for s_rel, anchor, ins, place in SITES:
            if s_rel != rel:
                continue
            at = text.index(anchor)
            at = at if place == "before" else at + len(anchor)
            text = text[:at] + ins + text[at:]
        if crlf:
            text = text.replace("\n", "\r\n")
        with path.open("w", encoding="utf-8", errors="surrogateescape", newline="") as f:
            f.write(text)
        touched += 1
        n = sum(1 for s in SITES if s[0] == rel)
        print(f"  + {rel}: {n} probe(s), inserted in {WHERE[rel]}")

    print(f"patch-kernel-startup-probe: patched {touched} file(s) under {root}")
    print("patch-kernel-startup-probe: boot, then read the probe lines in order; the last "
          "one printed is the step that aborted.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
