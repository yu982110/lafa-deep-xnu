/*
 * lafa (Realme GT8 Pro, SM8850): paste into xnuloader/platform_private.h next to annibale and
 * add &platform_lafa to platforms[] (tier-0 lafa port of the K90 HackiOS architecture).
 * GIC/CPU from lafa.dtb (arm,gic-v3 at 0x17000000/0x17080000; 8 cores; 6 small).
 */
static const struct platform platform_lafa = {
	.name = "lafa",
	.io_base = 0x00400000, .io_size = 0x3FC00000,
	.gic_dist = 0x17000000, .gic_redist = 0x17080000,
	.gic_redist_size = 0x200000, .gic_redist_stride = 0x40000,
	.uart = 0,
	.log_other_cpu = 1,
	.cores = 8, .core_mpidr = {0, 0x100, 0x200, 0x300, 0x400, 0x500, 0x10000, 0x10100},
	.small_cores = 0x3f,
	.fb_base = 0xFC800000,
};
