#!/usr/bin/env python3
"""HAKIOS-LAFA: Adreno 840 (SM8850) GPU bring-up for this kernel, P0 probe and P1 GMU.

Ported from data-a-live (Xiaomi 17 Pro / pandora: the same SoC, SM8850 / Adreno 840
v2 / gen8, same xnu-8796 and iOS 16) where the same patch series brought the GPU up
on 2026-10-24.  Reference: `refs/data-a-live/xnu/patches/0162..0168`,
`docs/GPU-PLAN.md`, `docs/GPU-PORT-MAP.md`; the analysis and the rest of the
sequence (P2 SMMU, P3 submit, P4 Metal) are in `docs/GPU-PORT-PLAN.md`.

What this script puts into an xnu tree:

  P0 (default)  read-only probe.  bsd/dev/lafa_gpu.c is the reference's 0162 file:
                level 1 reads GCC -> GPUCC -> GPU SMMU -> GMU state, but only the
                blocks whose power/clock is already up (a read of the wrong block
                can stall the bus and reset the phone), plus the cmd-db dump.
                Registers nothing; one kernel thread, boot-arg lafa_gpu=1.

  P1            P0 + the rest of the GMU path (reference 0163..0168): CX GDSC and
                GPUCC clocks on (level 2), GPLL0 vote + SCM GPU_INIT_REGS (level 3),
                the GMU's own 4 KiB SMMU context on the GPU SMMU (level 4), GMU
                cold start (level 5), first HFI message / perf table (level 6) and
                HFI start (level 7).  Also writes the ArmSmmu4K library (MIT,
                bsd/dev/adreno/).  Level 5+ needs the GMU firmware; the firmware-pack
                reader is a stub here because this kernel has no pinned firmware
                pack yet (P1b in docs/GPU-PORT-PLAN.md), so levels 1-4 run and
                level 5 stops with "no firmware pack" in the log.

Reference code differences for this tree (all of them are in docs/GPU-PORT-PLAN.md):
  * the reference's `#if defined(PANDORA)` guard is removed.  Our machine config is
    BCM2837/HAKIOS, so SWEET/PANDORA are never defined and guarded code would be
    compiled out ("patches apply, function empty", docs/kernel-patch-gap.md section 7);
  * log prefix PANDORA -> LAFA, boot-arg pandora_gpu -> lafa_gpu;
  * the two helpers it borrows from its ADSP driver are inlined: the SCM call
    (needed for GPU_INIT_REGS) and a firmware-read stub.

How it is wired in, and why not the reference's way:
  * the reference starts its thread from sweet_ufs_init().  That file exists in this
    tree but is inside `#if defined(ARM64_BOARD_CONFIG_SWEET)`, which is never
    defined here, so it compiles to nothing -- a call there would be dead code.  This
    script inserts the call into bsd_init(), right before its final "done" line, the
    same file ci/patch-kernel-fb.py already edits safely;
  * the two new-file registrations go into bsd/conf/files AFTER the block
    tools/hakios-config.py manages ("# end of the HakiOS drivers"), so `make kernel`
    regenerating that block does not remove them.

Usage:
    python3 ci/patch-kernel-gpu.py <xnu-source-tree> [--stage p0|p1] [--check] [--force]

Options:
    --stage p0|p1   p0 = read-only probe (default), p1 = GMU (includes p0)
    --check         report what would be done, write nothing; exit 1 only on a
                    missing anchor/precondition (not on "changes would be made")
    --force         continue even if the upstream Adreno 642L driver
                    (CONFIG_HAKIOS_ADRENO) is enabled -- it addresses a different
                    GPU generation and running it on this phone can reset it

Idempotent: a second run on the same tree is a no-op (MARK checks); p0 -> p1 is an
upgrade (the generated file is replaced), p1 -> p0 is refused.  Exit codes:
0 = already at the requested stage, or now is; 1 = tree/precondition check failed;
2 = usage error, or a stage this skeleton does not implement yet.

Local check (no phone):
    cp -r <tree> /tmp/tree-copy && python3 ci/patch-kernel-gpu.py /tmp/tree-copy --stage p0
    python3 ci/patch-kernel-gpu.py /tmp/tree-copy --stage p1   # upgrade
    python3 ci/patch-kernel-gpu.py /tmp/tree-copy --stage p1   # no-op
"""
import re
import sys
from pathlib import Path

MARK = "HAKIOS-LAFA-GPU"
STAGE_MARK = "HAKIOS-LAFA-GPU-STAGE"          # keep in sync with GPU_C below
STAGE_P0 = "p0"
STAGE_P1 = "p1"
IMPLEMENTED = (STAGE_P0, STAGE_P1)

GPU_C_PATH = "bsd/dev/lafa_gpu.c"

CONF_BEGIN = "# HAKIOS-LAFA-GPU: Adreno 840 bring-up (ci/patch-kernel-gpu.py)."
CONF_END = "# end HAKIOS-LAFA-GPU"
CONF_ANCHOR = "# end of the HakiOS drivers\n"

BSD_INIT_PATH = "bsd/kern/bsd_init.c"
BSD_INIT_ANCHOR = '\tbsd_init_kprintf("done\\n");\n'
BSD_INIT_BLOCK = """\
\t/*
\t * HAKIOS-LAFA-GPU: start the Adreno 840 bring-up thread (bsd/dev/lafa_gpu.c).
\t * Boot-arg lafa_gpu=N, 0 = off, 1 = read-only probe, 2..7 = further steps;
\t * the thread sleeps 3.5 s before every risky register block so the log has
\t * been written before a reset.  See docs/GPU-PORT-PLAN.md.
\t */
\t{
\t\textern void lafa_gpu_init(void);

\t\tlafa_gpu_init();
\t}
"""

# One generated source file per stage: the reference file at that point in the
# series (renamed and with the guard removed; see the file header for details).
GPU_C_P0 = r"""/*
 * HAKIOS-LAFA-GPU: Adreno 840 bring-up for the realme GT8 Pro (lafa), ported from
 * data-a-live (Xiaomi 17 Pro / pandora, same SoC: SM8850 / Adreno 840 v2 / gen8),
 * which brought the same GPU up on the same xnu-8796 under iOS 16 on 2026-10-24.
 * Reference: data-a-live/xnu/patches/0162, APSL-2.0 (kernel changes of that
 * project; see refs/data-a-live/LICENSE). Facts (GPU/GMU/GPUCC/SMMU addresses,
 * chip id 0x44050a01, speed bin 0xfc OPP table, GMU frequency table, cmd-db,
 * SMMU ACTLR 0x32b, stream 5) were checked against phone/lafa.dts and match.
 *
 * What changed for this port (docs/GPU-PORT-PLAN.md has the whole table):
 *   - the reference's `#if defined(PANDORA)` guard is gone: this tree's machine
 *     config is BCM2837/HAKIOS, so SWEET/FUXI/PANDORA guards are never defined
 *     and guarded code would be compiled out (docs/kernel-patch-gap.md section 7);
 *   - identifiers and log prefix PANDORA -> LAFA, boot-arg pandora_gpu -> lafa_gpu;
 *   - the two helpers the reference borrows from its ADSP driver are inlined at
 *     the end of this file, so it depends on bsd/kern only:
 *       lafa_scm_call() = pandora_scm_call() from bsd/dev/pandora_adsp.c;
 *       lafa_fw_read()  = STUB (see "firmware pack" section at the bottom).
 * Everything else (registers, sequences, tables) is the reference's code.
 * HAKIOS-LAFA-GPU-STAGE: p0
 */

/*
 * LAFA Adreno 840 bring-up (docs/GPU_PLAN.md, docs/GPU_PORT_MAP.md), boot-arg lafa_gpu=N.
 *
 * Level 1 (patch 0162): read only, nothing is written. A block is read only when the one it
 * hangs off is powered and clocked, because reading GPUCC, the GPU SMMU or the GMU while
 * their supply or clock is off can stall the bus and reset the phone:
 *   GCC (always on)
 *   -> GPUCC, if gcc_gpu_cfg_ahb is enabled
 *   -> GPU SMMU, if the CX GDSC is on and the SMMU vote clock runs (one SMR/S2CR at a time)
 *   -> GMU state, if the CX GDSC is on and gpu_cc_ahb and gpu_cc_cx_gmu run.
 * cmd-db (shared memory, no clock) gives the RPMh resources the GMU votes will use.
 * Before each risky read a line goes to the log and the thread waits for the log thread
 * (every 3 s) to put it on disk, so a reset still shows how far it got.
 *
 * Addresses: mainline gcc-kaanapali.c / gpucc-kaanapali.c and the phone's device tree
 * (SM8850, "canoe"); GMU registers as in Linux a6xx/a8xx (GPU base + dword offset * 4).
 * The gating order follows UniXNU's sheng GpuPowerBoard.h (BSD-2-Clause-Patent); no code
 * is copied from it.
 */
#include <sys/param.h>
#include <sys/systm.h>
#include <kern/clock.h>
#include <kern/thread.h>
#include <kern/sched_prim.h>
#include <pexpert/pexpert.h>

extern kern_return_t thread_terminate(thread_t);
extern vm_offset_t ml_io_map(vm_offset_t, vm_size_t);
void lafa_gpu_init(void);

#define GCC_PA            0x00100000u
#define GCC_GPU_CFG_AHB   0x71004u     /* gcc_gpu_cfg_ahb_clk CBCR */
#define GCC_GEMNOC_GFX    0x71010u     /* gcc_gpu_gemnoc_gfx_clk CBCR */
#define GCC_GPLL0_VOTE    0x52000u     /* APCS PLL vote; bits 15/16: GPU votes */

#define GPUCC_PA          0x03d90000u
#define GPUCC_SIZE        0x9800u
#define GPUCC_PLL0        0x0000u
#define GPUCC_SMMU_VOTE   0x7000u      /* gpu_cc_..._smmu vote clock CBCR */
#define GPUCC_CX_GDSCR    0x9080u
#define GPUCC_CX_GDS_HW   0x9094u
#define GPUCC_AHB         0x90bcu
#define GPUCC_CX_GMU      0x90d4u
#define GPUCC_CXO         0x90e4u
#define GPUCC_HUB_CX_INT  0x90e8u
#define GPUCC_GMU_RCG     0x9318u
#define GPUCC_HUB_RCG     0x93f0u
#define GPUCC_SCAN_FIRST  0x9000u
#define GPUCC_SCAN_END    0x95ecu      /* regmap max_register 0x95e8 */

#define SMMU_PA           0x03da0000u  /* GR0 page */
#define SMMU_SCR0         0x000u
#define SMMU_ID0          0x020u
#define SMMU_ID1          0x024u
#define SMMU_ID2          0x028u
#define SMMU_SGFSR        0x048u
#define SMMU_SMR(n)       (0x800u + 4u * (n))
#define SMMU_S2CR(n)      (0xc00u + 4u * (n))

#define GPU_PA            0x03d00000u
#define GMU_PA            0x03d37000u  /* phone DT: gmu reg, 0x68000 */
#define GMU_SIZE          0x68000u
#define GMU_REG(dw)       (GPU_PA + 4u * (dw) - GMU_PA)

#define CMDDB_PA          0x81c60000u
#define CMDDB_SIZE        0x20000u

#define CBCR_CLK_OFF      (1u << 31)
#define CBCR_CLK_ENABLE   (1u << 0)
#define GDSCR_PWR_ON      (1u << 31)

static int gpu_chan;

static void
gpu_sleep(unsigned ms)
{
	uint64_t deadline;
	clock_interval_to_deadline(ms, NSEC_PER_MSEC, &deadline);
	(void)assert_wait_deadline(&gpu_chan, THREAD_UNINT, deadline);
	thread_block(THREAD_CONTINUE_NULL);
}

static uint32_t
gpu_rd(vm_offset_t b, uint32_t o)
{
	uint32_t v = *(volatile uint32_t *)(b + o);
	__asm__ volatile ("dmb oshld" ::: "memory");
	return v;
}

/* Log what comes next and let the log thread write it before the read happens. */
static void
gpu_step(const char *what)
{
	printf("LAFA GPU: next: %s\n", what);
	gpu_sleep(3500);
}

/* ---- cmd-db (same layout as pandora_adsp.c) ------------------------------------------- */

static vm_offset_t gpu_db;

static uint16_t
db16(uint32_t off)
{
	return (uint16_t)(gpu_rd(gpu_db, off & ~3u) >> (8u * (off & 3u)));
}

static int
cmddb_find(const char *res, uint32_t *addr, uint32_t *aux, uint32_t *auxlen)
{
	uint32_t key[2] = {0, 0};
	for (unsigned i = 0; i < 8 && res[i]; i++) {
		key[i / 4] |= (uint32_t)(uint8_t)res[i] << (8u * (i % 4));
	}
	for (unsigned i = 0; i < 8; i++) {
		uint32_t h = 8u + 16u * i;
		if (!db16(h)) {
			break;
		}
		uint32_t entries = 144 + db16(h + 2), data = 144 + db16(h + 4);
		unsigned count = db16(h + 6);
		for (unsigned j = 0; j < count && entries + 24 * (j + 1) <= CMDDB_SIZE; j++) {
			uint32_t e = entries + 24 * j;
			if (gpu_rd(gpu_db, e) == key[0] && gpu_rd(gpu_db, e + 4) == key[1]) {
				*addr = gpu_rd(gpu_db, e + 16);
				*auxlen = db16(e + 20);
				*aux = data + db16(e + 22);
				return 0;
			}
		}
	}
	return ENOENT;
}

static void
gpu_cmddb(void)
{
	static const char *const res[] = {
		"gfx.lvl", "mx.lvl", "cx.lvl", "gmxc.lvl", "mxc.lvl", "SH0", "MC0", "ACV", "CN0",
	};
	gpu_db = ml_io_map(CMDDB_PA, CMDDB_SIZE);
	if (!gpu_db) {
		printf("LAFA GPU: cmd-db not mapped\n");
		return;
	}
	for (unsigned i = 0; i < sizeof(res) / sizeof(res[0]); i++) {
		uint32_t addr, aux, auxlen;
		if (cmddb_find(res[i], &addr, &aux, &auxlen)) {
			printf("LAFA GPU: cmd-db %s: not found\n", res[i]);
			continue;
		}
		char line[160];
		int n = snprintf(line, sizeof(line), "LAFA GPU: cmd-db %s: addr %#x aux %u:", res[i],
		    addr, auxlen);
		for (uint32_t k = 0; k + 2 <= auxlen && k < 32 && n > 0 && (size_t)n < sizeof(line) - 6; k += 2) {
			n += snprintf(line + n, sizeof(line) - (size_t)n, " %x", db16(aux + k));
		}
		printf("%s\n", line);
	}
}

/* ---- level 1 ---------------------------------------------------------------------------- */

static void
gpu_dump(vm_offset_t b, uint32_t first, uint32_t end, const char *name)
{
	for (uint32_t o = first; o < end; o += 32) {
		uint32_t v[8] = {0};
		bool any = false;
		for (unsigned k = 0; k < 8 && o + 4 * k < end; k++) {
			v[k] = gpu_rd(b, o + 4 * k);
			any |= v[k] != 0;
		}
		if (any) {
			printf("LAFA GPU: %s %04x: %08x %08x %08x %08x %08x %08x %08x %08x\n", name, o,
			    v[0], v[1], v[2], v[3], v[4], v[5], v[6], v[7]);
		}
	}
}

static void
gpu_level1(void)
{
	/* GCC: always on. */
	vm_offset_t gcc71 = ml_io_map(GCC_PA + GCC_GPU_CFG_AHB - 0x4u, 0x1000);
	vm_offset_t gcc52 = ml_io_map(GCC_PA + GCC_GPLL0_VOTE, 0x1000);
	if (!gcc71 || !gcc52) {
		printf("LAFA GPU: GCC not mapped\n");
		return;
	}
	uint32_t cfg_ahb = gpu_rd(gcc71, 4), gemnoc = gpu_rd(gcc71, GCC_GEMNOC_GFX - GCC_GPU_CFG_AHB + 4);
	uint32_t gpll0 = gpu_rd(gcc52, 0);
	printf("LAFA GPU: GCC gpu_cfg_ahb %08x gemnoc_gfx %08x gpll0_vote %08x (gpu bits %u%u)\n",
	    cfg_ahb, gemnoc, gpll0, (gpll0 >> 16) & 1, (gpll0 >> 15) & 1);
	if (!(cfg_ahb & CBCR_CLK_ENABLE)) {
		printf("LAFA GPU: gpu_cfg_ahb not enabled: GPUCC not read\n");
		return;
	}

	/* GPUCC. */
	gpu_step("GPUCC");
	vm_offset_t cc = ml_io_map(GPUCC_PA, GPUCC_SIZE);
	if (!cc) {
		printf("LAFA GPU: GPUCC not mapped\n");
		return;
	}
	uint32_t gdscr = gpu_rd(cc, GPUCC_CX_GDSCR), smmu_vote = gpu_rd(cc, GPUCC_SMMU_VOTE);
	uint32_t ahb = gpu_rd(cc, GPUCC_AHB), cx_gmu = gpu_rd(cc, GPUCC_CX_GMU);
	printf("LAFA GPU: GPUCC cx_gdscr %08x hw %08x ahb %08x cx_gmu %08x cxo %08x hub_cx_int %08x "
	    "smmu_vote %08x\n", gdscr, gpu_rd(cc, GPUCC_CX_GDS_HW), ahb, cx_gmu, gpu_rd(cc, GPUCC_CXO),
	    gpu_rd(cc, GPUCC_HUB_CX_INT), smmu_vote);
	printf("LAFA GPU: GPUCC gmu_rcg %08x %08x hub_rcg %08x %08x\n", gpu_rd(cc, GPUCC_GMU_RCG),
	    gpu_rd(cc, GPUCC_GMU_RCG + 4), gpu_rd(cc, GPUCC_HUB_RCG), gpu_rd(cc, GPUCC_HUB_RCG + 4));
	gpu_dump(cc, GPUCC_PLL0, GPUCC_PLL0 + 0x40, "GPUCC pll0");
	gpu_dump(cc, GPUCC_SCAN_FIRST, GPUCC_SCAN_END, "GPUCC");
	bool cx_on = gdscr & GDSCR_PWR_ON;

	/* GPU SMMU, GR0 page, one stream-match entry at a time. */
	if (!cx_on || (smmu_vote & CBCR_CLK_OFF)) {
		printf("LAFA GPU: CX %s, SMMU vote clock %s: SMMU not read\n", cx_on ? "on" : "off",
		    (smmu_vote & CBCR_CLK_OFF) ? "off" : "on");
	} else {
		gpu_step("GPU SMMU GR0 ID registers");
		vm_offset_t smmu = ml_io_map(SMMU_PA, 0x1000);
		uint32_t id0 = smmu ? gpu_rd(smmu, SMMU_ID0) : 0;
		if (smmu) {
			printf("LAFA GPU: SMMU sCR0 %08x ID0 %08x ID1 %08x ID2 %08x sGFSR %08x\n",
			    gpu_rd(smmu, SMMU_SCR0), id0, gpu_rd(smmu, SMMU_ID1), gpu_rd(smmu, SMMU_ID2),
			    gpu_rd(smmu, SMMU_SGFSR));
			unsigned nsmr = MIN(id0 & 0xffu, 128u), valid = 0;
			for (unsigned i = 0; i < nsmr; i++) {
				if (i % 16 == 0) {
					char what[48];
					snprintf(what, sizeof(what), "SMMU SMR/S2CR %u..%u of %u", i, MIN(i + 15, nsmr - 1), nsmr);
					gpu_step(what);
				}
				uint32_t smr = gpu_rd(smmu, SMMU_SMR(i));
				uint32_t s2cr = gpu_rd(smmu, SMMU_S2CR(i));
				if (smr & (1u << 31)) {
					valid++;
					printf("LAFA GPU: SMMU SMR[%u] %08x (id %#x mask %#x) S2CR %08x\n", i, smr,
					    smr & 0xffffu, (smr >> 16) & 0x7fffu, s2cr);
				}
			}
			printf("LAFA GPU: SMMU %u of %u stream-match entries valid\n", valid, nsmr);
		}
	}

	/* GMU state. */
	if (!cx_on || (ahb & CBCR_CLK_OFF) || (cx_gmu & CBCR_CLK_OFF)) {
		printf("LAFA GPU: CX %s, gpu_cc_ahb %s, cx_gmu %s: GMU not read\n", cx_on ? "on" : "off",
		    (ahb & CBCR_CLK_OFF) ? "off" : "on", (cx_gmu & CBCR_CLK_OFF) ? "off" : "on");
		return;
	}
	gpu_step("GMU state registers");
	vm_offset_t gmu = ml_io_map(GMU_PA, GMU_SIZE);
	if (!gmu) {
		printf("LAFA GPU: GMU window not mapped\n");
		return;
	}
	printf("LAFA GPU: GMU cm3_sysreset %08x fw_init_result %08x hfi_ctrl_status %08x "
	    "gfx_pwr_clk_status %08x rpmh_power_state %08x ao_host_irq %08x\n",
	    gpu_rd(gmu, GMU_REG(0x1f800)), gpu_rd(gmu, GMU_REG(0x1f81c)), gpu_rd(gmu, GMU_REG(0x1f980)),
	    gpu_rd(gmu, GMU_REG(0x1f7e8)), gpu_rd(gmu, GMU_REG(0x1f7e9)), gpu_rd(gmu, GMU_REG(0x23b05)));
	printf("LAFA GPU: RSCC status %08x CX_MISC tcm_ret %08x\n",
	    gpu_rd(gmu, 0x03d50000u + 0x101u * 4 - GMU_PA), gpu_rd(gmu, 0x03d9e000u + 0x39u * 4 - GMU_PA));
}

static void
gpu_thread(void *arg, wait_result_t result)
{
	int level = 0;
	(void)arg;
	(void)result;
	(void)PE_parse_boot_argn("lafa_gpu", &level, sizeof(level));
	printf("LAFA GPU: level %d (1 = read only)\n", level);
	gpu_cmddb();
	gpu_level1();
	printf("LAFA GPU: done\n");
	(void)thread_terminate(current_thread());
	thread_block(THREAD_CONTINUE_NULL);
}

void
lafa_gpu_init(void)
{
	thread_t thread;
	int level = 0;
	(void)PE_parse_boot_argn("lafa_gpu", &level, sizeof(level));
	if (level <= 0) {
		return;
	}
	if (kernel_thread_start(gpu_thread, NULL, &thread) == KERN_SUCCESS) {
		thread_deallocate(thread);
	}
}
"""

GPU_C_P1 = r"""/*
 * HAKIOS-LAFA-GPU: Adreno 840 bring-up for the realme GT8 Pro (lafa), ported from
 * data-a-live (Xiaomi 17 Pro / pandora, same SoC: SM8850 / Adreno 840 v2 / gen8),
 * which brought the same GPU up on the same xnu-8796 under iOS 16 on 2026-10-24.
 * Reference: data-a-live/xnu/patches/0162, 0163, 0164, 0165, 0166, 0167, 0168, APSL-2.0 (kernel changes of that
 * project; see refs/data-a-live/LICENSE). Facts (GPU/GMU/GPUCC/SMMU addresses,
 * chip id 0x44050a01, speed bin 0xfc OPP table, GMU frequency table, cmd-db,
 * SMMU ACTLR 0x32b, stream 5) were checked against phone/lafa.dts and match.
 *
 * What changed for this port (docs/GPU-PORT-PLAN.md has the whole table):
 *   - the reference's `#if defined(PANDORA)` guard is gone: this tree's machine
 *     config is BCM2837/HAKIOS, so SWEET/FUXI/PANDORA guards are never defined
 *     and guarded code would be compiled out (docs/kernel-patch-gap.md section 7);
 *   - identifiers and log prefix PANDORA -> LAFA, boot-arg pandora_gpu -> lafa_gpu;
 *   - the two helpers the reference borrows from its ADSP driver are inlined at
 *     the end of this file, so it depends on bsd/kern only:
 *       lafa_scm_call() = pandora_scm_call() from bsd/dev/pandora_adsp.c;
 *       lafa_fw_read()  = STUB (see "firmware pack" section at the bottom).
 * Everything else (registers, sequences, tables) is the reference's code.
 * HAKIOS-LAFA-GPU-STAGE: p1
 */

/*
 * LAFA Adreno 840 bring-up (docs/GPU_PLAN.md, docs/GPU_PORT_MAP.md), boot-arg lafa_gpu=N.
 *
 * Level 1 (patch 0162): read only, nothing is written. A block is read only when the one it
 * hangs off is powered and clocked, because reading GPUCC, the GPU SMMU or the GMU while
 * their supply or clock is off can stall the bus and reset the phone:
 *   GCC (always on)
 *   -> GPUCC, if gcc_gpu_cfg_ahb is enabled
 *   -> GPU SMMU, if the CX GDSC is on and the SMMU vote clock runs (one SMR/S2CR at a time)
 *   -> GMU state, if the CX GDSC is on and gpu_cc_ahb and gpu_cc_cx_gmu run.
 * cmd-db (shared memory, no clock) gives the RPMh resources the GMU votes will use.
 * Before each risky read a line goes to the log and the thread waits for the log thread
 * (every 3 s) to put it on disk, so a reset still shows how far it got.
 *
 * Level 2 (patch 0163): after the level 1 reads, power the CX side the way Linux gdsc.c and
 * clk-branch.c do (gpu1 log: fastboot leaves the CX GDSC collapsed, wait values and
 * RETAIN_FF already set): clear SW_COLLAPSE in the CX GDSCR and poll PWR_ON in its
 * gds_hw_ctrl; enable the SMMU vote clock and gpu_cc_ahb and poll CLK_OFF; then the level 1
 * SMMU and GMU reads again under the same gating. The GMU clocks stay off (level 3).
 * (gpu2 log: CX on, all 24 SMRs free, GMU held in reset and idle, GMU clock on XO.)
 *
 * Level 3 (patch 0164): what Linux and KGSL gen8 do between the GMU clocks and the GMU
 * boot, without PLL0 (the GMU keeps its 19.2 MHz XO clock for now): the GPU votes on
 * GPLL0 (GCC 0x52000 bits 15/16), then SCM GPU_INIT_REGS (SIP svc 0x28 cmd 1, one
 * argument: ALWAYS_EN | TSENSE_EN = 0x9, bits from include/linux/firmware/qcom/qcom_scm.h),
 * after asking whether the call exists; then GPUCC and the GMU state are read again.
 * (gpu3 log: the call exists and returns 0.)
 *
 * Level 4 (patch 0165, "4a"): the GMU's own SMMU context on the GPU SMMU, the GMU still held
 * in reset. Five physically contiguous buffers at Linux's fixed GMU addresses (a6xx_gmu_init:
 * icache 0x4000 16 MiB-16 KiB, dummy 0x60000000, log and hfi after it, debug 0x60400000),
 * native 4 KiB stage-1 tables built by UniXNU's ArmSmmu4K (MIT, bsd/dev/adreno/), ACTLR 0x32b
 * from the phone's DT for the GMU stream, the context programmed, read back and enabled by
 * ArmSmmu4K, then stream ID 5 routed to it through a free stream-match slot.
 * (gpu4 log: context enabled and read back, slot 2 = SID 5 -> bank 1, no fault.)
 *
 * Level 5 (patch 0166, "4b"): the GMU cold start of Linux a6xx_gmu_fw_start() on the a8xx
 * path (drivers/gpu/drm/msm/adreno/a6xx_gmu.c), checked line by line against that source:
 * FAL veto, firmware blocks (gen80200_gmu.bin from the pinned pack) into ITCM/DTCM registers
 * and the icache/dummy buffers, HFI queue table (a6xx_hfi_init), FW_INIT_RESULT/BOOT_CONFIG/
 * HFI table/AHB fence/CM3_CFG/GENERAL_10 chip id/GENERAL_8 log, a840 GBIF (a6xx_catalog.c),
 * MRC_GBIF_QOS_CTRL, power config, then a6xx_gmu_start (reset release, FW_INIT_RESULT poll)
 * and a6xx_gmu_hfi_start (HFI_CTRL_INIT, HFI_CTRL_STATUS poll). No HFI message is sent yet.
 * (gpu5 log: FW_INIT_RESULT 0x100, HFI ready, the GMU writes its log buffer.)
 *
 * Level 6 (patch 0167, "4c" first message): the HFI transport of a6xx_hfi.c (queue write with
 * 0xfafafafa padding to 4 dwords, doorbell, MSGQ poll, response read with sequence match;
 * plus cache maintenance, since the CPU maps the hfi buffer cacheable and the GMU does not)
 * and the a8xx perf table HFI_H2F_MSG_TABLE (a8xx_hfi_send_perf_table): GPU levels of the
 * phone's speed bin 0xfc and the GMU frequency table from its DT, votes built as
 * a6xx_gmu_rpmh_arc_votes_init / a6xx_gmu_rpmh_dep_votes_init from cmd-db's level lists.
 * (gpu6 log: the GMU acked the perf table, error 0.)
 *
 * Level 7 (patch 0168): the rest of a6xx_hfi_start: the bandwidth table HFI_H2F_MSG_BW_TABLE
 * (a6xx_generate_bw_table with a6xx_gmu_rpmh_bw_votes_init's BCM votes for a840's SH0/MC0/ACV,
 * CN0 for the CX path; the levels are the phone DT's qcom,bus-table-ddr, as KGSL builds them),
 * then HFI_H2F_MSG_CORE_FW_START and HFI_H2F_MSG_START. ACD and IFPC stay off.
 *
 * Addresses: mainline gcc-kaanapali.c / gpucc-kaanapali.c and the phone's device tree
 * (SM8850, "canoe"); GMU registers as in Linux a6xx/a8xx (GPU base + dword offset * 4).
 * The gating order follows UniXNU's sheng GpuPowerBoard.h (BSD-2-Clause-Patent); no code
 * is copied from it.
 */
#include <sys/param.h>
#include <sys/systm.h>
#include <kern/clock.h>
#include <kern/thread.h>
#include <kern/sched_prim.h>
#include <pexpert/pexpert.h>
#include <vm/pmap.h>
#include <vm/vm_kern.h>
#include <arm/caches_internal.h>
#include <kern/kalloc.h>
#include "adreno/ArmSmmu4KStreams.h"
#include "adreno/ArmSmmu4KMmio.h"

extern kern_return_t thread_terminate(thread_t);
extern ppnum_t pmap_find_phys(pmap_t pmap, addr64_t va);
/* HAKIOS-LAFA-GPU: the firmware-pack reader is stubbed below (P1b precondition). */
static int lafa_fw_read(uint64_t off, void *dst, uint64_t len);
extern vm_offset_t ml_io_map(vm_offset_t, vm_size_t);
/* HAKIOS-LAFA-GPU: SCM helper, inlined below from bsd/dev/pandora_adsp.c (APSL-2.0). */
static void lafa_scm_call(uint64_t fn, uint64_t arginfo, uint64_t x2, uint64_t x3,
    uint64_t *a0, uint64_t *a1);
void lafa_gpu_init(void);

#define SCM_FN(svc, cmd)  ((1ULL << 30) | (2ULL << 24) | (((uint64_t)(svc) & 0xff) << 8) | ((cmd) & 0xff))
#define SCM_ARGS(n)       ((uint64_t)(n) & 0xf)
#define SCM_SVC_GPU       0x28u
#define SCM_GPU_INIT_REGS 0x01u
#define GPU_ALWAYS_EN_REQ (1u << 0)
#define GPU_TSENSE_EN_REQ (1u << 3)

#define GCC_PA            0x00100000u
#define GCC_GPU_CFG_AHB   0x71004u     /* gcc_gpu_cfg_ahb_clk CBCR */
#define GCC_GEMNOC_GFX    0x71010u     /* gcc_gpu_gemnoc_gfx_clk CBCR */
#define GCC_GPLL0_VOTE    0x52000u     /* APCS PLL vote; bits 15/16: GPU votes */

#define GPUCC_PA          0x03d90000u
#define GPUCC_SIZE        0x9800u
#define GPUCC_PLL0        0x0000u
#define GPUCC_SMMU_VOTE   0x7000u      /* gpu_cc_..._smmu vote clock CBCR */
#define GPUCC_CX_GDSCR    0x9080u
#define GPUCC_CX_GDS_HW   0x9094u
#define GPUCC_AHB         0x90bcu
#define GPUCC_CX_GMU      0x90d4u
#define GPUCC_CXO         0x90e4u
#define GPUCC_HUB_CX_INT  0x90e8u
#define GPUCC_GMU_RCG     0x9318u
#define GPUCC_HUB_RCG     0x93f0u
#define GPUCC_SCAN_FIRST  0x9000u
#define GPUCC_SCAN_END    0x95ecu      /* regmap max_register 0x95e8 */

#define SMMU_PA           0x03da0000u  /* GR0 page */
#define SMMU_SCR0         0x000u
#define SMMU_ID0          0x020u
#define SMMU_ID1          0x024u
#define SMMU_ID2          0x028u
#define SMMU_SGFSR        0x048u
#define SMMU_SMR(n)       (0x800u + 4u * (n))
#define SMMU_S2CR(n)      (0xc00u + 4u * (n))

#define GPU_PA            0x03d00000u
#define GMU_PA            0x03d37000u  /* phone DT: gmu reg, 0x68000 */
#define GMU_SIZE          0x68000u
#define GMU_REG(dw)       (GPU_PA + 4u * (dw) - GMU_PA)

#define CMDDB_PA          0x81c60000u
#define CMDDB_SIZE        0x20000u

#define CBCR_CLK_OFF      (1u << 31)
#define CBCR_CLK_ENABLE   (1u << 0)
#define GDSCR_PWR_ON      (1u << 31)

static int gpu_chan;

static void
gpu_sleep(unsigned ms)
{
	uint64_t deadline;
	clock_interval_to_deadline(ms, NSEC_PER_MSEC, &deadline);
	(void)assert_wait_deadline(&gpu_chan, THREAD_UNINT, deadline);
	thread_block(THREAD_CONTINUE_NULL);
}

static uint32_t
gpu_rd(vm_offset_t b, uint32_t o)
{
	uint32_t v = *(volatile uint32_t *)(b + o);
	__asm__ volatile ("dmb oshld" ::: "memory");
	return v;
}

/* Log what comes next and let the log thread write it before the read happens. */
static void
gpu_step(const char *what)
{
	printf("LAFA GPU: next: %s\n", what);
	gpu_sleep(3500);
}

/* ---- cmd-db (same layout as pandora_adsp.c) ------------------------------------------- */

static vm_offset_t gpu_db;

static uint16_t
db16(uint32_t off)
{
	return (uint16_t)(gpu_rd(gpu_db, off & ~3u) >> (8u * (off & 3u)));
}

static int
cmddb_find(const char *res, uint32_t *addr, uint32_t *aux, uint32_t *auxlen)
{
	uint32_t key[2] = {0, 0};
	for (unsigned i = 0; i < 8 && res[i]; i++) {
		key[i / 4] |= (uint32_t)(uint8_t)res[i] << (8u * (i % 4));
	}
	for (unsigned i = 0; i < 8; i++) {
		uint32_t h = 8u + 16u * i;
		if (!db16(h)) {
			break;
		}
		uint32_t entries = 144 + db16(h + 2), data = 144 + db16(h + 4);
		unsigned count = db16(h + 6);
		for (unsigned j = 0; j < count && entries + 24 * (j + 1) <= CMDDB_SIZE; j++) {
			uint32_t e = entries + 24 * j;
			if (gpu_rd(gpu_db, e) == key[0] && gpu_rd(gpu_db, e + 4) == key[1]) {
				*addr = gpu_rd(gpu_db, e + 16);
				*auxlen = db16(e + 20);
				*aux = data + db16(e + 22);
				return 0;
			}
		}
	}
	return ENOENT;
}

static void
gpu_cmddb(void)
{
	static const char *const res[] = {
		"gfx.lvl", "mx.lvl", "cx.lvl", "gmxc.lvl", "mxc.lvl", "SH0", "MC0", "ACV", "CN0",
	};
	gpu_db = ml_io_map(CMDDB_PA, CMDDB_SIZE);
	if (!gpu_db) {
		printf("LAFA GPU: cmd-db not mapped\n");
		return;
	}
	for (unsigned i = 0; i < sizeof(res) / sizeof(res[0]); i++) {
		uint32_t addr, aux, auxlen;
		if (cmddb_find(res[i], &addr, &aux, &auxlen)) {
			printf("LAFA GPU: cmd-db %s: not found\n", res[i]);
			continue;
		}
		char line[160];
		int n = snprintf(line, sizeof(line), "LAFA GPU: cmd-db %s: addr %#x aux %u:", res[i],
		    addr, auxlen);
		for (uint32_t k = 0; k + 2 <= auxlen && k < 32 && n > 0 && (size_t)n < sizeof(line) - 6; k += 2) {
			n += snprintf(line + n, sizeof(line) - (size_t)n, " %x", db16(aux + k));
		}
		printf("%s\n", line);
	}
}

/* ---- level 1 ---------------------------------------------------------------------------- */

static void
gpu_dump(vm_offset_t b, uint32_t first, uint32_t end, const char *name)
{
	for (uint32_t o = first; o < end; o += 32) {
		uint32_t v[8] = {0};
		bool any = false;
		for (unsigned k = 0; k < 8 && o + 4 * k < end; k++) {
			v[k] = gpu_rd(b, o + 4 * k);
			any |= v[k] != 0;
		}
		if (any) {
			printf("LAFA GPU: %s %04x: %08x %08x %08x %08x %08x %08x %08x %08x\n", name, o,
			    v[0], v[1], v[2], v[3], v[4], v[5], v[6], v[7]);
		}
	}
}

static void
gpu_wr(vm_offset_t b, uint32_t o, uint32_t v)
{
	__asm__ volatile ("dmb oshst" ::: "memory");
	*(volatile uint32_t *)(b + o) = v;
	__asm__ volatile ("dsb osh" ::: "memory");
}

/* Poll until (reg & mask) == want, at most us microseconds; returns the last value read. */
static uint32_t
gpu_poll(vm_offset_t b, uint32_t o, uint32_t mask, uint32_t want, unsigned us, bool *ok)
{
	uint32_t v = gpu_rd(b, o);
	for (unsigned t = 0; (v & mask) != want && t < us; t += 10) {
		delay(10);
		v = gpu_rd(b, o);
	}
	*ok = (v & mask) == want;
	return v;
}

static vm_offset_t gpu_cc;

/* GCC (always on), then GPUCC if gcc_gpu_cfg_ahb is enabled. False: GPUCC not readable. */
static bool
gpu_read_cc(bool full)
{
	vm_offset_t gcc71 = ml_io_map(GCC_PA + GCC_GPU_CFG_AHB - 0x4u, 0x1000);
	vm_offset_t gcc52 = ml_io_map(GCC_PA + GCC_GPLL0_VOTE, 0x1000);
	if (!gcc71 || !gcc52) {
		printf("LAFA GPU: GCC not mapped\n");
		return false;
	}
	uint32_t cfg_ahb = gpu_rd(gcc71, 4), gemnoc = gpu_rd(gcc71, GCC_GEMNOC_GFX - GCC_GPU_CFG_AHB + 4);
	uint32_t gpll0 = gpu_rd(gcc52, 0);
	printf("LAFA GPU: GCC gpu_cfg_ahb %08x gemnoc_gfx %08x gpll0_vote %08x (gpu bits %u%u)\n",
	    cfg_ahb, gemnoc, gpll0, (gpll0 >> 16) & 1, (gpll0 >> 15) & 1);
	if (!(cfg_ahb & CBCR_CLK_ENABLE)) {
		printf("LAFA GPU: gpu_cfg_ahb not enabled: GPUCC not read\n");
		return false;
	}
	if (!gpu_cc) {
		gpu_step("GPUCC");
		gpu_cc = ml_io_map(GPUCC_PA, GPUCC_SIZE);
		if (!gpu_cc) {
			printf("LAFA GPU: GPUCC not mapped\n");
			return false;
		}
	}
	vm_offset_t cc = gpu_cc;
	printf("LAFA GPU: GPUCC cx_gdscr %08x hw %08x ahb %08x cx_gmu %08x cxo %08x hub_cx_int %08x "
	    "smmu_vote %08x\n", gpu_rd(cc, GPUCC_CX_GDSCR), gpu_rd(cc, GPUCC_CX_GDS_HW), gpu_rd(cc, GPUCC_AHB),
	    gpu_rd(cc, GPUCC_CX_GMU), gpu_rd(cc, GPUCC_CXO), gpu_rd(cc, GPUCC_HUB_CX_INT),
	    gpu_rd(cc, GPUCC_SMMU_VOTE));
	printf("LAFA GPU: GPUCC gmu_rcg %08x %08x hub_rcg %08x %08x\n", gpu_rd(cc, GPUCC_GMU_RCG),
	    gpu_rd(cc, GPUCC_GMU_RCG + 4), gpu_rd(cc, GPUCC_HUB_RCG), gpu_rd(cc, GPUCC_HUB_RCG + 4));
	if (full) {
		gpu_dump(cc, GPUCC_PLL0, GPUCC_PLL0 + 0x40, "GPUCC pll0");
		gpu_dump(cc, GPUCC_SMMU_VOTE, GPUCC_SMMU_VOTE + 0x100, "GPUCC");
		gpu_dump(cc, GPUCC_SCAN_FIRST, GPUCC_SCAN_END, "GPUCC");
	}
	return true;
}

static bool
gpu_cx_on(void)
{
	return gpu_rd(gpu_cc, GPUCC_CX_GDSCR) & GDSCR_PWR_ON;
}

/* GPU SMMU, GR0 page, one stream-match entry at a time; only with CX on and its clock running. */
static void
gpu_read_smmu(void)
{
	uint32_t smmu_vote = gpu_rd(gpu_cc, GPUCC_SMMU_VOTE);
	bool cx_on = gpu_cx_on();
	if (!cx_on || (smmu_vote & CBCR_CLK_OFF)) {
		printf("LAFA GPU: CX %s, SMMU vote clock %s: SMMU not read\n", cx_on ? "on" : "off",
		    (smmu_vote & CBCR_CLK_OFF) ? "off" : "on");
		return;
	}
	gpu_step("GPU SMMU GR0 ID registers");
	vm_offset_t smmu = ml_io_map(SMMU_PA, 0x1000);
	if (!smmu) {
		printf("LAFA GPU: SMMU not mapped\n");
		return;
	}
	uint32_t id0 = gpu_rd(smmu, SMMU_ID0);
	printf("LAFA GPU: SMMU sCR0 %08x ID0 %08x ID1 %08x ID2 %08x sGFSR %08x\n",
	    gpu_rd(smmu, SMMU_SCR0), id0, gpu_rd(smmu, SMMU_ID1), gpu_rd(smmu, SMMU_ID2),
	    gpu_rd(smmu, SMMU_SGFSR));
	unsigned nsmr = MIN(id0 & 0xffu, 128u), valid = 0;
	for (unsigned i = 0; i < nsmr; i++) {
		if (i % 16 == 0) {
			char what[48];
			snprintf(what, sizeof(what), "SMMU SMR/S2CR %u..%u of %u", i, MIN(i + 15, nsmr - 1), nsmr);
			gpu_step(what);
		}
		uint32_t smr = gpu_rd(smmu, SMMU_SMR(i));
		uint32_t s2cr = gpu_rd(smmu, SMMU_S2CR(i));
		if (smr & (1u << 31)) {
			valid++;
			printf("LAFA GPU: SMMU SMR[%u] %08x (id %#x mask %#x) S2CR %08x\n", i, smr,
			    smr & 0xffffu, (smr >> 16) & 0x7fffu, s2cr);
		}
	}
	printf("LAFA GPU: SMMU %u of %u stream-match entries valid\n", valid, nsmr);
}

/* GMU state; only with CX on and gpu_cc_ahb and cx_gmu running. */
static void
gpu_read_gmu(void)
{
	uint32_t ahb = gpu_rd(gpu_cc, GPUCC_AHB), cx_gmu = gpu_rd(gpu_cc, GPUCC_CX_GMU);
	bool cx_on = gpu_cx_on();
	if (!cx_on || (ahb & CBCR_CLK_OFF) || (cx_gmu & CBCR_CLK_OFF)) {
		printf("LAFA GPU: CX %s, gpu_cc_ahb %s, cx_gmu %s: GMU not read\n", cx_on ? "on" : "off",
		    (ahb & CBCR_CLK_OFF) ? "off" : "on", (cx_gmu & CBCR_CLK_OFF) ? "off" : "on");
		return;
	}
	gpu_step("GMU state registers");
	vm_offset_t gmu = ml_io_map(GMU_PA, GMU_SIZE);
	if (!gmu) {
		printf("LAFA GPU: GMU window not mapped\n");
		return;
	}
	printf("LAFA GPU: GMU cm3_sysreset %08x fw_init_result %08x hfi_ctrl_status %08x "
	    "gfx_pwr_clk_status %08x rpmh_power_state %08x ao_host_irq %08x\n",
	    gpu_rd(gmu, GMU_REG(0x1f800)), gpu_rd(gmu, GMU_REG(0x1f81c)), gpu_rd(gmu, GMU_REG(0x1f980)),
	    gpu_rd(gmu, GMU_REG(0x1f7e8)), gpu_rd(gmu, GMU_REG(0x1f7e9)), gpu_rd(gmu, GMU_REG(0x23b05)));
	printf("LAFA GPU: RSCC status %08x CX_MISC tcm_ret %08x\n",
	    gpu_rd(gmu, 0x03d50000u + 0x101u * 4 - GMU_PA), gpu_rd(gmu, 0x03d9e000u + 0x39u * 4 - GMU_PA));
}

/* Enable a branch clock (CBCR bit 0) and wait for CLK_OFF to clear. */
static bool
gpu_branch_on(uint32_t cbcr, const char *name)
{
	bool ok;
	uint32_t v = gpu_rd(gpu_cc, cbcr);
	if (!(v & CBCR_CLK_OFF)) {
		printf("LAFA GPU: %s already running (%08x)\n", name, v);
		return true;
	}
	gpu_wr(gpu_cc, cbcr, v | CBCR_CLK_ENABLE);
	v = gpu_poll(gpu_cc, cbcr, CBCR_CLK_OFF, 0, 500, &ok);
	printf("LAFA GPU: %s on: %08x %s\n", name, v, ok ? "running" : "STILL OFF");
	return ok;
}

/* Level 2: CX GDSC on (gdsc.c: clear SW_COLLAPSE, poll PWR_ON in gds_hw_ctrl), clocks on. */
static bool
gpu_level2(void)
{
	bool ok;
	uint32_t g = gpu_rd(gpu_cc, GPUCC_CX_GDSCR);
	if (g & GDSCR_PWR_ON) {
		printf("LAFA GPU: CX GDSC already on (%08x)\n", g);
	} else {
		gpu_step("CX GDSC on (clear SW_COLLAPSE)");
		gpu_wr(gpu_cc, GPUCC_CX_GDSCR, g & ~1u);
		uint32_t hw = gpu_poll(gpu_cc, GPUCC_CX_GDS_HW, GDSCR_PWR_ON, GDSCR_PWR_ON, 1000, &ok);
		printf("LAFA GPU: CX GDSC: gdscr %08x hw %08x %s\n", gpu_rd(gpu_cc, GPUCC_CX_GDSCR), hw,
		    ok ? "on" : "DID NOT TURN ON");
		if (!ok) {
			return false;
		}
	}
	gpu_step("gpu_cc_ahb and SMMU vote clock on");
	bool a = gpu_branch_on(GPUCC_AHB, "gpu_cc_ahb");
	bool s = gpu_branch_on(GPUCC_SMMU_VOTE, "SMMU vote clock");
	return a && s;
}

/* Level 3: GPLL0 votes for the GPU, then SCM GPU_INIT_REGS. */
static bool
gpu_level3(void)
{
	vm_offset_t gcc52 = ml_io_map(GCC_PA + GCC_GPLL0_VOTE, 0x1000);
	if (!gcc52) {
		printf("LAFA GPU: GCC not mapped\n");
		return false;
	}
	gpu_step("GPLL0 votes for the GPU (GCC 0x52000 bits 15/16)");
	uint32_t v = gpu_rd(gcc52, 0);
	gpu_wr(gcc52, 0, v | (1u << 15) | (1u << 16));
	delay(50);
	printf("LAFA GPU: gpll0_vote %08x -> %08x\n", v, gpu_rd(gcc52, 0));

	uint64_t a0, a1;
	uint64_t id = (2ULL << 24) | (SCM_SVC_GPU << 8) | SCM_GPU_INIT_REGS;
	lafa_scm_call(SCM_FN(6, 1), SCM_ARGS(1), id, 0, &a0, &a1);
	printf("LAFA GPU: SCM is_call_avail(gpu, init_regs) -> a0 %#llx a1 %#llx\n", a0, a1);
	gpu_step("SCM GPU_INIT_REGS (ALWAYS_EN | TSENSE_EN)");
	lafa_scm_call(SCM_FN(SCM_SVC_GPU, SCM_GPU_INIT_REGS), SCM_ARGS(1),
	    GPU_ALWAYS_EN_REQ | GPU_TSENSE_EN_REQ, 0, &a0, &a1);
	printf("LAFA GPU: SCM GPU_INIT_REGS(%#x) -> a0 %#llx a1 %#llx\n",
	    GPU_ALWAYS_EN_REQ | GPU_TSENSE_EN_REQ, a0, a1);
	return a0 == 0;
}

/* ---- level 4a: the GMU's SMMU context ------------------------------------------------- */

#define SMMU_SIZE         0x40000u     /* DT kgsl-smmu reg length: 32 global + 32 context pages */
#define GMU_SID           5u           /* DT gmu iommus = <&kgsl_smmu 0x5 0x0> */
#define GMU_ACTLR         0x32bu       /* DT qcom,actlr for the GPU SMMU's streams */
#define GMU_BANK          1u
#define GMU_ASID          1u
#define GMU_SLOT          2u
#define GMU_TABLE_PAGES   64u

struct gmu_buf {
	const char *name;
	uint64_t iova, bytes;
	unsigned perm;
	vm_offset_t va;
	uint64_t pa;
};

/* Linux a6xx_gmu_init / a6xx_gmu_memory_alloc for a8xx, sorted by GMU address. */
static struct gmu_buf gmu_bufs[] = {
	{ "icache", 0x00004000u, 0xffc000u, ArmSmmu4KRead | ArmSmmu4KWrite | ArmSmmu4KExecute | ArmSmmu4KPrivileged, 0, 0 },
	{ "dummy", 0x60000000u, 0x4000u, ArmSmmu4KRead | ArmSmmu4KWrite, 0, 0 },
	{ "log", 0x60004000u, 0x4000u, ArmSmmu4KRead | ArmSmmu4KWrite, 0, 0 },
	{ "hfi", 0x60008000u, 0x4000u, ArmSmmu4KRead | ArmSmmu4KWrite, 0, 0 },
	{ "debug", 0x60400000u, 0x7000u, ArmSmmu4KRead | ArmSmmu4KWrite, 0, 0 },
};
#define GMU_NBUFS (sizeof(gmu_bufs) / sizeof(gmu_bufs[0]))

static ArmSmmu4KMmio gmu_mmio;
static ArmSmmu4KIo gmu_io;
static ArmSmmu4KConfig gmu_tcfg;
static ArmSmmu4KResult gmu_tables;
static ArmSmmu4KContextConfig gmu_ctx;
static ArmSmmu4KProgramResult gmu_prog;
static ArmSmmu4KStreamState gmu_streams;
static ArmSmmu4KStreamResult gmu_sres;

/* Physically contiguous, zeroed, wired for good; returns the kernel address and fills *pa. */
static vm_offset_t
gpu_contig(uint64_t bytes, uint64_t *pa)
{
	vm_offset_t va = 0;
	if (kmem_alloc_contig(kernel_map, &va, (vm_size_t)bytes, PAGE_MASK, 0, 0,
	    KMA_DATA | KMA_ZERO | KMA_PERMANENT, VM_KERN_MEMORY_IOKIT) != KERN_SUCCESS) {
		return 0;
	}
	*pa = ptoa_64(pmap_find_phys(kernel_pmap, (addr64_t)va));
	/* The SMMU walks the tables and the GMU reads the buffers non-cacheably. */
	clean_dcache64((addr64_t)*pa, (unsigned)bytes, TRUE);
	return va;
}

static bool
gpu_level4a(void)
{
	/* Memory. */
	for (unsigned i = 0; i < GMU_NBUFS; i++) {
		struct gmu_buf *b = &gmu_bufs[i];
		b->va = gpu_contig(b->bytes, &b->pa);
		if (!b->va) {
			printf("LAFA GPU: GMU %s: no %#llx contiguous bytes\n", b->name, b->bytes);
			return false;
		}
		printf("LAFA GPU: GMU %s: iova %#llx bytes %#llx pa %#llx\n", b->name, b->iova, b->bytes, b->pa);
	}
	uint64_t tpa;
	vm_offset_t tva = gpu_contig(GMU_TABLE_PAGES * 0x1000ull, &tpa);
	if (!tva) {
		printf("LAFA GPU: GMU tables: no memory\n");
		return false;
	}

	/* SMMU window and what the context encoding needs from it. */
	vm_offset_t smmu = ml_io_map(SMMU_PA, SMMU_SIZE);
	if (!smmu) {
		printf("LAFA GPU: SMMU window not mapped\n");
		return false;
	}
	gmu_mmio.mapping = (volatile unsigned char *)smmu;
	gmu_mmio.bytes = SMMU_SIZE;
	if (ArmSmmu4KBindMmio(&gmu_mmio, &gmu_io) != ArmSmmu4KSuccess) {
		return false;
	}
	uint32_t id0 = gpu_rd(smmu, SMMU_ID0), id1 = gpu_rd(smmu, SMMU_ID1), id2 = gpu_rd(smmu, SMMU_ID2);
	static const uint8_t oas_bits[16] = {32, 36, 40, 42, 44, 48};
	unsigned oas = ((id2 >> 4) & 15) < 6 ? oas_bits[(id2 >> 4) & 15] : 0;
	if (oas > 40) {
		oas = 40;
	}

	/* Tables. */
	ArmSmmu4KRange ranges[GMU_NBUFS];
	uint64_t leaves = 0;
	for (unsigned i = 0; i < GMU_NBUFS; i++) {
		ranges[i] = (ArmSmmu4KRange){ gmu_bufs[i].iova, gmu_bufs[i].pa, gmu_bufs[i].bytes,
			                      gmu_bufs[i].perm, 0, 2 };
		leaves += gmu_bufs[i].bytes / 0x1000;
		if ((gmu_bufs[i].pa >> oas) != 0) {
			printf("LAFA GPU: GMU %s above the %u-bit output size\n", gmu_bufs[i].name, oas);
			return false;
		}
	}
	gmu_tcfg = (ArmSmmu4KConfig){ 32, oas, tpa, (size_t)leaves };
	ArmSmmu4KStatus st = ArmSmmu4KBuild(&gmu_tcfg, ranges, GMU_NBUFS, (uint64_t *)tva,
	    GMU_TABLE_PAGES, &gmu_tables);
	printf("LAFA GPU: GMU tables: status %d root %#llx pages %zu leaves %zu start level %u mair %#llx "
	    "(oas %u, id0 %08x id1 %08x id2 %08x)\n", st, gmu_tables.root_physical, gmu_tables.table_pages,
	    gmu_tables.leaf_pages, gmu_tables.start_level, gmu_tables.mair, oas, id0, id1, id2);
	if (st != ArmSmmu4KSuccess) {
		return false;
	}
	clean_dcache64((addr64_t)tpa, (unsigned)(gmu_tables.table_pages * 0x1000), TRUE);

	/* Context bank: must be disabled; ACTLR is the platform's part (the kit does not write it). */
	uint64_t page = (id1 & (1u << 31)) ? 0x10000 : 0x1000;
	uint64_t numpage = 1ull << (((id1 >> 28) & 7) + 1);
	uint64_t cb = numpage * page + GMU_BANK * page;
	if (cb + 0x1000 > SMMU_SIZE) {
		printf("LAFA GPU: context bank %u at %#llx outside the window\n", GMU_BANK, cb);
		return false;
	}
	uint32_t sctlr = gpu_rd(smmu, (uint32_t)cb);
	printf("LAFA GPU: SMMU bank %u at %#llx: sctlr %08x actlr %08x cbar %08x\n", GMU_BANK, cb, sctlr,
	    gpu_rd(smmu, (uint32_t)cb + 4), gpu_rd(smmu, (uint32_t)(page + 4 * GMU_BANK)));
	if (sctlr & 1) {
		printf("LAFA GPU: bank %u already enabled: stop\n", GMU_BANK);
		return false;
	}
	gpu_step("SMMU: ACTLR, then program and enable the GMU context");
	gpu_wr(smmu, (uint32_t)cb + 4, GMU_ACTLR);
	gmu_ctx = (ArmSmmu4KContextConfig){ &gmu_tcfg, NULL, &gmu_tables, NULL, id0, id2, GMU_ASID, 0, 0, 0 };
	st = ArmSmmu4KProgramDisabledContext(&gmu_io, GMU_BANK, &gmu_ctx, 1000, &gmu_prog);
	printf("LAFA GPU: SMMU context: status %d phase %u writes %u enabled %u fsr %08x actlr %08x sctlr %08x "
	    "tcr %08x ttbr0 %#llx mair0 %08x\n", st, gmu_prog.phase, gmu_prog.writes, gmu_prog.enabled,
	    gmu_prog.fault_status, gpu_rd(smmu, (uint32_t)cb + 4), gmu_prog.readback.sctlr, gmu_prog.readback.tcr,
	    gmu_prog.readback.ttbr0, gmu_prog.readback.mair0);
	if (st != ArmSmmu4KSuccess) {
		return false;
	}

	/* Stream: the free slot's S2CR must fault before the kit attaches it. */
	uint32_t smr = gpu_rd(smmu, SMMU_SMR(GMU_SLOT)), s2cr = gpu_rd(smmu, SMMU_S2CR(GMU_SLOT));
	printf("LAFA GPU: SMMU slot %u before: smr %08x s2cr %08x\n", GMU_SLOT, smr, s2cr);
	if (smr & (1u << 31)) {
		printf("LAFA GPU: slot %u in use: stop\n", GMU_SLOT);
		return false;
	}
	if (s2cr != (2u << 16)) {
		gpu_wr(smmu, SMMU_S2CR(GMU_SLOT), 2u << 16);
		printf("LAFA GPU: slot %u S2CR set to fault: %08x\n", GMU_SLOT, gpu_rd(smmu, SMMU_S2CR(GMU_SLOT)));
	}
	gpu_step("SMMU: route stream 5 to the GMU context");
	ArmSmmu4KStream route = { GMU_SLOT, (uint16_t)GMU_SID };
	st = ArmSmmu4KAttachStreams(&gmu_io, &gmu_streams, &route, 1, GMU_BANK, &gmu_ctx, &gmu_sres);
	printf("LAFA GPU: SMMU stream: status %d phase %u writes %u verified %u global fault %08x; "
	    "slot %u smr %08x s2cr %08x\n", st, gmu_sres.phase, gmu_sres.writes, gmu_sres.streams_verified,
	    gmu_sres.global_fault, GMU_SLOT, gpu_rd(smmu, SMMU_SMR(GMU_SLOT)), gpu_rd(smmu, SMMU_S2CR(GMU_SLOT)));
	return st == ArmSmmu4KSuccess;
}

/* ---- level 5 (4b): GMU cold start --------------------------------------------------- */

/* GMU registers, dword offsets from the GPU base (a6xx_gmu.xml, A8XX variants where they differ). */
#define GMU_CM3_ITCM_START        0x1b400u
#define GMU_CM3_DTCM_START        0x1c400u
#define GMU_CORE_FW_VERSION       0x1d3f8u     /* = DTCM_START + 0xff8 */
#define GMU_ICACHE_CONFIG         0x1f400u
#define GMU_DCACHE_CONFIG         0x1f401u
#define GMU_SYS_BUS_CONFIG        0x1f40fu
#define GMU_MRC_GBIF_QOS_CTRL     0x1f50bu
#define GMU_CX_FAL_INTF           0x1f7ecu     /* A8XX */
#define GMU_CX_FALNEXT_INTF       0x1f7edu     /* A8XX */
#define GMU_CM3_SYSRESET          0x1f800u
#define GMU_CM3_BOOT_CONFIG       0x1f801u
#define GMU_CM3_FW_INIT_RESULT    0x1f81cu
#define GMU_CM3_CFG               0x1f82du
#define GMU_HFI_CTRL_STATUS       0x1f980u
#define GMU_HFI_QTBL_INFO         0x1f984u
#define GMU_HFI_QTBL_ADDR         0x1f985u
#define GMU_HFI_CTRL_INIT         0x1f986u
#define GMU_GENERAL_8             0x1f9c8u     /* A8XX */
#define GMU_GENERAL_9             0x1f9c9u     /* A8XX */
#define GMU_GENERAL_10            0x1f9cau     /* A8XX */
#define GMU_AO_HOST_INTR_STATUS   0x23b05u
#define GMU_AHB_FENCE_RANGE_0     0x23b11u
#define GBIF_CX_CONFIG            0x3c00u
#define GBIF_QSB_SIDE0            0x3c03u
#define GMU_DTCM_BASE             0x10004000u  /* a6xx_gmu_fw_load: a650 family, a7xx and a8xx */
#define GMU_CHIPID                0x08020100u  /* a6xx_catalog.c, chip 0x44050a01 */

static vm_offset_t gpu_gmu;

static uint32_t
gmu_rd(uint32_t dw)
{
	return gpu_rd(gpu_gmu, GMU_REG(dw));
}

static void
gmu_wr(uint32_t dw, uint32_t v)
{
	gpu_wr(gpu_gmu, GMU_REG(dw), v);
}

struct pack_ent {
	char name[48];
	uint64_t off, size;
};

/* A file from the pinned firmware pack (tools/mkfwpack.py) into a new kalloc_data buffer. */
static uint8_t *
gpu_fw_file(const char *name, uint64_t *size)
{
	static uint8_t dir[4096];
	if (lafa_fw_read(0, dir, sizeof(dir)) || memcmp(dir, "PANDFW01", 8)) {
		printf("LAFA GPU: no firmware pack\n");
		return NULL;
	}
	uint32_t n;
	memcpy(&n, dir + 8, 4);
	for (uint32_t i = 0; i < n && i < 63; i++) {
		struct pack_ent e;
		memcpy(&e, dir + 16 + 64 * i, sizeof(e));
		e.name[47] = 0;
		if (strcmp(e.name, name) || e.size == 0 || e.size > (1u << 20)) {
			continue;
		}
		uint8_t *buf = kalloc_data((vm_size_t)e.size, Z_WAITOK);
		if (!buf || lafa_fw_read(e.off, buf, e.size)) {
			printf("LAFA GPU: %s: read failed\n", name);
			return NULL;
		}
		*size = e.size;
		return buf;
	}
	printf("LAFA GPU: %s not in the firmware pack\n", name);
	return NULL;
}

static struct gmu_buf *
gmu_buf_for(uint32_t addr, uint32_t size)
{
	for (unsigned i = 0; i < GMU_NBUFS; i++) {
		if (addr >= gmu_bufs[i].iova && size <= gmu_bufs[i].bytes &&
		    addr - gmu_bufs[i].iova <= gmu_bufs[i].bytes - size) {
			return &gmu_bufs[i];
		}
	}
	return NULL;
}

/* a6xx_gmu_fw_load: route each block by address; registers get whole words, read back. */
static bool
gmu_fw_load(const uint8_t *fw, uint64_t len)
{
	unsigned itcm = 0, dtcm = 0, mem = 0, bad = 0;
	for (uint64_t off = 0; off + 16 <= len;) {
		uint32_t h[4];
		memcpy(h, fw + off, 16);
		uint32_t addr = h[0], size = h[1];
		const uint8_t *data = fw + off + 16;
		if (size > len - off - 16) {
			printf("LAFA GPU: fw block at %#llx: size %#x past the end\n", off, size);
			return false;
		}
		off += 16 + (uint64_t)size;
		if (size == 0) {
			continue;
		}
		bool tcm = addr < 0x4000 || (addr >= GMU_DTCM_BASE && addr - GMU_DTCM_BASE < 0x4000);
		if (tcm) {
			if (size < 4) {
				/* Linux writes these bytes too; the full ITCM block after them covers them. */
				printf("LAFA GPU: fw block addr %#x size %u type %#x skipped\n", addr, size, h[2]);
				continue;
			}
			if ((size & 3) || (addr & 3)) {
				printf("LAFA GPU: fw block addr %#x size %#x not word sized\n", addr, size);
				return false;
			}
			uint32_t reg = addr < 0x4000 ? GMU_CM3_ITCM_START + (addr >> 2) :
			    GMU_CM3_DTCM_START + ((addr - GMU_DTCM_BASE) >> 2);
			for (uint32_t k = 0; k < size / 4; k++) {
				uint32_t w;
				memcpy(&w, data + 4 * k, 4);
				gmu_wr(reg + k, w);
			}
			for (uint32_t k = 0; k < size / 4; k++) {
				uint32_t w;
				memcpy(&w, data + 4 * k, 4);
				bad += gmu_rd(reg + k) != w;
			}
			if (addr < 0x4000) {
				itcm += size;
			} else {
				dtcm += size;
			}
			continue;
		}
		struct gmu_buf *b = gmu_buf_for(addr, size);
		if (!b) {
			printf("LAFA GPU: fw block addr %#x size %#x matches no buffer\n", addr, size);
			return false;
		}
		memcpy((void *)(b->va + (addr - b->iova)), data, size);
		clean_dcache64((addr64_t)(b->pa + (addr - b->iova)), size, TRUE);
		mem += size;
	}
	printf("LAFA GPU: GMU firmware loaded: ITCM %#x DTCM %#x memory %#x bytes, %u register words differ, "
	    "core fw version %08x\n", itcm, dtcm, mem, bad, gmu_rd(GMU_CORE_FW_VERSION));
	return bad == 0;
}

/* a6xx_hfi_init: queue table header and three queue headers at the start of the hfi buffer. */
static void
gmu_hfi_init(void)
{
	struct gmu_buf *h = &gmu_bufs[3];
	uint32_t *t = (uint32_t *)h->va;
	bzero(t, (size_t)h->bytes);
	t[0] = 0;               /* version */
	t[1] = 24 + 3 * 48;     /* size: the header and the queue headers, in bytes as Linux writes it */
	t[2] = 24 >> 2;         /* qhdr0_offset */
	t[3] = 48 >> 2;         /* qhdr_size */
	t[4] = 3;               /* num_queues */
	t[5] = 3;               /* active_queues */
	for (uint32_t q = 0; q < 3; q++) {
		uint32_t *qh = t + 6 + 12 * q;
		qh[0] = 1;                                     /* status */
		qh[1] = (uint32_t)h->iova + 0x1000 * (q + 1);  /* iova */
		qh[2] = (10u << 8) | q;                        /* type: CMD 0, RESP 1, DBG 2 (non-legacy) */
		qh[3] = 0x1000 >> 2;                           /* size in dwords */
		qh[6] = 1;                                     /* rx_watermark */
		qh[7] = 1;                                     /* tx_watermark */
		qh[8] = 1;                                     /* rx_request */
	}
	clean_dcache64((addr64_t)h->pa, (unsigned)h->bytes, TRUE);
}

static bool
gpu_level5(void)
{
	bool ok;
	gpu_gmu = ml_io_map(GMU_PA, GMU_SIZE);
	vm_offset_t gbif = ml_io_map(GPU_PA + GBIF_CX_CONFIG * 4, 0x1000);
	if (!gpu_gmu || !gbif) {
		printf("LAFA GPU: GMU or GBIF window not mapped\n");
		return false;
	}
	uint32_t rst = gmu_rd(GMU_CM3_SYSRESET), hfi = gmu_rd(GMU_HFI_CTRL_STATUS);
	uint32_t tcm = gpu_rd(gpu_gmu, 0x03d9e000u + 0x39u * 4 - GMU_PA);
	uint32_t rscc = gpu_rd(gpu_gmu, 0x03d50000u + 0x101u * 4 - GMU_PA);
	if (rst != 1 || (hfi & 1) || tcm || rscc) {
		printf("LAFA GPU: GMU not idle in reset (sysreset %u hfi %08x tcm_ret %u rscc %u): stop\n",
		    rst, hfi, tcm, rscc);
		return false;
	}
	uint64_t fwlen = 0;
	uint8_t *fw = gpu_fw_file("gen80200_gmu.bin", &fwlen);
	if (!fw) {
		return false;
	}

	/* a6xx_gmu_fw_start, a8xx path. */
	gpu_step("GMU: FAL veto, firmware, HFI table, configuration");
	gmu_wr(GMU_CX_FALNEXT_INTF, 1);
	gmu_wr(GMU_CX_FAL_INTF, 1);
	bool loaded = gmu_fw_load(fw, fwlen);
	kfree_data(fw, (vm_size_t)fwlen);
	if (!loaded) {
		return false;
	}
	gmu_hfi_init();
	gmu_wr(GMU_CM3_FW_INIT_RESULT, 0);
	gmu_wr(GMU_CM3_BOOT_CONFIG, 0x02);
	gmu_wr(GMU_HFI_QTBL_ADDR, (uint32_t)gmu_bufs[3].iova);
	gmu_wr(GMU_HFI_QTBL_INFO, 1);
	gmu_wr(GMU_AHB_FENCE_RANGE_0, (1u << 31) | (0x32u << 18) | 0x8c0u);
	gmu_wr(GMU_CM3_CFG, 0x4052);
	gmu_wr(GMU_GENERAL_10, GMU_CHIPID);
	gmu_wr(GMU_GENERAL_8, ((uint32_t)gmu_bufs[2].iova & 0xfffff000u) |
	    ((uint32_t)(gmu_bufs[2].bytes / 0x1000 - 1) & 0xffu));
	for (uint32_t i = 0; i < 4; i++) {
		gpu_wr(gbif, 4 * (GBIF_QSB_SIDE0 + i - GBIF_CX_CONFIG), 0x00071e20);   /* a840_gbif */
	}
	gpu_wr(gbif, 0, 0x20023000);    /* a840_gbif GBIF_CX_CONFIG, written again for a8xx */
	gpu_wr(gbif, 0, 0x20023000);
	gmu_wr(GMU_MRC_GBIF_QOS_CTRL, 0x33);
	gmu_wr(GMU_SYS_BUS_CONFIG, 1);  /* a6xx_gmu_power_config; a8xx returns after these three */
	gmu_wr(GMU_ICACHE_CONFIG, 1);
	gmu_wr(GMU_DCACHE_CONFIG, 1);
	printf("LAFA GPU: GMU config: boot %x qtbl %08x/%x fence %08x cm3_cfg %08x gen10 %08x gen8 %08x "
	    "gbif cx %08x qsb0 %08x qos %x bus/i/d %x%x%x\n", gmu_rd(GMU_CM3_BOOT_CONFIG),
	    gmu_rd(GMU_HFI_QTBL_ADDR), gmu_rd(GMU_HFI_QTBL_INFO), gmu_rd(GMU_AHB_FENCE_RANGE_0),
	    gmu_rd(GMU_CM3_CFG), gmu_rd(GMU_GENERAL_10), gmu_rd(GMU_GENERAL_8), gpu_rd(gbif, 0),
	    gpu_rd(gbif, 4 * (GBIF_QSB_SIDE0 - GBIF_CX_CONFIG)), gmu_rd(GMU_MRC_GBIF_QOS_CTRL),
	    gmu_rd(GMU_SYS_BUS_CONFIG), gmu_rd(GMU_ICACHE_CONFIG), gmu_rd(GMU_DCACHE_CONFIG));

	/* a6xx_gmu_start. */
	uint32_t ver = gmu_rd(GMU_CORE_FW_VERSION);
	uint32_t mask = ver <= 0x20010004 ? 0xffffffffu : 0x1ffu, want = ver <= 0x20010004 ? 0xbabefaceu : 0x100u;
	gmu_wr(GMU_CM3_SYSRESET, 1);
	gmu_wr(GMU_GENERAL_9, 0);
	gpu_step("GMU: release CM3 reset");
	gmu_wr(GMU_CM3_SYSRESET, 0);
	uint32_t r = gpu_poll(gpu_gmu, GMU_REG(GMU_CM3_FW_INIT_RESULT), mask, want, 100000, &ok);
	printf("LAFA GPU: GMU fw init result %08x (want %#x under mask %#x) %s; ao_host_irq %08x\n", r, want,
	    mask, ok ? "BOOTED" : "TIMED OUT", gmu_rd(GMU_AO_HOST_INTR_STATUS));
	if (!ok) {
		gmu_wr(GMU_CM3_SYSRESET, 1);
		return false;
	}

	/* a6xx_gmu_hfi_start. */
	gmu_wr(GMU_HFI_CTRL_INIT, 1);
	r = gpu_poll(gpu_gmu, GMU_REG(GMU_HFI_CTRL_STATUS), 1, 1, 10000, &ok);
	printf("LAFA GPU: GMU HFI ctrl status %08x %s\n", r, ok ? "READY" : "NOT READY");
	const uint32_t *log = (const uint32_t *)gmu_bufs[2].va;
	flush_dcache64((addr64_t)gmu_bufs[2].pa, 64, TRUE);
	printf("LAFA GPU: GMU log %08x %08x %08x %08x %08x %08x %08x %08x\n", log[0], log[1], log[2], log[3],
	    log[4], log[5], log[6], log[7]);
	return ok;
}

/* ---- level 6 (4c): HFI transport and the perf table --------------------------------- */

#define GMU_GMU2HOST_INTR_CLR     0x1f991u
#define GMU_GMU2HOST_INTR_INFO    0x1f992u
#define GMU_HOST2GMU_INTR_SET     0x1f994u
#define HFI_QUEUE_DWORDS          1024u
#define HFI_F2H_MSG_ERROR         100u
#define HFI_H2F_MSG_TABLE         15u
#define HFI_TABLE_GPU_PERF        1u

/* Phone DT qcom,gpu-pwrlevels-1 (speed-bin 0xfc; Android lists exactly these 18 frequencies),
 * ascending, with qcom,level; and qcom,gmu@3d37000 qcom,gmu-freq-table. */
static const struct { uint32_t hz, level; } gpu_opps[] = {
	{ 160000000, 0x32 }, { 191000000, 0x33 }, { 222000000, 0x34 }, { 282000000, 0x36 },
	{ 342000000, 0x38 }, { 382000000, 0x3c }, { 422000000, 0x40 }, { 461000000, 0x4c },
	{ 500000000, 0x50 }, { 578000000, 0x80 }, { 646000000, 0x90 }, { 726000000, 0xc0 },
	{ 826000000, 0xe0 }, { 902000000, 0x100 }, { 1000000000, 0x180 }, { 1050000000, 0x1a0 },
	{ 1100000000, 0x1b0 }, { 1200000000, 0x1c0 },
}, gmu_opps[] = {
	{ 475000000, 0x38 }, { 575000000, 0x40 }, { 700000000, 0x80 }, { 750000000, 0x100 },
};
#define NGPU (1 + sizeof(gpu_opps) / sizeof(gpu_opps[0]))      /* with the "off" level */
#define NGMU (1 + sizeof(gmu_opps) / sizeof(gmu_opps[0]))

static uint32_t hfi_seq;

/* cmd-db aux data of a .lvl resource: u16 levels. */
static unsigned
gpu_lvl(const char *res, uint16_t *out, unsigned max)
{
	uint32_t addr, aux, len;
	if (!gpu_db || cmddb_find(res, &addr, &aux, &len)) {
		return 0;
	}
	unsigned n = MIN(len / 2, max);
	for (unsigned k = 0; k < n; k++) {
		out[k] = db16(aux + 2 * k);
	}
	return n;
}

/* a6xx_gmu_rpmh_arc_votes_init for one level; false if the primary list has no such level. */
static bool
arc_vote(uint32_t level, const uint16_t *pri, unsigned np, const uint16_t *sec, unsigned ns, uint32_t *vote)
{
	unsigned p = 0, s = 0, j;
	for (j = 0; j < np; j++) {
		if (pri[j] >= level) {
			p = j;
			break;
		}
	}
	if (j == np) {
		return false;
	}
	for (j = 0; j < ns; j++) {
		if (sec[j] >= level) {
			s = j;
			break;
		} else if (sec[j]) {
			s = j;
		}
	}
	*vote = ((uint32_t)(pri[p] & 0xffff) << 16) | (s << 8) | p;
	return true;
}

static uint32_t *
hfi_q(unsigned q)
{
	return (uint32_t *)gmu_bufs[3].va + 6 + 12 * q;
}

static void
hfi_clean(const void *va, size_t len)
{
	addr64_t pa = gmu_bufs[3].pa + ((vm_offset_t)va - gmu_bufs[3].va);
	clean_dcache64(pa, (unsigned)len, TRUE);
}

static void
hfi_inval(const void *va, size_t len)
{
	addr64_t pa = gmu_bufs[3].pa + ((vm_offset_t)va - gmu_bufs[3].va);
	flush_dcache64(pa, (unsigned)len, TRUE);
}

/* a6xx_hfi_send_msg: msg[0] is filled with the header; true when the GMU acked without error. */
static bool
hfi_send(uint32_t id, uint32_t *msg, uint32_t dwords)
{
	uint32_t *cq = hfi_q(0), *rq = hfi_q(1);
	uint32_t *cdata = (uint32_t *)(gmu_bufs[3].va + 0x1000), *rdata = (uint32_t *)(gmu_bufs[3].va + 0x2000);
	uint32_t seq = (++hfi_seq) % 0xfff;
	msg[0] = (seq << 20) | (dwords << 8) | id;

	/* a6xx_hfi_queue_write */
	hfi_inval(cq, 48);
	uint32_t w = cq[11], r = cq[10];
	uint32_t space = (r - w - 1) & (HFI_QUEUE_DWORDS - 1);
	if (space < dwords) {
		printf("LAFA GPU: HFI command queue full (r %u w %u)\n", r, w);
		return false;
	}
	for (uint32_t i = 0; i < dwords; i++) {
		cdata[w] = msg[i];
		w = (w + 1) % HFI_QUEUE_DWORDS;
	}
	for (; w % 4; w = (w + 1) % HFI_QUEUE_DWORDS) {
		cdata[w] = 0xfafafafa;
	}
	hfi_clean(cdata, 0x1000);
	__asm__ volatile ("dsb sy" ::: "memory");
	cq[11] = w;
	hfi_clean(cq, 48);
	__asm__ volatile ("dsb sy" ::: "memory");
	gmu_wr(GMU_HOST2GMU_INTR_SET, 1);

	/* a6xx_hfi_wait_for_ack */
	for (unsigned tries = 0; tries < 8; tries++) {
		bool ok;
		uint32_t info = gpu_poll(gpu_gmu, GMU_REG(GMU_GMU2HOST_INTR_INFO), 1, 1, 1000000, &ok);
		if (!ok) {
			printf("LAFA GPU: HFI id %u seq %u: no response (intr info %08x, cmd r %u w %u)\n", id, seq,
			    info, (hfi_inval(cq, 48), cq[10]), cq[11]);
			return false;
		}
		gmu_wr(GMU_GMU2HOST_INTR_CLR, 1);
		for (;;) {
			hfi_inval(rq, 48);
			hfi_inval(rdata, 0x1000);
			uint32_t ri = rq[10];
			if (ri == rq[11]) {
				rq[8] = 1;      /* rx_request */
				hfi_clean(rq, 48);
				break;
			}
			uint32_t resp[19] = {0}, hdr = rdata[ri], size = (hdr >> 8) & 0xff;
			if (size > 19) {
				printf("LAFA GPU: HFI response size %u too large (hdr %08x)\n", size, hdr);
				return false;
			}
			for (uint32_t i = 0; i < size; i++) {
				resp[i] = rdata[ri];
				ri = (ri + 1) % HFI_QUEUE_DWORDS;
			}
			ri = ((ri + 3) & ~3u) % HFI_QUEUE_DWORDS;
			__asm__ volatile ("dsb sy" ::: "memory");
			rq[10] = ri;
			hfi_clean(rq, 48);
			if ((resp[0] & 0xff) == HFI_F2H_MSG_ERROR) {
				printf("LAFA GPU: HFI firmware error packet: code %u (%08x %08x)\n", resp[1], resp[2],
				    resp[3]);
				continue;
			}
			uint32_t rseq = (resp[1] >> 20) & 0xfff;
			printf("LAFA GPU: HFI response %08x for %08x error %u\n", resp[0], resp[1], resp[2]);
			if (rseq != seq) {
				continue;
			}
			return resp[2] == 0;
		}
	}
	return false;
}

/* a8xx_hfi_send_perf_table. */
static bool
gpu_level6(void)
{
	static uint16_t gfx[32], gmxc[32], mx[32], cx[32];
	unsigned ngfx = gpu_lvl("gfx.lvl", gfx, 32), ngmxc = gpu_lvl("gmxc.lvl", gmxc, 32);
	unsigned nmx = gpu_lvl("mx.lvl", mx, 32), ncx = gpu_lvl("cx.lvl", cx, 32);
	const uint16_t *sec = ngmxc ? gmxc : mx;
	unsigned nsec = ngmxc ? ngmxc : nmx;
	printf("LAFA GPU: levels gfx %u gmxc %u mx %u cx %u\n", ngfx, ngmxc, nmx, ncx);
	if (!ngfx || !nmx || !ncx || !nsec) {
		return false;
	}
	static uint32_t msg[7 + 3 * NGPU + 2 * NGMU];
	uint32_t *g = msg + 5, *c;
	bzero(msg, sizeof(msg));
	msg[1] = 0;                     /* version */
	msg[2] = HFI_TABLE_GPU_PERF;
	msg[3] = NGPU;                  /* entry 0: GX, stride 3 */
	msg[4] = 3;
	for (unsigned i = 0; i < NGPU; i++) {
		uint32_t level = i ? gpu_opps[i - 1].level : 0, gxv, dep = 0xffffffffu;
		if (!arc_vote(level, gfx, ngfx, sec, nsec, &gxv)) {
			printf("LAFA GPU: gfx level %#x not in cmd-db\n", level);
			return false;
		}
		if (i) {
			unsigned j;
			for (j = 0; j < nmx && mx[j] < level; j++) {
			}
			if (j == nmx) {
				printf("LAFA GPU: mx level %#x not in cmd-db\n", level);
				return false;
			}
			dep = (0x3fffu << 14) | (j << 8) | 0xff;
		}
		g[3 * i] = gxv;
		g[3 * i + 1] = dep;
		g[3 * i + 2] = i ? gpu_opps[i - 1].hz / 1000 : 0;
	}
	c = g + 3 * NGPU;               /* entry 1: CX, stride 2 */
	c[0] = NGMU;
	c[1] = 2;
	for (unsigned i = 0; i < NGMU; i++) {
		uint32_t level = i ? gmu_opps[i - 1].level : 0, cxv;
		if (!arc_vote(level, cx, ncx, mx, nmx, &cxv)) {
			printf("LAFA GPU: cx level %#x not in cmd-db\n", level);
			return false;
		}
		c[2 + 2 * i] = cxv;
		c[3 + 2 * i] = i ? gmu_opps[i - 1].hz / 1000 : 0;
	}
	printf("LAFA GPU: perf table %u dwords: gx[1] %08x %08x %u, gx[%u] %08x %08x %u, cx[1] %08x %u, cx[%u] %08x %u\n",
	    (unsigned)(sizeof(msg) / 4), g[3], g[4], g[5], (unsigned)NGPU - 1, g[3 * (NGPU - 1)],
	    g[3 * (NGPU - 1) + 1], g[3 * (NGPU - 1) + 2], c[4], c[5], (unsigned)NGMU - 1, c[2 + 2 * (NGMU - 1)],
	    c[3 + 2 * (NGMU - 1)]);
	gpu_step("HFI: perf table (MSG_TABLE)");
	bool ok = hfi_send(HFI_H2F_MSG_TABLE, msg, (uint32_t)(sizeof(msg) / 4));
	printf("LAFA GPU: HFI perf table %s\n", ok ? "ACKED" : "NOT ACKED");
	const uint32_t *log = (const uint32_t *)gmu_bufs[2].va;
	flush_dcache64((addr64_t)gmu_bufs[2].pa, 64, TRUE);
	printf("LAFA GPU: GMU log %08x %08x %08x %08x %08x %08x %08x %08x; ao_host_irq %08x\n", log[0], log[1],
	    log[2], log[3], log[4], log[5], log[6], log[7], gmu_rd(GMU_AO_HOST_INTR_STATUS));
	return ok;
}

/* ---- level 7: bandwidth table, CORE_FW_START, START ------------------------------------ */

#define HFI_H2F_MSG_BW_TABLE      3u
#define HFI_H2F_MSG_START         10u
#define HFI_H2F_MSG_CORE_FW_START 14u
#define BCM_CMD(commit, valid, x, y) \
	(((uint32_t)(commit) << 30) | ((uint32_t)(valid) << 29) | (((uint32_t)(x) & 0x3fff) << 14) | ((uint32_t)(y) & 0x3fff))

/* Phone DT qcom,kgsl-3d0 qcom,bus-table-ddr, KBps; the pwrlevels' qcom,bus-freq index it. */
static const uint32_t gpu_ddr_kbps[] = {
	0, 2136718, 5285156, 6074218, 6672899, 8171875, 10687500, 12449218, 14398437, 16500000, 18671875,
	20832031,
};
#define NBW (sizeof(gpu_ddr_kbps) / sizeof(gpu_ddr_kbps[0]))

/* a6xx_catalog.c a840 .bcms */
static const struct { const char *name; uint32_t buswidth; bool fixed; uint32_t perfmode; } a840_bcms[] = {
	{ "SH0", 16, false, 0 }, { "MC0", 4, false, 0 }, { "ACV", 0, true, 1u << 2 },
};
#define NBCM (sizeof(a840_bcms) / sizeof(a840_bcms[0]))

static bool
gpu_level7(void)
{
	/* a6xx_hfi_msg_bw_table: header, bw_level_num, cnoc_cmds_num, ddr_cmds_num, cnoc_wait_bitmask,
	 * ddr_wait_bitmask, cnoc_cmds_addrs[6], cnoc_cmds_data[2][6], ddr_cmds_addrs[8], ddr_cmds_data[16][8] */
	static uint32_t bw[160];
	uint32_t *cnoc_addrs = bw + 6, *cnoc_data = bw + 12, *ddr_addrs = bw + 24, *ddr_data = bw + 32;
	uint32_t unit[NBCM], width[NBCM], vcd[NBCM];
	bzero(bw, sizeof(bw));
	for (unsigned j = 0; j < NBCM; j++) {
		uint32_t addr, aux, len;
		if (cmddb_find(a840_bcms[j].name, &addr, &aux, &len) || len < 8) {
			printf("LAFA GPU: cmd-db %s missing\n", a840_bcms[j].name);
			return false;
		}
		/* struct bcm_db { le32 unit; le16 width; u8 vcd; u8 reserved; } */
		unit[j] = db16(aux) | ((uint32_t)db16(aux + 2) << 16);
		width[j] = db16(aux + 4);
		vcd[j] = db16(aux + 6) & 0xff;
		ddr_addrs[j] = addr;
	}
	for (unsigned i = 0; i < NBW; i++) {
		for (unsigned j = 0; j < NBCM; j++) {
			bool commit = j == NBCM - 1 || vcd[j] != vcd[j + 1];
			uint32_t v;
			if (!gpu_ddr_kbps[i]) {
				v = BCM_CMD(commit, 0, 0, 0);
			} else if (a840_bcms[j].fixed) {
				v = BCM_CMD(commit, 1, 0, a840_bcms[j].perfmode);   /* a8xx: perfmode on every level */
			} else {
				uint64_t peak = (uint64_t)gpu_ddr_kbps[i] * width[j] / a840_bcms[j].buswidth;
				peak = peak * 1000 / unit[j];
				uint32_t vote = (uint32_t)MAX(1ull, MIN(peak, 0x3fffull));
				v = BCM_CMD(commit, 1, vote, vote);
			}
			ddr_data[8 * i + j] = v;
		}
	}
	bw[1] = NBW;
	bw[3] = NBCM;
	for (unsigned j = 0; j < NBCM; j++) {
		if (ddr_data[j] & (1u << 30)) {
			bw[5] |= 1u << j;
		}
	}
	uint32_t cn0, aux, len;
	if (cmddb_find("CN0", &cn0, &aux, &len)) {
		printf("LAFA GPU: cmd-db CN0 missing\n");
		return false;
	}
	cnoc_addrs[0] = cn0;
	bw[2] = 1;
	cnoc_data[0] = BCM_CMD(1, 0, 0, 0);
	cnoc_data[6] = BCM_CMD(1, 1, 0, 1);
	bw[4] = 1;
	printf("LAFA GPU: bw table: %u levels, ddr %05x %05x %05x wait %x, level 1 %08x %08x %08x, level %u "
	    "%08x %08x %08x, cnoc %05x %08x/%08x\n", bw[1], ddr_addrs[0], ddr_addrs[1], ddr_addrs[2], bw[5],
	    ddr_data[8], ddr_data[9], ddr_data[10], (unsigned)NBW - 1, ddr_data[8 * (NBW - 1)],
	    ddr_data[8 * (NBW - 1) + 1], ddr_data[8 * (NBW - 1) + 2], cn0, cnoc_data[0], cnoc_data[6]);

	gpu_step("HFI: bandwidth table, CORE_FW_START, START");
	bool ok = hfi_send(HFI_H2F_MSG_BW_TABLE, bw, 160);
	printf("LAFA GPU: HFI bandwidth table %s\n", ok ? "ACKED" : "NOT ACKED");
	if (!ok) {
		return false;
	}
	static uint32_t fw_start[2], start[1];
	fw_start[1] = 0;        /* handle */
	ok = hfi_send(HFI_H2F_MSG_CORE_FW_START, fw_start, 2);
	printf("LAFA GPU: HFI CORE_FW_START %s\n", ok ? "ACKED" : "NOT ACKED");
	if (!ok) {
		return false;
	}
	ok = hfi_send(HFI_H2F_MSG_START, start, 1);
	printf("LAFA GPU: HFI START %s; gfx_pwr_clk_status %08x rpmh_power_state %08x ao_host_irq %08x\n",
	    ok ? "ACKED" : "NOT ACKED", gmu_rd(0x1f7e8), gmu_rd(0x1f7e9), gmu_rd(GMU_AO_HOST_INTR_STATUS));
	return ok;
}

static void
gpu_thread(void *arg, wait_result_t result)
{
	int level = 0;
	(void)arg;
	(void)result;
	(void)PE_parse_boot_argn("lafa_gpu", &level, sizeof(level));
	printf("LAFA GPU: level %d (1 = read only, 2 = CX power and SMMU clock, "
	    "3 = GPLL0 vote and GPU_INIT_REGS, 4 = GMU SMMU context, 5 = GMU cold start, 6 = HFI perf table, 7 = HFI start)\n", level);
	gpu_cmddb();
	if (gpu_read_cc(true)) {
		gpu_read_smmu();
		gpu_read_gmu();
		if (level >= 2) {
			bool on = gpu_level2();
			printf("LAFA GPU: level 2 %s\n", on ? "done" : "stopped");
			(void)gpu_read_cc(false);
			if (on) {
				gpu_read_smmu();
				gpu_read_gmu();
			}
			if (on && level >= 3) {
				bool ok = gpu_level3();
				printf("LAFA GPU: level 3 %s\n", ok ? "done" : "SCM call failed");
				(void)gpu_read_cc(false);
				gpu_read_gmu();
				if (ok && level >= 4) {
					bool ctx = gpu_level4a();
					printf("LAFA GPU: level 4a (GMU SMMU context) %s\n", ctx ? "done" : "stopped");
					gpu_read_gmu();
					if (ctx && level >= 5) {
						bool up = gpu_level5();
						printf("LAFA GPU: level 5 (GMU cold start) %s\n", up ? "done" : "stopped");
						if (up && level >= 6) {
							bool t = gpu_level6();
							printf("LAFA GPU: level 6 (HFI perf table) %s\n", t ? "done" : "stopped");
							if (t && level >= 7) {
								bool s = gpu_level7();
								printf("LAFA GPU: level 7 (HFI start) %s\n", s ? "done" : "stopped");
							}
						}
					}
				}
			}
		}
	}
	printf("LAFA GPU: done\n");
	(void)thread_terminate(current_thread());
	thread_block(THREAD_CONTINUE_NULL);
}

void
lafa_gpu_init(void)
{
	thread_t thread;
	int level = 0;
	(void)PE_parse_boot_argn("lafa_gpu", &level, sizeof(level));
	if (level <= 0) {
		return;
	}
	if (kernel_thread_start(gpu_thread, NULL, &thread) == KERN_SUCCESS) {
		thread_deallocate(thread);
	}
}

/* ---- HAKIOS-LAFA-GPU: helpers the reference keeps in its other pandora drivers ------------ */

/*
 * SCM (Secure Monitor Call), copied from data-a-live's bsd/dev/pandora_adsp.c
 * (APSL-2.0). The GPU_INIT_REGS call below the GPU needs is SIP service 0x28
 * command 0x01; before issuing it the reference asks whether it exists
 * (svc 6 cmd 1) and the reference's first version failed with
 * QCOM_SCM_INTERRUPTED (1) and WAITQ_SLEEP (2) while the ADSP driver was up --
 * the wait-queue resume loop below is what fixed that. This kernel has no ADSP
 * driver, but the loop is kept: it costs nothing and the firmware can queue a
 * call for another VM.
 */
struct lafa_scm_res {
	uint64_t a0, a1, a2, a3;
};

static void
lafa_scm_smc_raw(uint64_t fn, uint64_t arginfo, uint64_t x2, uint64_t x3, uint64_t x4,
    uint64_t x5, struct lafa_scm_res *res)
{
	uint64_t a0 = fn, a6 = 0;

	for (int tries = 0; tries < 100000; tries++) {
		register uint64_t r0 __asm__("x0") = a0;
		register uint64_t r1 __asm__("x1") = arginfo;
		register uint64_t r2 __asm__("x2") = x2;
		register uint64_t r3 __asm__("x3") = x3;
		register uint64_t r4 __asm__("x4") = x4;
		register uint64_t r5 __asm__("x5") = x5;
		register uint64_t r6 __asm__("x6") = a6;
		register uint64_t r7 __asm__("x7") = 0;
		__asm__ volatile ("smc #0"
		    : "+r"(r0), "+r"(r1), "+r"(r2), "+r"(r3), "+r"(r4), "+r"(r5), "+r"(r6), "+r"(r7)
		    :
		    : "x8", "x9", "x10", "x11", "x12", "x13", "x14", "x15", "x16", "x17", "memory");
		res->a0 = r0;
		res->a1 = r1;
		res->a2 = r2;
		res->a3 = r3;
		if (r0 != 1) {           /* QCOM_SCM_INTERRUPTED */
			return;
		}
		a0 = 1;
		a6 = r6;
	}
}

#define LAFA_SCM_FN(svc, cmd)  ((1ULL << 30) | (2ULL << 24) | (((uint64_t)(svc) & 0xff) << 8) | ((cmd) & 0xff))
#define LAFA_SCM_ARGS(n)       ((uint64_t)(n) & 0xf)
#define LAFA_SCM_WAITQ_SLEEP   2u
#define LAFA_SCM_SVC_WAITQ     0x24u
#define LAFA_SCM_WAITQ_RESUME  0x02u
#define LAFA_SCM_WAITQ_GET_CTX 0x03u
#define LAFA_SCM_WAKE_ONE      1u

static void
lafa_scm_call(uint64_t fn, uint64_t arginfo, uint64_t x2, uint64_t x3, uint64_t *a0,
    uint64_t *a1)
{
	struct lafa_scm_res res;
	unsigned logged = 0;

	lafa_scm_smc_raw(fn, arginfo, x2, x3, 0, 0, &res);
	for (unsigned n = 0; res.a0 == LAFA_SCM_WAITQ_SLEEP && n < 16; n++) {
		uint64_t queue = res.a1, call = res.a2;
		struct lafa_scm_res w = {0, 0, 0, 0};
		unsigned ms = 0;

		for (; ms < 5000; ms++) {
			lafa_scm_smc_raw(LAFA_SCM_FN(LAFA_SCM_SVC_WAITQ, LAFA_SCM_WAITQ_GET_CTX),
			    LAFA_SCM_ARGS(0), 0, 0, 0, 0, &w);
			if (w.a0 == 0 && w.a2 == LAFA_SCM_WAKE_ONE) {
				break;
			}
			delay(1000);
		}
		if (logged < 4) {
			logged++;
			printf("LAFA GPU: SCM fn %#llx queued (queue %#llx, call %#llx); GET_WQ_CTX after %u ms -> "
			    "a0 %#llx ctx %#llx flags %#llx\n", fn, queue, call, ms, w.a0, w.a1, w.a2);
		}
		lafa_scm_smc_raw(LAFA_SCM_FN(LAFA_SCM_SVC_WAITQ, LAFA_SCM_WAITQ_RESUME),
		    LAFA_SCM_ARGS(1), call, 0, 0, 0, &res);
	}
	*a0 = res.a0;
	*a1 = res.a1;
}

/*
 * Firmware pack: NOT WIRED YET (this is the one thing P1 is missing to reach a real
 * GMU cold start). The reference reads gen80200_gmu.bin from a "PANDFW01" image in a
 * pinned userdata file: tools/mkfwpack.py makes the image, patches 0144/0147 add
 * pf_load_extents()/pandora_fw_read() to sweet_ufs.c, and the loader publishes
 * /chosen pandora-fw-extents + pandora-fw-blocks. This kernel boots from the loader's
 * block service (hakios.ufs.c, boot-arg ufs=2) and has none of that plumbing, so the
 * stub returns EINVAL and gpu_fw_file() logs "no firmware pack" and stops level 5.
 * Porting that path (or another firmware source) is P1b in docs/GPU-PORT-PLAN.md;
 * levels 1-4 (probe, CX power, GPU_INIT_REGS, GMU SMMU context) do not need it.
 */
static int
lafa_fw_read(uint64_t off, void *dst, uint64_t len)
{
	/* HAKIOS-FWPACK: the loader downloads the pack before "oem run" and passes its physical
	 * address and size on the kernel command line (fwpack_pa= / fwpack_size=). */
	static uint64_t fw_pa, fw_len;
	static vm_offset_t fw_va;
	static int fw_tried;

	if (!fw_tried) {
		uint64_t pa = 0, size = 0;

		fw_tried = 1;
		if (PE_parse_boot_argn("fwpack_pa", &pa, sizeof(pa)) && pa != 0) {
			fw_pa = pa;
		}
		if (PE_parse_boot_argn("fwpack_size", &size, sizeof(size)) && size != 0) {
			fw_len = size;
		}
		if (fw_pa != 0 && fw_len != 0 && fw_len <= (64u << 20)) {
			fw_va = ml_io_map((vm_offset_t)fw_pa, (vm_size_t)fw_len);
			printf("LAFA GPU: firmware pack pa %#llx size %#llx va %#llx\n",
			    (uint64_t)fw_pa, (uint64_t)fw_len, (uint64_t)fw_va);
		}
	}
	if (fw_pa == 0 || fw_len == 0 || fw_va == 0 || off > fw_len || len > fw_len - off) {
		return EINVAL;
	}
	memcpy(dst, (const void *)(uintptr_t)(fw_va + off), (size_t)len);
	return 0;
}
"""

GPU_C = {
    STAGE_P0: GPU_C_P0,
    STAGE_P1: GPU_C_P1,
}

# The ArmSmmu4K library (MIT) the reference puts at bsd/dev/adreno/: five .c files
# and their headers, plus the licence and the commit the reference pinned.
ADRENO_FILES = {
    "bsd/dev/adreno/ArmSmmu4K.c": r"""/* SPDX-License-Identifier: MIT */
#include "ArmSmmu4K.h"
#define PAGE_BYTES UINT64_C(4096)
#define ADDRESS_MASK UINT64_C(0x0000fffffffff000)

static ArmSmmu4KStatus build_region(const ArmSmmu4KConfig *config,
    const ArmSmmu4KRange *ranges, size_t range_count, uint64_t *tables,
    size_t capacity, ArmSmmu4KResult *result, unsigned upper)
{
    if (!result) return ArmSmmu4KArgument;
    result->root_physical = result->mair = 0;
    result->table_pages = result->leaf_pages = result->start_level = 0;
    result->upper_region = 0;
    if (!config || !ranges || !range_count || !tables || !capacity ||
        capacity > SIZE_MAX / PAGE_BYTES || range_count > SIZE_MAX / sizeof(*ranges) ||
        config->input_bits < 32 || config->input_bits > 48 ||
        !(config->output_bits == 32 || config->output_bits == 36 || config->output_bits == 40 ||
          config->output_bits == 42 || config->output_bits == 44 || config->output_bits == 48) ||
        !config->leaf_budget || config->leaf_budget > (SIZE_MAX - 1) / 3 ||
        ((uintptr_t)tables & 7)) return ArmSmmu4KArgument;
    if (range_count > config->leaf_budget) return ArmSmmu4KBudget;
    uint64_t input_limit = UINT64_C(1) << config->input_bits;
    uint64_t output_limit = UINT64_C(1) << config->output_bits;
    uint64_t pool_bytes = (uint64_t)capacity * PAGE_BYTES;
    uint64_t pool = config->table_physical;
    if ((pool & 4095) || pool >= output_limit || pool_bytes > output_limit - pool)
        return ArmSmmu4KBadRange;
    size_t leaves = 0;
    uint64_t previous_end = 0;
    for (size_t i = 0; i < range_count; ++i) {
        const ArmSmmu4KRange *r = &ranges[i];
        if (!r->bytes || ((r->iova | r->physical | r->bytes) & 4095) ||
            (!(r->permissions & ArmSmmu4KRead) || (r->permissions & ~15u)) || r->writeback > 1 || (r->shareability != 2 && r->shareability != 3) ||
            r->physical >= output_limit || r->bytes > output_limit - r->physical)
            return ArmSmmu4KBadRange;
        if (upper ? (r->iova < UINT64_MAX-input_limit+1 || r->bytes-1 > UINT64_MAX-r->iova) :
                    (r->iova >= input_limit || r->bytes > input_limit-r->iova))
            return ArmSmmu4KBadRange;
        if (i && r->iova <= previous_end) return ArmSmmu4KOverlap;
        previous_end = r->iova + (r->bytes-1);
        if (r->physical < pool + pool_bytes && pool < r->physical + r->bytes)
            return ArmSmmu4KOverlap;
        for (size_t j = 0; j < i; ++j) {
            if ((r->writeback != ranges[j].writeback || r->shareability != ranges[j].shareability || ((r->permissions ^ ranges[j].permissions) & ArmSmmu4KPrivileged)) && r->physical < ranges[j].physical + ranges[j].bytes &&
                ranges[j].physical < r->physical + r->bytes) return ArmSmmu4KOverlap;
        }
        uint64_t pages = r->bytes / PAGE_BYTES;
        if (pages > config->leaf_budget - leaves) return ArmSmmu4KBudget;
        leaves += (size_t)pages;
    }
    /* Each range has at least one leaf, so the validated leaf budget also
     * bounds the range/alias loops. Sorted IOVAs make prefix counting exact. */
    unsigned levels = (config->input_bits - 12 + 8) / 9;
    unsigned start = 4 - levels;
    size_t required = 1;
    uint64_t last[3] = {UINT64_MAX, UINT64_MAX, UINT64_MAX};
    for (size_t i = 0; i < range_count; ++i) {
        for (uint64_t offset = 0; offset < ranges[i].bytes; offset += PAGE_BYTES) {
            uint64_t va = ranges[i].iova + offset;
            for (unsigned level = start; level < 3; ++level) {
                uint64_t prefix = va >> (39 - 9 * level);
                if (prefix != last[level]) { ++required; last[level] = prefix; }
            }
        }
    }
    if (required > capacity) return ArmSmmu4KCapacity;
    for (size_t i = 0; i < required * 512; ++i) tables[i] = 0;
    size_t next = 1;
    for (size_t i = 0; i < range_count; ++i) {
        const ArmSmmu4KRange *r = &ranges[i];
        uint64_t attributes = (1u << 11) | (1u << 10) | 3;
        if (!(r->permissions & ArmSmmu4KExecute)) attributes |= UINT64_C(3) << 53;
        if (!(r->permissions & ArmSmmu4KPrivileged)) attributes |= 1u << 6;
        if (!(r->permissions & ArmSmmu4KWrite)) attributes |= 1u << 7;
        attributes |= (uint64_t)r->shareability << 8;
        if (r->writeback) attributes |= 1u << 2;
        for (uint64_t offset = 0; offset < r->bytes; offset += PAGE_BYTES) {
            uint64_t va = r->iova + offset;
            size_t table = 0;
            for (unsigned level = start; level < 3; ++level) {
                unsigned shift = 39-9*level;
                unsigned width = level==start ? config->input_bits-shift : 9;
                size_t slot = table * 512 + ((va >> shift) & ((1u<<width)-1));
                if (!tables[slot]) tables[slot] = (pool + PAGE_BYTES * next++) | 3;
                table = (size_t)(((tables[slot] & ADDRESS_MASK) - pool) / PAGE_BYTES);
            }
            tables[table * 512 + ((va >> 12) & 511)] = (r->physical + offset) | attributes;
        }
    }
    result->root_physical = pool;
    result->mair = 0xff44;
    result->table_pages = required;
    result->leaf_pages = leaves;
    result->start_level = start;
    result->upper_region = upper;
    return ArmSmmu4KSuccess;
}

ArmSmmu4KStatus ArmSmmu4KBuild(const ArmSmmu4KConfig *config,
    const ArmSmmu4KRange *ranges, size_t range_count, uint64_t *tables,
    size_t capacity, ArmSmmu4KResult *result)
{
    return build_region(config,ranges,range_count,tables,capacity,result,0);
}

ArmSmmu4KStatus ArmSmmu4KBuildUpper(const ArmSmmu4KConfig *config,
    const ArmSmmu4KRange *ranges, size_t range_count, uint64_t *tables,
    size_t capacity, ArmSmmu4KResult *result)
{
    return build_region(config,ranges,range_count,tables,capacity,result,1);
}
""",
    "bsd/dev/adreno/ArmSmmu4K.h": r"""/* SPDX-License-Identifier: MIT */
#ifndef ARM_SMMU_4K_H
#define ARM_SMMU_4K_H
#include <stddef.h>
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif

typedef enum {
    ArmSmmu4KSuccess = 0, ArmSmmu4KArgument, ArmSmmu4KBadRange,
    ArmSmmu4KOverlap, ArmSmmu4KCapacity, ArmSmmu4KBudget,
    ArmSmmu4KUnsupported, ArmSmmu4KStateMismatch,
    ArmSmmu4KIoError, ArmSmmu4KTimeout, ArmSmmu4KBusy, ArmSmmu4KFault
} ArmSmmu4KStatus;
typedef struct {
    unsigned input_bits;           /* 32..48, low-address TTBR0 profile. */
    unsigned output_bits;          /* 32,36,40,42,44,48. */
    uint64_t table_physical;        /* Caller-owned contiguous pool, aligned 4K. */
    size_t leaf_budget;            /* Explicit upper bound on mapping work. */
} ArmSmmu4KConfig;
enum {ArmSmmu4KRead=1,ArmSmmu4KWrite=2,ArmSmmu4KExecute=4,ArmSmmu4KPrivileged=8};
typedef struct {
    uint64_t iova, physical, bytes;
    unsigned permissions;          /* Read required; optional Write/Execute/Privileged. */
    unsigned writeback;            /* 0=normal NC, 1=normal WB/WA. */
    unsigned shareability;         /* 2=outer, 3=inner; explicit, no default. */
} ArmSmmu4KRange;
typedef struct {
    uint64_t root_physical;
    uint64_t mair;                 /* NC at index 0, WB/WA at index 1. */
    size_t table_pages, leaf_pages;
    unsigned start_level;
    unsigned upper_region;        /* 0=Build TTBR0, 1=BuildUpper TTBR1. */
} ArmSmmu4KResult;

/* Build inactive ARM LPAE stage-1 tables with ONLY 4K level-3 leaves.
 * Sorted disjoint low IOVA ranges; no sign extension or input conversion.
 * No resource may map the table pool. Conflicting cache/shareability/privilege
 * aliases refuse. Default 1/3 retains unprivileged PXN/UXN behavior. Execute
 * and Privileged explicitly describe DEVICE-stage1 accesses (e.g. firmware),
 * never CPU permissions or authorization to execute unauthenticated images.
 * All validation/capacity checks precede table writes. Failure zeros result
 * and leaves tables untouched. Success writes only result.table_pages pages.
 * Caller guarantees real accessible, disjoint storage, immutable inputs,
 * native-endian uint64_t table storage aligned to at least 8 bytes, actual
 * physical ownership and matching CPU attributes/cache maintenance.
 * NO MMIO, allocation, barriers, TLB operations or activation. This does NOT
 * prove hardware support, coherent walks or a live isolated GPU context. */
ArmSmmu4KStatus ArmSmmu4KBuild(const ArmSmmu4KConfig *config,
    const ArmSmmu4KRange *ranges, size_t range_count, uint64_t *tables,
    size_t table_capacity_pages, ArmSmmu4KResult *result);
/* Same native 4K format for TTBR1's upper, sign-extended address region.
 * IOVAs must already be in [2^64-2^input_bits,2^64); truncated low addresses
 * refuse. Uses the architectural partial-root index width. No lower-region
 * remapping, page-size conversion, MMIO or translation activation occurs. */
ArmSmmu4KStatus ArmSmmu4KBuildUpper(const ArmSmmu4KConfig *config,
    const ArmSmmu4KRange *ranges, size_t range_count, uint64_t *tables,
    size_t table_capacity_pages, ArmSmmu4KResult *result);
#ifdef __cplusplus
}
#endif
#endif
""",
    "bsd/dev/adreno/ArmSmmu4KContext.c": r"""/* SPDX-License-Identifier: MIT */
#include "ArmSmmu4KContext.h"
static int width_code(unsigned bits)
{
    switch(bits) {case 32:return 0;case 36:return 1;case 40:return 2;
        case 42:return 3;case 44:return 4;case 48:return 5;default:return -1;}
}
static unsigned width_bits(unsigned code)
{
    switch(code) {case 0:return 32;case 1:return 36;case 2:return 40;
        case 3:return 42;case 4:return 44;case 5:return 48;default:return 0;}
}
static int region_valid(const ArmSmmu4KConfig *c,const ArmSmmu4KResult *r,unsigned upper)
{
    if(!c || !r)return !c && !r;
    if(c->input_bits<32 || c->input_bits>48 || width_code(c->output_bits)<0 ||
        (c->table_physical&4095) || r->root_physical!=c->table_physical ||
        r->mair!=0xff44 || r->upper_region!=upper || !r->table_pages ||
        r->leaf_pages>c->leaf_budget || r->table_pages>UINT64_MAX/4096 ||
        r->start_level!=4-(c->input_bits-12+8)/9)return 0;
    uint64_t limit=UINT64_C(1)<<c->output_bits;
    return r->root_physical<limit && (uint64_t)r->table_pages*4096<=limit-r->root_physical;
}
ArmSmmu4KStatus ArmSmmu4KEncodeContext(const ArmSmmu4KContextConfig *c,
    ArmSmmu4KContextImage *out)
{
    if(!out)return ArmSmmu4KArgument;
    out->cbar=out->cba2r=out->tcr=out->tcr2=out->mair0=out->mair1=out->sctlr=0;
    out->reserved_zero=0;
    out->ttbr0=out->ttbr1=0;
    if(!c || (!c->lower && !c->upper) || c->asid>65535 || c->coherent_walk>1 ||
        c->stall_on_fault>1 || c->continue_after_fault>1 ||
        !region_valid(c->lower,c->lower_tables,0) || !region_valid(c->upper,c->upper_tables,1))return ArmSmmu4KArgument;
    unsigned va=width_bits((c->id2>>8)&15),pa=width_bits((c->id2>>4)&15);
    if(!(c->id0&(UINT32_C(1)<<30)) || !(c->id2&(1u<<12)) || !va || !pa)return ArmSmmu4KUnsupported;
    const ArmSmmu4KConfig *basis=c->lower?c->lower:c->upper;
    if(basis->output_bits>pa || (c->lower && c->lower->input_bits>va) ||
        (c->upper && (c->upper->input_bits>va || c->upper->output_bits!=basis->output_bits)))return ArmSmmu4KUnsupported;
    if(c->lower && c->upper) {
        const ArmSmmu4KResult *a=c->lower_tables,*b=c->upper_tables;
        if(a->root_physical<b->root_physical+(uint64_t)b->table_pages*4096 &&
           b->root_physical<a->root_physical+(uint64_t)a->table_pages*4096)return ArmSmmu4KOverlap;
    }
    ArmSmmu4KContextImage v;
    v.cbar=0x1f300; /* Stage1 translation, stage2 bypass; weakest bypass attrs. */
    v.cba2r=1;      /* AArch64. No stage2 VMID or guest translation. */
    v.tcr=UINT32_C(2)<<30; /* TG1=4K, TG0=4K. */
    unsigned walk=c->coherent_walk?0x3500:0x2000;
    if(c->lower)v.tcr|=walk|(64-c->lower->input_bits);
    else v.tcr|=1u<<7; /* EPD0 */
    if(c->upper)v.tcr|=(walk|(64-c->upper->input_bits))<<16;
    else v.tcr|=1u<<23; /* EPD1 */
    v.tcr2=(7u<<15)|(1u<<4)|(unsigned)width_code(basis->output_bits);
    v.ttbr0=(uint64_t)c->asid<<48;v.ttbr1=v.ttbr0;
    if(c->lower)v.ttbr0|=c->lower_tables->root_physical;
    if(c->upper)v.ttbr1|=c->upper_tables->root_physical;
    v.mair0=0xff44;v.mair1=0;
    v.sctlr=0x1067|(c->stall_on_fault<<7)|(c->continue_after_fault<<8);
    v.reserved_zero=0;
    *out=v;
    return ArmSmmu4KSuccess;
}
ArmSmmu4KStatus ArmSmmu4KValidateContextReadback(const ArmSmmu4KContextConfig *c,
    const ArmSmmu4KContextImage *observed)
{
    if(!observed)return ArmSmmu4KArgument;
    ArmSmmu4KContextImage expected;
    ArmSmmu4KStatus status=ArmSmmu4KEncodeContext(c,&expected);
    if(status!=ArmSmmu4KSuccess)return status;
    /* TCR2.TBI0/TBI1 (bits 5/6, top-byte ignore) are written 0 but may read 1: the sheng Adreno MMU-500 reads
     * 0x38071 for 0x38011 (int-008). Linux neither sets nor reads them back. With a 48-bit upstream bus the top
     * byte of a device address is zero, so ignoring it changes no translation. Only 0 -> 1 is accepted here. */
    const uint32_t tbi_set=observed->tcr2&~expected.tcr2&UINT32_C(0x60);
    /* SCTLR.ASIDPNE (bit 12) is written 1 but may read 0: the same SMMU reads 0x167 for 0x1167 (int-009). Linux
     * writes it and never reads it back. A shared ASID namespace is safe because every bank's ASID is the
     * caller's exclusive lease. Only 1 -> 0 is accepted. */
    const uint32_t asidpne_clear=expected.sctlr&~observed->sctlr&UINT32_C(0x1000);
    if(expected.cbar!=observed->cbar || expected.cba2r!=observed->cba2r ||
        expected.tcr!=observed->tcr || ((expected.tcr2^observed->tcr2)&~tbi_set) ||
        expected.mair0!=observed->mair0 || expected.mair1!=observed->mair1 ||
        ((expected.sctlr^observed->sctlr)&~asidpne_clear) || observed->reserved_zero || expected.ttbr0!=observed->ttbr0 ||
        expected.ttbr1!=observed->ttbr1)return ArmSmmu4KStateMismatch;
    return ArmSmmu4KSuccess;
}
""",
    "bsd/dev/adreno/ArmSmmu4KContext.h": r"""/* SPDX-License-Identifier: MIT */
#ifndef ARM_SMMU_4K_CONTEXT_H
#define ARM_SMMU_4K_CONTEXT_H
#include "ArmSmmu4K.h"
#ifdef __cplusplus
extern "C" {
#endif
typedef struct {
    /* A config/result pair from Build, BuildUpper or LivePrepare; NULL pair disables it.
     * A live arena may have zero mapped leaves while retaining its table topology.
     * Both enabled regions need distinct physical pools and equal OAS/MAIR.
     * The trusted caller retains actual pool ownership and immutable results. */
    const ArmSmmu4KConfig *lower, *upper;
    const ArmSmmu4KResult *lower_tables, *upper_tables;
    uint32_t id0, id2;       /* Raw SMMUv2 identification register values. */
    unsigned asid;          /* 0..65535, ownership managed by the caller. */
    unsigned coherent_walk; /* Explicit: 1=inner WBWA, 0=outer NC. */
    unsigned stall_on_fault, continue_after_fault; /* Each 0 or 1. */
} ArmSmmu4KContextConfig;
typedef struct {
    uint32_t cbar, cba2r, tcr, tcr2, mair0, mair1, sctlr, reserved_zero;
    uint64_t ttbr0, ttbr1;
} ArmSmmu4KContextImage;

/* Encode AArch64 stage1, stage2-bypass native4K SMMUv2 context registers.
 * Capability/width/result/refusal checks precede publishing an image. Failure
 * zeros it. Both TG0/TG1 select 4K even for a disabled region. No MMIO, power,
 * stream/context assignment, cache barriers, TLB operations or activation.
 * ID inputs are not proof that the caller read actual hardware. Inputs,
 * their pointed-to configs/results, and output must be disjoint and immutable
 * throughout the call; this is a trusted kernel integration boundary. */
ArmSmmu4KStatus ArmSmmu4KEncodeContext(const ArmSmmu4KContextConfig *,
    ArmSmmu4KContextImage *);
/* Compare all supplied readback fields with the freshly encoded expected
 * image. Caller must read real hardware and independently walk its actual
 * TTBR tables, verify ownership/coherency and handle faults/TLB lifetime.
 * Matching caller-supplied values alone never qualify an active GPU mapping. */
ArmSmmu4KStatus ArmSmmu4KValidateContextReadback(const ArmSmmu4KContextConfig *,
    const ArmSmmu4KContextImage *);
#ifdef __cplusplus
}
#endif
#endif
""",
    "bsd/dev/adreno/ArmSmmu4KMmio.c": r"""/* SPDX-License-Identifier: MIT */
#include "ArmSmmu4KMmio.h"
#if !defined(__aarch64__) || __BYTE_ORDER__ != __ORDER_LITTLE_ENDIAN__
#error Direct SMMUv2 MMIO binding requires little-endian AArch64
#endif
static int fits(const ArmSmmu4KMmio *m,size_t at,size_t bytes)
{return m && m->mapping && m->bytes && m->bytes-1<=UINTPTR_MAX-(uintptr_t)m->mapping && !((uintptr_t)m->mapping&7) && !(at&(bytes-1)) && at<=m->bytes && bytes<=m->bytes-at;}
static int read32(void *cookie,size_t at,uint32_t *out)
{ArmSmmu4KMmio *m=cookie;if(!out || !fits(m,at,4))return 1;*out=*(volatile uint32_t *)(m->mapping+at);return 0;}
static int read64(void *cookie,size_t at,uint64_t *out)
{ArmSmmu4KMmio *m=cookie;if(!out || !fits(m,at,8))return 1;*out=*(volatile uint64_t *)(m->mapping+at);return 0;}
static int write32(void *cookie,size_t at,uint32_t value)
{ArmSmmu4KMmio *m=cookie;if(!fits(m,at,4))return 1;*(volatile uint32_t *)(m->mapping+at)=value;return 0;}
static int write64(void *cookie,size_t at,uint64_t value)
{ArmSmmu4KMmio *m=cookie;if(!fits(m,at,8))return 1;*(volatile uint64_t *)(m->mapping+at)=value;return 0;}
static int barrier(void *cookie)
{(void)cookie;__asm__ volatile("dsb sy":::"memory");return 0;}
ArmSmmu4KStatus ArmSmmu4KBindMmio(ArmSmmu4KMmio *mapping,ArmSmmu4KIo *out)
{
    if(!out)return ArmSmmu4KArgument;
    *out=(ArmSmmu4KIo){0};
    if(!mapping || !mapping->mapping || ((uintptr_t)mapping->mapping&7) || mapping->bytes<0x2c || mapping->bytes-1>UINTPTR_MAX-(uintptr_t)mapping->mapping)return ArmSmmu4KArgument;
    out->cookie=mapping;out->register_bytes=mapping->bytes;out->read32=read32;out->read64=read64;
    out->write32=write32;out->write64=write64;out->barrier=barrier;
    return ArmSmmu4KSuccess;
}
""",
    "bsd/dev/adreno/ArmSmmu4KMmio.h": r"""/* SPDX-License-Identifier: MIT */
#ifndef ARM_SMMU_4K_MMIO_H
#define ARM_SMMU_4K_MMIO_H
#include "ArmSmmu4KProgram.h"
#ifdef __cplusplus
extern "C" {
#endif
typedef struct {volatile unsigned char *mapping;size_t bytes;} ArmSmmu4KMmio;
/* AArch64 little-endian direct volatile MMIO adapter, with dsb sy barriers.
 * Caller supplies an owned live Device mapping. This allocates/maps nothing,
 * powers nothing and cannot recover a synchronous external bus abort. All
 * inputs/output must be disjoint and retained for the I/O object's lifetime.
 * Never bind arbitrary physical/virtual addresses or ordinary user buffers
 * as a hardware mapping. Software tests are explicitly separate fixtures. */
ArmSmmu4KStatus ArmSmmu4KBindMmio(ArmSmmu4KMmio *,ArmSmmu4KIo *);
#ifdef __cplusplus
}
#endif
#endif
""",
    "bsd/dev/adreno/ArmSmmu4KProgram.c": r"""/* SPDX-License-Identifier: MIT */
#include "ArmSmmu4KProgram.h"
#define FSR_FAULT UINT32_C(0xc00001fe)
static int read_image(const ArmSmmu4KIo *io,size_t gr1,size_t cb,unsigned bank,
    ArmSmmu4KContextImage *v)
{
    v->reserved_zero=0;
    return io->read32(io->cookie,gr1+bank*4,&v->cbar) ||
        io->read32(io->cookie,gr1+0x800+bank*4,&v->cba2r) ||
        io->read32(io->cookie,cb+0x30,&v->tcr) ||
        io->read32(io->cookie,cb+0x10,&v->tcr2) ||
        io->read64(io->cookie,cb+0x20,&v->ttbr0) ||
        io->read64(io->cookie,cb+0x28,&v->ttbr1) ||
        io->read32(io->cookie,cb+0x38,&v->mair0) ||
        io->read32(io->cookie,cb+0x3c,&v->mair1) ||
        io->read32(io->cookie,cb,&v->sctlr);
}
static int write32(const ArmSmmu4KIo *io,size_t at,uint32_t value,ArmSmmu4KProgramResult *r)
{
    ++r->writes;return io->write32(io->cookie,at,value);
}
static int write64(const ArmSmmu4KIo *io,size_t at,uint64_t value,ArmSmmu4KProgramResult *r)
{
    ++r->writes;return io->write64(io->cookie,at,value);
}
/* TLBIASID (+0x610, value = ASID) or, with all set, TLBIALL (+0x618, value ignored), then TLBSYNC/TLBSTATUS. */
static ArmSmmu4KStatus sync_tlb(const ArmSmmu4KIo *io,size_t cb,unsigned asid,unsigned all,
    unsigned budget,ArmSmmu4KProgramResult *r)
{
    r->tlb_synchronized=0;
    if(io->barrier(io->cookie) || write32(io,cb+(all?0x618:0x610),all?0:asid,r) ||
        write32(io,cb+0x7f0,UINT32_MAX,r) || io->barrier(io->cookie))return ArmSmmu4KIoError;
    for(unsigned i=0;i<budget;++i) {
        uint32_t status;++r->poll_reads;
        if(io->read32(io->cookie,cb+0x7f4,&status))return ArmSmmu4KIoError;
        if(!(status&1)) {
            /* Order the completed device observation before callers recycle
             * normal-memory tables or publish subsequent context work. */
            if(io->barrier(io->cookie))return ArmSmmu4KIoError;
            r->tlb_synchronized=1;return ArmSmmu4KSuccess;
        }
    }
    return ArmSmmu4KTimeout;
}
static ArmSmmu4KStatus sync_asid(const ArmSmmu4KIo *io,size_t cb,unsigned asid,
    unsigned budget,ArmSmmu4KProgramResult *r)
{
    return sync_tlb(io,cb,asid,0,budget,r);
}
static ArmSmmu4KStatus disable_sync(const ArmSmmu4KIo *io,size_t cb,unsigned asid,
    unsigned budget,ArmSmmu4KProgramResult *r)
{
    r->must_retain_tables=1;r->disabled_verified=0;
    uint32_t value;
    if(write32(io,cb,0,r) || io->barrier(io->cookie) || io->read32(io->cookie,cb,&value))return ArmSmmu4KIoError;
    if(value)return ArmSmmu4KStateMismatch;
    r->disabled_verified=1;r->enabled=0;
    ArmSmmu4KStatus status=sync_asid(io,cb,asid,budget,r);
    if(status==ArmSmmu4KSuccess)r->must_retain_tables=0;
    return status;
}
static ArmSmmu4KStatus prepare(const ArmSmmu4KIo *io,unsigned bank,
    const ArmSmmu4KContextConfig *config,unsigned budget,ArmSmmu4KProgramResult *r,
    ArmSmmu4KContextConfig *actual,ArmSmmu4KContextImage *image,size_t *gr1)
{
    if(!r)return ArmSmmu4KArgument;
    *r=(ArmSmmu4KProgramResult){0};
    r->must_retain_tables=1;
    if(!io || !config || !io->read32 || !io->read64 || !io->write32 || !io->write64 ||
        !io->barrier || io->register_bytes<0x2c || !budget || budget>1048576 || bank>255)return ArmSmmu4KArgument;
    r->phase=1;
    if(io->read32(io->cookie,0x20,&r->id0) || io->read32(io->cookie,0x24,&r->id1) ||
        io->read32(io->cookie,0x28,&r->id2))return ArmSmmu4KIoError;
    unsigned shift=(r->id1>>31)?16:12;
    size_t pages=(size_t)1<<(((r->id1>>28)&7)+1);
    size_t stride=(size_t)1<<shift;
    unsigned banks=r->id1&255,s2=(r->id1>>16)&255;
    if(!banks || banks>pages || s2>banks || bank<s2 || bank>=banks ||
        io->register_bytes<2*pages*stride)return ArmSmmu4KUnsupported;
    *gr1=stride;r->context_offset=(pages+bank)*stride;
    if(r->context_offset>io->register_bytes || io->register_bytes-r->context_offset<0x7f8 ||
        *gr1+0x804+bank*4>io->register_bytes)return ArmSmmu4KBadRange;
    *actual=*config;actual->id0=r->id0;actual->id2=r->id2;
    return ArmSmmu4KEncodeContext(actual,image);
}
ArmSmmu4KStatus ArmSmmu4KProgramDisabledContext(const ArmSmmu4KIo *io,unsigned bank,
    const ArmSmmu4KContextConfig *config,unsigned budget,ArmSmmu4KProgramResult *r)
{
    ArmSmmu4KContextConfig actual;ArmSmmu4KContextImage image;size_t gr1;
    ArmSmmu4KStatus status=prepare(io,bank,config,budget,r,&actual,&image,&gr1);
    if(status!=ArmSmmu4KSuccess)return status;
    size_t cb=(size_t)r->context_offset;uint32_t sctlr;
    if(io->read32(io->cookie,cb,&sctlr))return ArmSmmu4KIoError;
    if(sctlr&1){r->enabled=1;return ArmSmmu4KBusy;}
    r->must_retain_tables=1;r->phase=2;
    /* A disabled owned bank only. TCR2/TCR precede all TTBR accesses. */
    if(write32(io,cb,0,r) || io->barrier(io->cookie) ||
        write32(io,gr1+0x800+bank*4,image.cba2r,r) || write32(io,gr1+bank*4,image.cbar,r) ||
        write32(io,cb+0x10,image.tcr2,r) || write32(io,cb+0x30,image.tcr,r) ||
        write64(io,cb+0x20,image.ttbr0,r) || write64(io,cb+0x28,image.ttbr1,r) ||
        write32(io,cb+0x38,image.mair0,r) || write32(io,cb+0x3c,image.mair1,r) ||
        write32(io,cb+0x58,UINT32_MAX,r)) {status=ArmSmmu4KIoError;goto failed;}
    status=sync_asid(io,cb,actual.asid,budget,r);if(status!=ArmSmmu4KSuccess)goto failed;
    r->phase=3;
    if(read_image(io,gr1,cb,bank,&r->readback)) {status=ArmSmmu4KIoError;goto failed;}
    r->readback_valid=1;
    /* Verify configuration while M is still zero; never enable a bad granule. */
    sctlr=r->readback.sctlr;r->readback.sctlr=image.sctlr;
    status=ArmSmmu4KValidateContextReadback(&actual,&r->readback);r->readback.sctlr=sctlr;
    if(status!=ArmSmmu4KSuccess || sctlr) {status=ArmSmmu4KStateMismatch;goto failed;}
    r->readback_valid=0;
    if(io->barrier(io->cookie) || write32(io,cb,image.sctlr,r) || io->barrier(io->cookie)) {status=ArmSmmu4KIoError;goto failed;}
    r->phase=4;
    if(read_image(io,gr1,cb,bank,&r->readback)) {status=ArmSmmu4KIoError;goto failed;}
    r->readback_valid=1;r->enabled=r->readback.sctlr&1;
    if(io->read32(io->cookie,cb+0x58,&r->fault_status)) {status=ArmSmmu4KIoError;goto failed;}
    status=ArmSmmu4KValidateContextReadback(&actual,&r->readback);if(status!=ArmSmmu4KSuccess)goto failed;
    if(r->fault_status&FSR_FAULT) {status=ArmSmmu4KFault;goto failed;}
    r->phase=5;r->enabled=1;return ArmSmmu4KSuccess;
failed:
    /* Even a reported failed write may have reached hardware. On uncertainty
     * retain all tables/leases; never claim safe recycling after timeout. */
    r->readback_valid=0;(void)disable_sync(io,cb,actual.asid,budget,r);
    r->phase=6;return status;
}
ArmSmmu4KStatus ArmSmmu4KDisableOwnedContext(const ArmSmmu4KIo *io,unsigned bank,
    const ArmSmmu4KContextConfig *config,unsigned budget,ArmSmmu4KProgramResult *r)
{
    ArmSmmu4KContextConfig actual;ArmSmmu4KContextImage image;size_t gr1;
    ArmSmmu4KStatus status=prepare(io,bank,config,budget,r,&actual,&image,&gr1);
    if(status!=ArmSmmu4KSuccess)return status;
    size_t cb=(size_t)r->context_offset;r->must_retain_tables=1;
    if(read_image(io,gr1,cb,bank,&r->readback))return ArmSmmu4KIoError;
    r->readback_valid=1;uint32_t sctlr=r->readback.sctlr;
    /* An enabled bank must match the owned image (ValidateContextReadback, with its documented read-only bits); a
     * disabled one is compared with SCTLR substituted. */
    if(sctlr)status=ArmSmmu4KValidateContextReadback(&actual,&r->readback);
    else {r->readback.sctlr=image.sctlr;status=ArmSmmu4KValidateContextReadback(&actual,&r->readback);r->readback.sctlr=sctlr;}
    if(status!=ArmSmmu4KSuccess)return status; /* Another context: do not touch. */
    r->readback_valid=0;status=disable_sync(io,cb,actual.asid,budget,r);r->phase=status==ArmSmmu4KSuccess?7:6;
    return status;
}

ArmSmmu4KStatus ArmSmmu4KObserveOwnedContext(const ArmSmmu4KIo *io,unsigned bank,
    const ArmSmmu4KContextConfig *config,ArmSmmu4KProgramResult *r)
{
    ArmSmmu4KContextConfig actual;ArmSmmu4KContextImage image;size_t gr1;
    ArmSmmu4KStatus status=prepare(io,bank,config,1,r,&actual,&image,&gr1);
    if(status!=ArmSmmu4KSuccess)return status;
    if(read_image(io,gr1,(size_t)r->context_offset,bank,&r->readback))return ArmSmmu4KIoError;
    r->readback_valid=1;r->enabled=r->readback.sctlr&1;
    status=ArmSmmu4KValidateContextReadback(&actual,&r->readback);
    if(status!=ArmSmmu4KSuccess)return status;
    if(io->read32(io->cookie,(size_t)r->context_offset+0x58,&r->fault_status) || io->barrier(io->cookie))return ArmSmmu4KIoError;
    if(r->fault_status&FSR_FAULT)return ArmSmmu4KFault;
    r->phase=8;return ArmSmmu4KSuccess;
}

static ArmSmmu4KStatus synchronize(const ArmSmmu4KIo *io,unsigned bank,
    const ArmSmmu4KContextConfig *config,unsigned all,unsigned budget,ArmSmmu4KProgramResult *r)
{
    if(!r)return ArmSmmu4KArgument;
    *r=(ArmSmmu4KProgramResult){0};r->must_retain_tables=1;
    if(!budget || budget>1048576)return ArmSmmu4KArgument;
    ArmSmmu4KStatus status=ArmSmmu4KObserveOwnedContext(io,bank,config,r);
    if(status!=ArmSmmu4KSuccess)return status;
    status=sync_tlb(io,(size_t)r->context_offset,config->asid,all,budget,r);
    if(status!=ArmSmmu4KSuccess)return status;
    ArmSmmu4KProgramResult after;
    status=ArmSmmu4KObserveOwnedContext(io,bank,config,&after);
    r->readback=after.readback;r->readback_valid=after.readback_valid;
    r->fault_status=after.fault_status;r->enabled=after.enabled;
    if(status!=ArmSmmu4KSuccess)return status;
    if(r->id0!=after.id0 || r->id1!=after.id1 || r->id2!=after.id2 ||
        r->context_offset!=after.context_offset)return ArmSmmu4KStateMismatch;
    r->phase=9;return ArmSmmu4KSuccess;
}
ArmSmmu4KStatus ArmSmmu4KSyncContextTlb(const ArmSmmu4KIo *io,uint64_t context_offset,unsigned asid,unsigned all,
    unsigned budget,ArmSmmu4KProgramResult *r)
{
    if(!r)return ArmSmmu4KArgument;
    *r=(ArmSmmu4KProgramResult){0};r->must_retain_tables=1;
    if(!io || !io->write32 || !io->read32 || !io->barrier || !budget || budget>1048576 || !context_offset ||
        context_offset>io->register_bytes || io->register_bytes-context_offset<0x7f8)return ArmSmmu4KArgument;
    r->context_offset=context_offset;
    ArmSmmu4KStatus status=sync_tlb(io,(size_t)context_offset,asid,all,budget,r);
    if(status==ArmSmmu4KSuccess)r->phase=9;
    return status;
}
ArmSmmu4KStatus ArmSmmu4KSynchronizeOwnedContext(const ArmSmmu4KIo *io,unsigned bank,
    const ArmSmmu4KContextConfig *config,unsigned budget,ArmSmmu4KProgramResult *r)
{return synchronize(io,bank,config,0,budget,r);}
ArmSmmu4KStatus ArmSmmu4KInvalidateAllOwnedContext(const ArmSmmu4KIo *io,unsigned bank,
    const ArmSmmu4KContextConfig *config,unsigned budget,ArmSmmu4KProgramResult *r)
{return synchronize(io,bank,config,1,budget,r);}
""",
    "bsd/dev/adreno/ArmSmmu4KProgram.h": r"""/* SPDX-License-Identifier: MIT */
#ifndef ARM_SMMU_4K_PROGRAM_H
#define ARM_SMMU_4K_PROGRAM_H
#include "ArmSmmu4KContext.h"
#ifdef __cplusplus
extern "C" {
#endif
/* Byte offsets are relative to one real, owned SMMUv2 MMIO mapping. All I/O
 * callbacks return 0 on success. read/write64 must perform actual aligned
 * 64-bit TTBR accesses; barrier orders table visibility and device writes.
 * A barrier is NOT cache cleaning. No callback may silently fake success. */
typedef struct {
    void *cookie;
    size_t register_bytes;
    int (*read32)(void *,size_t,uint32_t *);
    int (*read64)(void *,size_t,uint64_t *);
    int (*write32)(void *,size_t,uint32_t);
    int (*write64)(void *,size_t,uint64_t);
    int (*barrier)(void *);
} ArmSmmu4KIo;
typedef struct {
    uint64_t context_offset;
    uint32_t id0,id1,id2,phase,writes,poll_reads,fault_status;
    uint32_t readback_valid,enabled,disabled_verified,tlb_synchronized,must_retain_tables;
    ArmSmmu4KContextImage readback;
} ArmSmmu4KProgramResult;

/* REAL register programming primitive, not a device-discovery/ownership layer.
 * Caller MUST hold an exclusive bank/ASID/stream lease, keep the device powered
 * and clocked, quiesce/fault its streams, install its fault interrupt handler,
 * establish platform ACTLR/security requirements, and clean/publish real owned
 * native4K tables before calling. Every argument/result must be disjoint.
 * Reads actual ID0/ID1/ID2 through I/O and overrides config's supplied IDs.
 * Refuses enabled banks before any write. Enables SCTLR only after register
 * readback and bounded ASID invalidation/synchronization. No global reset,
 * stream reassignment or other bank is touched. On failure attempts disable
 * and sync; must_retain_tables stays set unless both are confirmed. Success
 * also retains table ownership while the installed context is active.
 * This does not walk tables or establish actual GPU execution/correctness. */
ArmSmmu4KStatus ArmSmmu4KProgramDisabledContext(const ArmSmmu4KIo *,unsigned bank,
    const ArmSmmu4KContextConfig *,unsigned poll_budget,ArmSmmu4KProgramResult *);
/* Read-only observation of actual IDs and all owned context registers. Requires
 * exact enabled native4K image and no pending context fault. Does not walk the
 * physical tables or establish ownership. Readback is a momentary observation;
 * callers retain resources, quiescence/exclusive lease and fault handling. */
ArmSmmu4KStatus ArmSmmu4KObserveOwnedContext(const ArmSmmu4KIo *,unsigned bank,
    const ArmSmmu4KContextConfig *,ArmSmmu4KProgramResult *);
/* Publish already cleaned descriptor changes with a real ASID invalidation
 * and bounded context TLBSYNC. Observe the complete enabled native4K image and
 * faults before and after. Caller exclusively owns this bank/ASID, serializes
 * all page-table updates and keeps every master quiesced. A barrier is not a
 * cache clean. No SCTLR/TTBR/stream writes or recovery/reset are performed.
 * Any failure retains all mappings/resources; success is not a GPU fence. */
ArmSmmu4KStatus ArmSmmu4KSynchronizeOwnedContext(const ArmSmmu4KIo *,unsigned bank,
    const ArmSmmu4KContextConfig *,unsigned poll_budget,ArmSmmu4KProgramResult *);
/* TLBIASID (or, with all set, TLBIALL) and the bounded TLBSYNC of the context bank at context_offset alone: no image or fault
 * observation. For a caller that observed this owned bank's image at that offset already and keeps it owned (the live updater
 * between its whole-verification updates). */
ArmSmmu4KStatus ArmSmmu4KSyncContextTlb(const ArmSmmu4KIo *,uint64_t context_offset,unsigned asid,unsigned all,
    unsigned poll_budget,ArmSmmu4KProgramResult *);
/* As ArmSmmu4KSynchronizeOwnedContext, but with TLBIALL for the bank instead of TLBIASID: every cached translation of the bank goes,
 * whatever ASID it was tagged with. */
ArmSmmu4KStatus ArmSmmu4KInvalidateAllOwnedContext(const ArmSmmu4KIo *,unsigned bank,
    const ArmSmmu4KContextConfig *,unsigned poll_budget,ArmSmmu4KProgramResult *);
/* Disable only if actual stage/format/roots/ASID/attributes still match the
 * expected owned context. Retain bank, mappings and tables on any uncertainty.
 * Does not release the caller's lease or power/stream/interrupt resources. */
ArmSmmu4KStatus ArmSmmu4KDisableOwnedContext(const ArmSmmu4KIo *,unsigned bank,
    const ArmSmmu4KContextConfig *,unsigned poll_budget,ArmSmmu4KProgramResult *);
#ifdef __cplusplus
}
#endif
#endif
""",
    "bsd/dev/adreno/ArmSmmu4KStreams.c": r"""/* SPDX-License-Identifier: MIT */
#include "ArmSmmu4KStreams.h"
#define FAULT (UINT32_C(2)<<16)
static int rd(const ArmSmmu4KIo *io,size_t at,uint32_t *v,ArmSmmu4KStreamResult *r)
{++r->reads;return io->read32(io->cookie,at,v);}
static int wr(const ArmSmmu4KIo *io,size_t at,uint32_t v,ArmSmmu4KStreamResult *r)
{++r->writes;return io->write32(io->cookie,at,v);}
static unsigned exids(uint32_t id){return (id>>8)&1;}
static uint32_t valid_smr(uint32_t id){return exids(id)?0:UINT32_C(1)<<31;}
static uint32_t valid_s2cr(uint32_t id){return exids(id)?1u<<10:0;}
static int valid(uint32_t id,uint32_t smr,uint32_t s2cr)
{return exids(id)?!!(s2cr&(1u<<10)):!!(smr&(UINT32_C(1)<<31));}
static ArmSmmu4KStatus global(const ArmSmmu4KIo *io,ArmSmmu4KStreamResult *r)
{
    if(!io || !io->read32 || !io->write32 || !io->barrier || io->register_bytes<0xc04)return ArmSmmu4KArgument;
    if(rd(io,0x20,&r->id0,r) || rd(io,0,&r->scr0,r) || rd(io,0x48,&r->global_fault,r))return ArmSmmu4KIoError;
    if(!(r->id0&(1u<<27)) || !(r->id0&255) || 0xc00u+4*(r->id0&255)>io->register_bytes)return ArmSmmu4KUnsupported;
    /* Real global enable (CLIENTPD clear), global fault reporting (GFRE/GFIE) and unmatched-stream fault
     * policy (USFCFG). Configuration-access fault reporting (GCFGFRE/GCFGFIE) is not required: Linux sets
     * it only in its own global reset, and firmware that owns sCR0 may leave it clear (an Adreno SMMU read
     * 0x002f0406). It reports bad register accesses, it does not change translation or bypass. */
    if((r->scr0&0x407)!=0x406 || !!(r->scr0&8)!=exids(r->id0))return ArmSmmu4KStateMismatch;
    return r->global_fault?ArmSmmu4KFault:ArmSmmu4KSuccess;
}
static ArmSmmu4KStatus scan(const ArmSmmu4KIo *io,const ArmSmmu4KStream *s,unsigned n,
    unsigned bank,unsigned attached,ArmSmmu4KStreamResult *r)
{
    unsigned slots=r->id0&255;uint32_t sidmask=exids(r->id0)?0xffffu:(1u<<((r->id0>>9)&15))-1;
    for(unsigned i=0;i<n;++i) {
        if(s[i].slot>=slots || (s[i].sid&~sidmask))return ArmSmmu4KArgument;
        for(unsigned j=0;j<i;++j)if(s[i].slot==s[j].slot || s[i].sid==s[j].sid)return ArmSmmu4KOverlap;
    }
    r->streams_verified=0;
    for(unsigned slot=0;slot<slots;++slot) {
        uint32_t smr,s2cr;
        if(rd(io,0x800+4*slot,&smr,r) || rd(io,0xc00+4*slot,&s2cr,r))return ArmSmmu4KIoError;
        unsigned own=n;
        for(unsigned i=0;i<n;++i)if(s[i].slot==slot){own=i;break;}
        if(own<n) {
            unsigned live=valid(r->id0,smr,s2cr);
            if(attached) {
                if(smr!=(valid_smr(r->id0)|s[own].sid) || s2cr!=(bank|valid_s2cr(r->id0)))return ArmSmmu4KStateMismatch;
            } else if((s2cr&~valid_s2cr(r->id0))!=FAULT ||
                (live && smr!=(valid_smr(r->id0)|s[own].sid)))return ArmSmmu4KBusy;
            ++r->streams_verified;
        } else if(valid(r->id0,smr,s2cr)) {
            if(!(s2cr&(3u<<16)) && (s2cr&255)==bank)return ArmSmmu4KBusy;
            uint32_t mask=(smr>>16)&(exids(r->id0)?0xffffu:0x7fffu),id=smr&0xffff;
            for(unsigned i=0;i<n;++i)if(!((s[i].sid^id)&~mask&sidmask))return ArmSmmu4KOverlap;
        }
    }
    return ArmSmmu4KSuccess;
}
ArmSmmu4KStatus ArmSmmu4KCheckFaultedStreams(const ArmSmmu4KIo *io,const ArmSmmu4KStream *s,
    unsigned n,unsigned bank,ArmSmmu4KStreamResult *r)
{
    if(!r)return ArmSmmu4KArgument;
    *r=(ArmSmmu4KStreamResult){0};r->must_retain_resources=1;
    if(!s || !n || n>8 || bank>255)return ArmSmmu4KArgument;
    ArmSmmu4KStatus status=global(io,r);if(status)return status;
    return scan(io,s,n,bank,0,r);
}
static int quarantine(const ArmSmmu4KIo *io,const ArmSmmu4KStreamState *state,unsigned count,ArmSmmu4KStreamResult *r)
{
    r->streams_faulted=0;int failed=0;
    for(unsigned i=0;i<count;++i) {
        size_t at=0xc00+4*state->streams[i].slot;uint32_t value;
        /* First stop translation. Only after confirmed FAULT may we restore
         * the exact owned SID and make EXIDS matching valid again. This also
         * handles an indeterminate/failed SMR publication without activating
         * an old or corrupted SID from an initially invalid slot. */
        size_t smr=0x800+4*state->streams[i].slot;
        uint32_t match=valid_smr(state->id0)|state->streams[i].sid;
        if(wr(io,at,FAULT,r) || io->barrier(io->cookie) || rd(io,at,&value,r) || value!=FAULT ||
            wr(io,smr,match,r) || io->barrier(io->cookie) || rd(io,smr,&value,r) || value!=match ||
            wr(io,at,FAULT|valid_s2cr(state->id0),r) || io->barrier(io->cookie) ||
            rd(io,at,&value,r) || value!=(FAULT|valid_s2cr(state->id0)))failed=1;
        else ++r->streams_faulted;
    }
    return failed;
}
static ArmSmmu4KStatus observe(const ArmSmmu4KIo *io,const ArmSmmu4KStreamState *s,
    const ArmSmmu4KContextConfig *c,ArmSmmu4KStreamResult *r)
{
    ArmSmmu4KStatus status=global(io,r);if(status)return status;
    if(r->id0!=s->id0 || r->scr0!=s->scr0)return ArmSmmu4KStateMismatch;
    status=ArmSmmu4KObserveOwnedContext(io,s->bank,c,&r->context);if(status)return status;
    status=scan(io,s->streams,s->count,s->bank,1,r);if(status)return status;
    return io->barrier(io->cookie)?ArmSmmu4KIoError:ArmSmmu4KSuccess;
}
ArmSmmu4KStatus ArmSmmu4KObserveStreams(const ArmSmmu4KIo *io,const ArmSmmu4KStreamState *s,
    const ArmSmmu4KContextConfig *c,ArmSmmu4KStreamResult *r)
{
    if(!r)return ArmSmmu4KArgument;
    *r=(ArmSmmu4KStreamResult){0};r->must_retain_resources=1;
    if(!s || !s->attached || s->poisoned || !s->count || s->count>8)return ArmSmmu4KArgument;
    return observe(io,s,c,r);
}
ArmSmmu4KStatus ArmSmmu4KObserveOwnedStreams(const ArmSmmu4KIo *io,const ArmSmmu4KStreamState *s,
    const ArmSmmu4KContextConfig *c,ArmSmmu4KStreamResult *r)
{
    if(!r)return ArmSmmu4KArgument;
    *r=(ArmSmmu4KStreamResult){0};r->must_retain_resources=1;
    if(!s || !s->attached || s->poisoned || !s->count || s->count>8)return ArmSmmu4KArgument;
    ArmSmmu4KStatus status=global(io,r);if(status)return status;
    if(r->id0!=s->id0 || r->scr0!=s->scr0)return ArmSmmu4KStateMismatch;
    status=ArmSmmu4KObserveOwnedContext(io,s->bank,c,&r->context);if(status)return status;
    for(unsigned i=0;i<s->count;++i) {
        uint32_t smr,s2cr;
        if(rd(io,0x800+4*s->streams[i].slot,&smr,r) || rd(io,0xc00+4*s->streams[i].slot,&s2cr,r))return ArmSmmu4KIoError;
        if(smr!=(valid_smr(r->id0)|s->streams[i].sid) || s2cr!=(s->bank|valid_s2cr(r->id0)))return ArmSmmu4KStateMismatch;
        ++r->streams_verified;
    }
    return io->barrier(io->cookie)?ArmSmmu4KIoError:ArmSmmu4KSuccess;
}
ArmSmmu4KStatus ArmSmmu4KAttachStreams(const ArmSmmu4KIo *io,ArmSmmu4KStreamState *state,
    const ArmSmmu4KStream *s,unsigned n,unsigned bank,const ArmSmmu4KContextConfig *c,ArmSmmu4KStreamResult *r)
{
    if(!r)return ArmSmmu4KArgument;
    *r=(ArmSmmu4KStreamResult){0};r->must_retain_resources=1;
    if(!state || !s || !n || n>8 || bank>255)return ArmSmmu4KArgument;
    if(state->attempted || state->attached || state->poisoned)return ArmSmmu4KBusy;
    r->phase=1;ArmSmmu4KStatus status=global(io,r);if(status)return status;
    status=ArmSmmu4KObserveOwnedContext(io,bank,c,&r->context);if(status)return status;
    status=scan(io,s,n,bank,0,r);if(status)return status;
    state->attempted=1;state->id0=r->id0;state->scr0=r->scr0;state->count=n;state->bank=bank;
    for(unsigned i=0;i<n;++i)state->streams[i]=s[i];
    unsigned touched=0;r->phase=2;
    for(unsigned i=0;i<n;++i) {
        uint32_t value;size_t smr=0x800+4*s[i].slot,s2cr=0xc00+4*s[i].slot;
        touched=i+1;
        /* In EXIDS mode make this leased slot invalid until its new SID is
         * installed. All masters are quiesced, and unmatched SIDs fault. */
        if(wr(io,s2cr,bank,r) || io->barrier(io->cookie) || rd(io,s2cr,&value,r)) {status=ArmSmmu4KIoError;goto failed;}
        if(value!=bank){status=ArmSmmu4KStateMismatch;goto failed;}
        if(wr(io,smr,valid_smr(r->id0)|s[i].sid,r) || io->barrier(io->cookie) || rd(io,smr,&value,r)) {status=ArmSmmu4KIoError;goto failed;}
        if(value!=(valid_smr(r->id0)|s[i].sid)){status=ArmSmmu4KStateMismatch;goto failed;}
        if(exids(r->id0) && (wr(io,s2cr,bank|valid_s2cr(r->id0),r) || io->barrier(io->cookie))) {status=ArmSmmu4KIoError;goto failed;}
    }
    r->phase=3;status=observe(io,state,c,r);if(status)goto failed;
    state->attached=1;r->phase=4;return ArmSmmu4KSuccess;
failed:
    state->poisoned=1;state->attached=0;r->phase=5;
    (void)quarantine(io,state,touched,r);return status;
}
ArmSmmu4KStatus ArmSmmu4KFaultStreams(const ArmSmmu4KIo *io,ArmSmmu4KStreamState *s,ArmSmmu4KStreamResult *r)
{
    if(!r)return ArmSmmu4KArgument;
    *r=(ArmSmmu4KStreamResult){0};r->must_retain_resources=1;
    if(!s || !s->attached || s->poisoned || !s->count || s->count>8)return ArmSmmu4KArgument;
    ArmSmmu4KStatus status=global(io,r);if(status)return status;
    if(r->id0!=s->id0 || r->scr0!=s->scr0)return ArmSmmu4KStateMismatch;
    status=scan(io,s->streams,s->count,s->bank,1,r);if(status)return status;
    r->phase=6;
    if(quarantine(io,s,s->count,r)){s->poisoned=1;s->attached=0;return ArmSmmu4KIoError;}
    s->attached=0;r->phase=7;return ArmSmmu4KSuccess;
}
""",
    "bsd/dev/adreno/ArmSmmu4KStreams.h": r"""/* SPDX-License-Identifier: MIT */
#ifndef ARM_SMMU_4K_STREAMS_H
#define ARM_SMMU_4K_STREAMS_H
#include "ArmSmmu4KProgram.h"
#ifdef __cplusplus
extern "C" {
#endif
typedef struct {unsigned slot;uint16_t sid;} ArmSmmu4KStream;
typedef struct {
    unsigned attempted,attached,poisoned,count,bank;
    uint32_t id0,scr0;
    ArmSmmu4KStream streams[8];
} ArmSmmu4KStreamState;
typedef struct {
    unsigned phase,reads,writes,streams_verified,streams_faulted,must_retain_resources;
    uint32_t id0,scr0,global_fault;
    ArmSmmu4KProgramResult context;
} ArmSmmu4KStreamResult;
/* Read-only preflight of global fault policy, target faulting slots and all
 * conflicting live routes, including unrelated SIDs using the selected bank.
 * Intended before programming a disabled context under the same global lease. */
ArmSmmu4KStatus ArmSmmu4KCheckFaultedStreams(const ArmSmmu4KIo *,const ArmSmmu4KStream *,
    unsigned count,unsigned bank,ArmSmmu4KStreamResult *);
/* Native SMMUv2 exact stream matching (SMS), both legacy and EXIDS layouts.
 * Caller owns the listed slots, bank/ASID, mappings and a global configuration
 * lock. All client masters MUST remain quiesced until successful attachment.
 * Requires live powered MMIO and installed context/global fault handlers,
 * active native4K context/tables with verified physical ownership/coherence,
 * and global fault-on-unmatched (no bypass). Global setup/quirks and context
 * creation belong to the platform; no global reset or mask probing occurs.
 * All target S2CRs must already fault; valid target SMRs must be exact matches.
 * Every other active SMR is checked for overlapping requested SIDs. No masked
 * attachment, bypass, privilege override, implicit slot selection or context
 * reassignment is supported. Reads actual ID0 and enabled context registers.
 * Inputs/state/result must be disjoint; state is zero-initialized and remains
 * exclusively owned. Configuration/tables remain immutable while attached.
 * Writes S2CR before publishing SMR; EXIDS keeps EXIDVALID clear until the
 * exact SMR has been read back. Success rereads actual context/stream state.
 * Any failure after a mutation attempt faults only the leased touched slots,
 * poisons state and forbids replay. Resources are retained on EVERY outcome.
 * Successful software I/O fixtures are not proof of active hardware tables. */
ArmSmmu4KStatus ArmSmmu4KAttachStreams(const ArmSmmu4KIo *,ArmSmmu4KStreamState *,
    const ArmSmmu4KStream *,unsigned count,unsigned bank,const ArmSmmu4KContextConfig *,ArmSmmu4KStreamResult *);
/* Read-only, checks all routes/conflicts/global fault policy and complete
 * enabled native4K context image. No fault clear or recovery is synthesized. */
ArmSmmu4KStatus ArmSmmu4KObserveStreams(const ArmSmmu4KIo *,const ArmSmmu4KStreamState *,
    const ArmSmmu4KContextConfig *,ArmSmmu4KStreamResult *);
/* Read-only, the global fault policy, the complete enabled native4K context
 * image and the exact owned routes, without the scan of every other slot for
 * conflicting routes: a fixed read count however many slots the SMMU has. A
 * route another agent added later is only seen by ArmSmmu4KObserveStreams,
 * which a caller observing this way must still run at a bounded interval. */
ArmSmmu4KStatus ArmSmmu4KObserveOwnedStreams(const ArmSmmu4KIo *,const ArmSmmu4KStreamState *,
    const ArmSmmu4KContextConfig *,ArmSmmu4KStreamResult *);
/* Require exact owned active routes before changing them to FAULT. SMRs stay
 * valid, so those SIDs remain blocked. Does not drain transactions/TLBs, stop
 * devices, disable context, release ownership or authorize freeing tables.
 * Failure poisons state; external real reset/recovery is required. */
ArmSmmu4KStatus ArmSmmu4KFaultStreams(const ArmSmmu4KIo *,ArmSmmu4KStreamState *,ArmSmmu4KStreamResult *);
#ifdef __cplusplus
}
#endif
#endif
""",
    "bsd/dev/adreno/LICENSE.ArmSmmu4K": r"""MIT License

Copyright (c) 2026 ArmSmmu4K contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
""",
    "bsd/dev/adreno/SOURCE.txt": r"""ArmSmmu4K 4d0d6598b1a36aeec3de01091893fa6660e49388 (2026-10-20)
""",
}

# What bsd/conf/files gets for each stage (attribute "standard": always built; the
# driver is inert unless the boot-arg turns it on).
CONF_LINES = {
    STAGE_P0: [
        "bsd/dev/lafa_gpu.c\t\t\t\tstandard",
    ],
    STAGE_P1: [
        "bsd/dev/lafa_gpu.c\t\t\t\tstandard",
        "bsd/dev/adreno/ArmSmmu4K.c\t\t\tstandard",
        "bsd/dev/adreno/ArmSmmu4KContext.c\t\tstandard",
        "bsd/dev/adreno/ArmSmmu4KProgram.c\t\tstandard",
        "bsd/dev/adreno/ArmSmmu4KStreams.c\t\tstandard",
        "bsd/dev/adreno/ArmSmmu4KMmio.c\t\t\tstandard",
    ],
}


def note(message):
    print("patch-kernel-gpu: " + message)


def problem(message):
    print("patch-kernel-gpu: " + message, file=sys.stderr)


def read_text(path):
    with path.open("r", encoding="utf-8", errors="surrogateescape", newline="") as f:
        return f.read()


def write_text(path, text):
    """Write in the tree's own line endings (xnu tarball LF, a Windows checkout CRLF)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", errors="surrogateescape", newline="") as f:
        f.write(text)


def to_lf(text):
    return text.replace("\r\n", "\n")


def tree_check(root):
    """The tree has to be the post-xnu/apply.sh HakiOS source tree."""
    for rel in ("bsd/conf/files", BSD_INIT_PATH):
        if not (root / rel).is_file():
            problem(f"{root}/{rel} not found (is this an xnu source tree?)")
            return False
    return True


def adreno_conflict(root):
    """The upstream driver in drivers/gpu is the SC7280 Adreno 642L: a different GPU."""
    master = root / "config" / "MASTER.hakios"
    if not master.is_file():
        return None
    text = read_text(master)
    if re.search(r"^\s*options\s+HAKIOS_ADRENO\b", text, re.MULTILINE):
        return "config/MASTER.hakios builds options HAKIOS_ADRENO (the Adreno 642L driver)"
    if re.search(r"#\s*HAKIOS_DRIVERS\s*=\s*\[[^\]]*\bhakios_adreno\b", text):
        return "config/MASTER.hakios has hakios_adreno built in"
    return None


def ensure_conf(root, stage, check):
    path = root / "bsd/conf/files"
    original = read_text(path)
    crlf = "\r\n" in original
    text = to_lf(original)
    block = "\n".join([CONF_BEGIN] + ["%s" % line for line in CONF_LINES[stage]] + [CONF_END]) + "\n"

    pattern = re.compile(re.escape(CONF_BEGIN) + r".*?" + re.escape(CONF_END) + r"\n", re.DOTALL)
    matches = list(pattern.finditer(text))
    if len(matches) > 1:
        problem(f"bsd/conf/files has {len(matches)} HAKIOS-LAFA-GPU blocks, expected at most 1")
        return False, "conf: bad"
    if matches:
        old = matches[0].group(0)
        if old == block:
            return True, "conf: already registered"
        if check:
            note("WOULD update the HAKIOS-LAFA-GPU block of bsd/conf/files")
            return True, "conf: would update"
        text = text[:matches[0].start()] + block + text[matches[0].end():]
        write_text(path, text.replace("\n", "\r\n") if crlf else text)
        return True, "conf: updated"
    count = text.count(CONF_ANCHOR)
    if count != 1:
        problem(
            'bsd/conf/files: expected exactly one "# end of the HakiOS drivers" anchor '
            f"(found {count}); the HakiOS block is made by tools/hakios-config.py kernel, "
            "is xnu/apply.sh + `make config` done?"
        )
        return False, "conf: MISS"
    if check:
        note("WOULD add the HAKIOS-LAFA-GPU block after the HakiOS drivers block")
        return True, "conf: would add"
    at = text.index(CONF_ANCHOR) + len(CONF_ANCHOR)
    text = text[:at] + block + text[at:]
    write_text(path, text.replace("\n", "\r\n") if crlf else text)
    return True, "conf: added"


def stage_of(text):
    """(stage, ok) from the generated file itself; stage None if it is not ours."""
    if MARK not in text:
        return None, False
    match = re.search(re.escape(STAGE_MARK) + r":\s*(p[0-9]+)", text)
    if not match:
        return None, False
    return match.group(1), True


def ensure_gpu_c(root, stage, check):
    path = root / GPU_C_PATH
    content = GPU_C[stage]
    if path.is_file():
        text = read_text(path)
        if MARK not in text:
            problem(
                f"{GPU_C_PATH} exists but is not made by this script (no {MARK} marker); "
                "refusing to overwrite it -- use a clean tree"
            )
            return False, "gpu.c: foreign file"
        old_stage, labelled = stage_of(text)
        if not labelled:
            problem(f"{GPU_C_PATH} has no {STAGE_MARK} label; refusing to guess its stage")
            return False, "gpu.c: no stage label"
        if old_stage == stage:
            return True, f"gpu.c: already {stage}"
        order = {STAGE_P0: 0, STAGE_P1: 1}
        if order.get(stage, 0) < order.get(old_stage, 0):
            problem(
                f"{GPU_C_PATH} is at stage {old_stage}, requested {stage}: downgrades are "
                "refused (use a clean tree or --stage " + old_stage + ")"
            )
            return False, "gpu.c: downgrade"
        if check:
            note(f"WOULD upgrade {GPU_C_PATH} from {old_stage} to {stage}")
            return True, f"gpu.c: would upgrade to {stage}"
        write_text(path, content)
        return True, f"gpu.c: upgraded {old_stage} -> {stage}"
    if check:
        note(f"WOULD write {GPU_C_PATH} ({len(content)} bytes, stage {stage})")
        return True, f"gpu.c: would write {stage}"
    write_text(path, content)
    return True, f"gpu.c: wrote {stage}"


def ensure_adreno(root, check):
    """The ArmSmmu4K library: write only if absent or identical; never clobber a different copy."""
    written = 0
    for rel, content in ADRENO_FILES.items():
        path = root / rel
        if path.is_file():
            if read_text(path) == content:
                continue
            problem(
                f"{rel} exists with different content; this tree has another ArmSmmu4K -- "
                "refusing to overwrite third-party code"
            )
            return False, "adreno: conflicting " + rel
        if check:
            note(f"WOULD write {rel}")
        else:
            write_text(path, content)
            written += 1
    return True, f"adreno: {len(ADRENO_FILES)} files" + ("" if written == 0 else f" ({written} written)")


def ensure_bsd_init(root, check):
    path = root / BSD_INIT_PATH
    original = read_text(path)
    crlf = "\r\n" in original
    text = to_lf(original)

    if MARK in text:
        if "lafa_gpu_init();" not in text:
            problem(
                f"{BSD_INIT_PATH} carries {MARK} but not the lafa_gpu_init() call; "
                "half-applied tree -- revert bsd_init.c or fix it by hand"
            )
            return False, "bsd_init: half applied"
        return True, "bsd_init: already hooked"

    count = text.count(BSD_INIT_ANCHOR)
    if count != 1:
        problem(
            f"{BSD_INIT_PATH}: expected exactly one bsd_init_kprintf(\"done\\\\n\"); "
            f"anchor, found {count}"
        )
        return False, "bsd_init: MISS"
    if check:
        note(f'WOULD insert the lafa_gpu_init() call before bsd_init_kprintf("done\\n")')
        return True, "bsd_init: would hook"
    at = text.index(BSD_INIT_ANCHOR)
    text = text[:at] + BSD_INIT_BLOCK + text[at:]
    write_text(path, text.replace("\n", "\r\n") if crlf else text)
    return True, "bsd_init: hooked"


def usage(program):
    print(
        f"usage: {program} <xnu-source-tree> [--stage p0|p1] [--check] [--force]\n"
        "  p0 = read-only GPU probe (default), p1 = p0 + GMU SMMU context/cold start/HFI",
        file=sys.stderr,
    )


def main(argv):
    tree = None
    stage = STAGE_P0
    check = False
    force = False
    args = list(argv[1:])
    while args:
        arg = args.pop(0)
        if arg == "--check":
            check = True
        elif arg == "--force":
            force = True
        elif arg == "--stage":
            if not args:
                usage(argv[0])
                return 2
            stage = args.pop(0)
        elif arg.startswith("--stage="):
            stage = arg.split("=", 1)[1]
        elif arg in ("-h", "--help"):
            print(__doc__)
            return 0
        elif arg.startswith("-"):
            problem(f"unknown option {arg}")
            usage(argv[0])
            return 2
        elif tree is None:
            tree = arg
        else:
            problem(f"unexpected argument {arg}")
            usage(argv[0])
            return 2
    if tree is None:
        usage(argv[0])
        return 2
    if stage not in (STAGE_P0, STAGE_P1):
        problem(
            f"stage {stage} is not implemented in this skeleton: it covers P0 ({STAGE_P0}, "
            "reference 0162) and P1 (" + STAGE_P1 + ", 0163..0168). P2 (GPU SMMU/SQE/CP), "
            "P3 (submit/user client) and P4 (Metal) are mapped in docs/GPU-PORT-PLAN.md."
        )
        return 2

    root = Path(tree)
    note(f"tree {root.resolve()} stage {stage}" + (" (check only)" if check else ""))
    if not tree_check(root):
        return 1
    conflict = adreno_conflict(root)
    if conflict:
        if not force:
            problem(
                conflict + " -- that driver is the SC7280 Adreno 642L and must stay off on this "
                "phone; disable CONFIG_HAKIOS_ADRENO (docs/GPU-PORT-PLAN.md) or pass --force"
            )
            return 1
        note("warning: " + conflict + "; continuing because of --force")

    results = []
    ok, message = ensure_gpu_c(root, stage, check)
    results.append(message)
    if not ok:
        return 1
    if stage == STAGE_P1:
        ok, message = ensure_adreno(root, check)
        results.append(message)
        if not ok:
            return 1
    ok, message = ensure_conf(root, stage, check)
    results.append(message)
    if not ok:
        return 1
    ok, message = ensure_bsd_init(root, check)
    results.append(message)
    if not ok:
        return 1

    for message in results:
        note("  " + message)
    if check:
        note("check only: nothing written")
        return 0
    note(f"stage {stage} is in the tree")
    note("boot-arg: lafa_gpu=<1..7> on the loader's command line (0/absent = off); this needs a "
         "loader change, but no kernel default is turned on, so a wrong value cannot reach the GPU")
    note("levels: 1 = read-only probe, 2 = CX power/SMMU clock, 3 = GPLL0 + GPU_INIT_REGS, "
         "4 = GMU SMMU context, 5 = GMU cold start (needs firmware pack, P1b), 6 = HFI perf table, "
         "7 = HFI start")
    if stage == STAGE_P1:
        note("EXPECTED: level 5 stops with \"no firmware pack\" until P1b (docs/GPU-PORT-PLAN.md)")
    note("next: P2 (GPU SMMU/SQE/CP) is reference 0169..0176, not in this skeleton")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
