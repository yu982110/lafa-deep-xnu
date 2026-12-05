/*
 * The touch screen of the realme GT8 Pro (lafa): a Synaptics S3910 on QUPv3 wrapper 4 SE0,
 * read by bit-banged GPIO SPI and decoded as TouchComm v1, as a source of touches for
 * /dev/hakios-touch (sys/hakios.input.h). Only with boot-arg synaptics=1.
 *
 * Ported, on 2026-11-13, from the OnePlus 13 (dodge) HakiOS device repository
 * (github.com/wuxianlin/hackios-os_devices_oneplus-dodge, main, commit 6bb5477a of
 * 2026-10-31; the file is drivers/input/hakios.dodge_touch.c), where this exact driver
 * was seen working on a Snapdragon 8 Elite (SM8750, Adreno 830, SPMI v7, gen8): power
 * chain (AVDD through the SPMI write side, VDD_IO through an RPMh LDO vote), bit-banged
 * SPI at ~1 MHz, TouchComm identify/app-info/report config, then a 1 ms poll. dodge's
 * private headers (hakios.dodge_touch_hw.h / _report.h) were inlined here: the kernel's
 * configuration system only copies files named in a driver's `conf`, and only accepts
 * .c/.cpp entries, not headers.
 *
 * What changed for lafa: the hardware constants in the table below (SM8850's apps RSC,
 * SPMI arbiter addresses, PMIC GPIO for AVDD, RPMh LDO name) and the pins. The protocol
 * layer (TouchComm v1, CRC off, firmware-default report config, generic report-config
 * interpreter) is unchanged -- S3910 and S3910P speak it the same way.
 *
 * Where every number comes from (all [看到] in phone/lafa.dts, the tree extracted from
 * the phone; see docs/touch-plan.md and docs/TOUCH-PORT-NOTES.md):
 *
 *   item               lafa value                   evidence / what dodge used
 *   TLMM base          0x0f100000                   pinctrl@f000000 + 0x100000; dodge same
 *   apps RSC drv-2     0x18920000                   lafa.dts:8207 rsc@18900000, reg drv-2,
 *                                                   qcom,tcs-offset=0xd00 (lafa.dts:8210-8215);
 *                                                   dodge: 0x16520000 (SM8750)
 *   cmd-db             0x81c60000                   aop_cmd_db_region@81c60000; dodge same
 *   SPMI arbiter core  0x0c400000 (size 0x3000)    lafa.dts:10367 arbiter@c400000 "core";
 *   SPMI arbiter obs   0x0c4c0000                  "obsrvr"; dodge: 0x0c440000 (SM8750)
 *   SPMI arbiter chnls 0x0c900000 (size 0x400000)  "chnls"; dodge: 0x0c500000
 *   SPI pins           48 MISO, 49 MOSI, 50 CLK, 51 CS   lafa.dts:4295-4390 qup4_se0_l0..l3
 *   IRQ pin            TLMM 158                    lafa.dts:26087 (0x9e), active low, pull-up
 *   RESET pin          TLMM 159                    lafa.dts:26091 (0x9f), active low
 *   AVDD enable        pmh0110 (USID 3) GPIO 9     lafa.dts:26088 enable2v8_gpio = <0x709 0x09 1>;
 *                                                   pinctrl@8800 is 0x709, so ppid 0x390; dodge:
 *                                                   PM8550VS GPIO3, ppid 0x98a (slave 9)
 *   IOVDD              RPMh LDO "L4B_E0" 1.8 V     lafa.dts:8553-8561 rpmh-regulator-l4b-e0,
 *                                                   qcom,resource-name="L4B_E0", pmh0101_l4;
 *                                                   dodge: cmd-db "ldob4" (SM8750), kept as fallback
 *   IC                 Synaptics S3910            lafa.dts:26079 synaptics_tcm@0 chip-name "S3910"
 *   coordinates        from app info              lafa.dts:26097 panel-coords=0x3840/0x7a80 (x10);
 *                                                   the firmware's app info is authoritative
 *
 * Status: written, not yet run on lafa. Nothing is touched unless synaptics=1; every
 * bus/power constant can be overridden from the command line for a bring-up run (see
 * "boot arguments" below), so a wrong address is a logged failure, not a kernel rebuild.
 *
 * Boot arguments:
 *   synaptics=1                 start (anything else leaves the controller alone)
 *   synaptics_rsc=PHYS         apps RSC drv-2 base            (default 0x18920000)
 *   synaptics_db=PHYS          aop cmd-db base                (default 0x81c60000)
 *   synaptics_spmi_core=PHYS   SPMI arbiter core              (default 0x0c400000)
 *   synaptics_spmi_obs=PHYS    SPMI arbiter observer          (default 0x0c4c0000)
 *   synaptics_spmi_chn=PHYS    SPMI arbiter channels          (default 0x0c900000)
 *   synaptics_avdd_ppid=N      AVDD GPIO's SPMI ppid          (default 0x390)
 *   synaptics_avdd_apid=N      its APID, to skip the scan      (default: scan)
 *   synaptics_avdd=0           do not power-cycle AVDD
 *   synaptics_iovdd=0          do not vote VDD_IO
 *   synaptics_iovdd_name=STR   cmd-db LDO resource name        (default L4B_E0, then ldob4)
 *   synaptics_iovdd_mv=N       VDD_IO millivolts               (default 1800)
 *   synaptics_iovdd_mode=N     RPMh mode command               (default 4)
 *   synaptics_pin_irq=N        IRQ TLMM pin                    (default 158)
 *   synaptics_pin_reset=N      RESET TLMM pin                  (default 159)
 *   synaptics_bang_us=N        extra delay per SPI edge, us    (default 0)
 *   synaptics_step=MS          delay before each stage, ms     (default 0; bring-up)
 *   synaptics_flip=BITS        mirror/rotate the reported coordinates: 1 x, 2 y, 4 swap
 *   synaptics_poll_us=N        poll period, us                (default 1000)
 *
 * The touches it posts are /dev/hakios-touch records (HAKIOS_TOUCH_DOWN/MOVE/UP, finger
 * 0-9, x/y 0-65535), which the userland inject.c turns into IOHID digitizer events.
 *
 * Written not yet run; anything that fails says which stage and stops (or recovers), and
 * no write is attempted once a mapping or a lookup has failed.
 */

#include <kern/clock.h>
#include <kern/startup.h>
#include <kern/thread.h>
#include <kern/thread_call.h>
#include <libkern/libkern.h>
#include <mach/mach_types.h>
#include <pexpert/pexpert.h>
#include <sys/hakios.input.h>
#include <sys/systm.h>

extern vm_offset_t ml_io_map(vm_offset_t, vm_size_t);
extern vm_offset_t ml_io_map_wcomb(vm_offset_t, vm_size_t);
extern kern_return_t thread_terminate(thread_t);

/* ---- the lafa constants (the table in the header) ------------------------------------------------ */

#define S39_TLMM_PA         0x0f100000UL
#define S39_RSC_PA          0x18920000UL
#define S39_DB_PA           0x81c60000UL
#define S39_SPMI_CORE_PA    0x0c400000UL
#define S39_SPMI_OBS_PA     0x0c4c0000UL
#define S39_SPMI_CHN_PA     0x0c900000UL

#define S39_TLMM_SIZE       0x100000UL
#define S39_RSC_SIZE        0x10000UL         /* drv-2 is 0x10000 (lafa.dts:8210) */
#define S39_DB_SIZE         0x20000UL         /* cmd-db is 0x20000; read with wcomb */
#define S39_SPMI_CORE_SIZE  0x4000UL          /* DT says 0x3000; the APID table is at +0x2000 */
#define S39_SPMI_OBS_SIZE   0x10000UL
#define S39_SPMI_CHN_SIZE   0x400000UL        /* DT: chnls 0x400000, one 0x1000 channel per APID */

#define S39_PIN_MISO        48
#define S39_PIN_MOSI        49
#define S39_PIN_CLK         50
#define S39_PIN_CS          51
#define S39_PIN_IRQ         158
#define S39_PIN_RESET       159

#define S39_AVDD_PPID       0x390              /* pmh0110 (USID 3) GPIO9; see header */
#define S39_IOVDD_NAME      "L4B_E0"
#define S39_IOVDD_FALLBACK  "ldob4"

/* TLMM pin register bits: [1:0] pull (0 none, 3 up), [5:2] function (0 = GPIO),
 * [8:6] drive ((mA/2)-1), [9] output. The same layout as hakios.goodix.c. */
#define S39_PULL_NONE       0
#define S39_PULL_UP         3
#define S39_DRIVE_6MA       2

/* dodge's proven timings (its DT's reset-active/reset-delay; lafa.dts:26229-26234 same) */
#define S39_RESET_LOW_US    10000
#define S39_RESET_BOOT_US   80000
#define S39_POWER_OFF_US    100000
#define S39_POWER_SETTLE_US 200000

#define S39_MAX             2048              /* the largest frame we accept from the IC */
#define S39_MAX_CFG         256               /* report-config bytes we keep */

/* boot-argument defaults, made overridable for a bring-up run */
static uint32_t s39_enabled;
static uint32_t s39_rsc_pa = S39_RSC_PA;
static uint32_t s39_db_pa = S39_DB_PA;
static uint32_t s39_spmi_core_pa = S39_SPMI_CORE_PA;
static uint32_t s39_spmi_obs_pa = S39_SPMI_OBS_PA;
static uint32_t s39_spmi_chn_pa = S39_SPMI_CHN_PA;
static uint32_t s39_tlmm_pa = S39_TLMM_PA;
static uint32_t s39_avdd_ppid = S39_AVDD_PPID;
static uint32_t s39_avdd_apid = 0xffffu;
static uint32_t s39_avdd_on = 1;
static uint32_t s39_iovdd_on = 1;
static uint32_t s39_iovdd_mv = 1800;
static uint32_t s39_iovdd_mode = 4;
static uint32_t s39_pin_irq = S39_PIN_IRQ;
static uint32_t s39_pin_reset = S39_PIN_RESET;
static uint32_t s39_bang_us;
static uint32_t s39_step_ms;
static uint32_t s39_flip;
static uint32_t s39_poll_us = 1000;
static char s39_iovdd_name[9] = S39_IOVDD_NAME;

/* ---- register access ----------------------------------------------------------------------------- */

static uint32_t
s39_rd(uintptr_t a)
{
	return *(volatile uint32_t *)a;
}

static void
s39_wr(uintptr_t a, uint32_t v)
{
	*(volatile uint32_t *)a = v;
	__asm__ volatile("dsb sy" ::: "memory");
}

static void
s39_delay(unsigned us)
{
	if (us == 0) {
		return;
	}
	delay_for_interval(us, NSEC_PER_USEC);
}

/* a stage line before a block of hardware access, so a bus hang is the last line (bring-up) */
static void
s39_stage(const char *what)
{
	if (s39_step_ms != 0) {
		printf("synaptics: step: %s (%u ms)\n", what, s39_step_ms);
		s39_delay(s39_step_ms * 1000);
	}
}

/* ---- the hardware layer (dodge's hakios.dodge_touch_hw.h, adapted to lafa) ------------------------ */

struct s39_hw {
	uintptr_t gpio, rsc, db, spmi_core, spmi_obs, spmi_chn;
	uint32_t regulator, rsc_id, last_status, slot;
	uint8_t header[4], data[S39_MAX + 3];
	unsigned length, max_x, max_y;
};

static struct s39_hw hw;

static uintptr_t
s39_cfg(struct s39_hw *h, unsigned pin)
{
	return h->gpio + 0x1000 * pin;
}

static void
s39_set(struct s39_hw *h, unsigned pin, unsigned high)
{
	s39_wr(s39_cfg(h, pin) + 4, high ? 2 : 0);
}

static unsigned
s39_get(struct s39_hw *h, unsigned pin)
{
	return s39_rd(s39_cfg(h, pin) + 4) & 1;
}

static void
s39_pin(struct s39_hw *h, unsigned pin, unsigned output, unsigned high, unsigned pull)
{
	if (output) {
		s39_set(h, pin, high);
	}
	/* keep whatever is above the config bits (eGPIO/security); mux GPIO, the pull asked
	 * for, 6 mA: [1:0] pull, [5:2] function (0 = GPIO), [8:6] drive, [9] output */
	uint32_t v = s39_rd(s39_cfg(h, pin));

	s39_wr(s39_cfg(h, pin), (v & ~0x3ffu) | (pull & 3u) | (S39_DRIVE_6MA << 6) | (output ? 1u << 9 : 0));
}

static uint16_t
s39_le16(const uint8_t *p)
{
	return (uint16_t)(p[0] | (uint16_t)p[1] << 8);
}

static uint32_t
s39_le32(const uint8_t *p)
{
	return (uint32_t)p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24;
}

/* cmd-db resource named `name` (zero-padded to 8 bytes), or 0 */
static uint32_t
s39_cmddb_find(struct s39_hw *h, const char *name)
{
	const uint8_t *db = (const uint8_t *)h->db;
	size_t n = strlen(name);

	if (s39_le32(db + 4) != 0x0c0330dbUL) {
		printf("synaptics: cmd-db: no magic at %#x (read %#x)\n", s39_db_pa, s39_le32(db + 4));
		return 0;
	}
	for (unsigned s = 0; s < 8; s++) {
		const uint8_t *d = db + 8 + s * 16;
		unsigned off = s39_le16(d + 2), count = s39_le16(d + 6);

		if (!s39_le16(d) || count > 512 || (uint64_t)off + (uint64_t)count * 24 > 0x20000 - 144) {
			continue;
		}
		for (unsigned i = 0; i < count; i++) {
			const uint8_t *e = db + 144 + off + 24 * i;

			if (memcmp(e, name, n) == 0 && e[n] == 0) {
				return s39_le32(e + 16);
			}
		}
	}
	return 0;
}

static uint32_t
s39_find_iovdd(struct s39_hw *h)
{
	static const char * const fallbacks[] = { "l4b_e0", S39_IOVDD_FALLBACK };
	uint32_t a = s39_cmddb_find(h, s39_iovdd_name);

	for (unsigned i = 0; !a && i < sizeof(fallbacks) / sizeof(fallbacks[0]); i++) {
		if (strcmp(s39_iovdd_name, fallbacks[i]) == 0) {
			continue;
		}
		a = s39_cmddb_find(h, fallbacks[i]);
		if (a) {
			printf("synaptics: cmd-db has no %s; using %s\n", s39_iovdd_name, fallbacks[i]);
			strlcpy(s39_iovdd_name, fallbacks[i], sizeof(s39_iovdd_name));
		}
	}
	return a;
}

/* SPMI read through the observer channel (dodge: the path UEFI proved reaches the real PMIC) */
static int
s39_obs_read(struct s39_hw *h, int apid, uint8_t off, uint8_t *val)
{
	volatile uint32_t *o = (volatile uint32_t *)(h->spmi_obs + (uintptr_t)apid * 0x20);
	uint32_t st = 0;

	o[0] = (13u << 27) | ((uint32_t)off << 4) | 0u;
	for (int t = 0; t < 2000000; t++) {
		st = o[2];
		if (st & 1) {
			break;
		}
	}
	if ((st & 1) && !(st & 0xe)) {
		*val = (uint8_t)(o[6] & 0xff);
		return 0;
	}
	return -(int)(st & 0xf);
}

/* SPMI write through the channels: opcode 0 (EXT_WRITEL), as dodge proved on SM8750 */
static int
s39_chwn(struct s39_hw *h, int apid, uint32_t opc, uint8_t off, uint8_t val)
{
	volatile uint32_t *w = (volatile uint32_t *)(h->spmi_chn + (uintptr_t)apid * 0x1000);

	w[4] = val;                                   /* WDATA +0x10 */
	w[0] = (opc << 27) | ((uint32_t)off << 4);    /* CMD +0x00 */
	for (int t = 0; t < 1000000; t++) {
		if (w[2] & 1) {                           /* STATUS +0x08 */
			return 0;
		}
	}
	return -1;
}

/* Find the AVDD GPIO's APID by scanning the arbiter's APID table, unless the boot-arg gave one. */
static int
s39_avdd_apid_find(struct s39_hw *h)
{
	if (s39_avdd_apid != 0xffffu) {
		return (int)s39_avdd_apid;
	}
	uintptr_t core = h->spmi_core;
	unsigned cnt = s39_rd(core + 4) & 0x7ff;

	if (!cnt || cnt > 900) {
		printf("synaptics: SPMI APID count reads %u (at %#x + 4); is that the arbiter's core?\n", cnt, s39_spmi_core_pa);
		return -1;
	}
	for (unsigned i = 0; i < cnt; i++) {
		uint32_t v = s39_rd(core + 0x2000 + 4 * i);

		if (v && ((v >> 8) & 0xfff) == s39_avdd_ppid) {
			return (int)i;
		}
	}
	return -2;
}

/*
 * AVDD 2.8 V (pmh0110 GPIO9 on lafa; PM8550VS GPIO3 on dodge). dodge powered it down
 * and up again before every reset: the chip has been powered since XBL, and without a
 * power cycle its firmware's report engine never starts. The write goes through the
 * channels channel, the read-back through the observer, so the log says what landed.
 * A ppid that does not match any APID means no write at all.
 */
static int
s39_avdd(struct s39_hw *h)
{
	int apid = s39_avdd_apid_find(h);
	static const struct { uint8_t off, val; } seq[] = {
		{0x40, 0x02}, {0x41, 0x01}, {0x42, 0x04}, {0x43, 0x00},
		{0x44, 0x80}, {0x45, 0x01}, {0x46, 0x80},
	};
	uint8_t post[7] = { 0 };

	if (apid < 0) {
		printf("synaptics: AVDD: no APID for ppid %#x in the SPMI arbiter (scan returned %d); not writing\n",
		    s39_avdd_ppid, apid);
		return -1;
	}
	s39_stage("AVDD off");
	(void)s39_chwn(h, apid, 0, 0x46, 0x00);
	s39_delay(S39_POWER_OFF_US);
	s39_stage("AVDD on");
	for (unsigned i = 0; i < sizeof(seq) / sizeof(seq[0]); i++) {
		(void)s39_chwn(h, apid, 0, seq[i].off, seq[i].val);
	}
	for (unsigned i = 0; i < 7; i++) {
		(void)s39_obs_read(h, apid, (uint8_t)(0x40 + i), &post[i]);
	}
	printf("synaptics: avdd gpio (ppid %#x, APID %d): 40=%02x 41=%02x 42=%02x 43=%02x 44=%02x 45=%02x 46=%02x\n",
	    s39_avdd_ppid, apid, (unsigned)post[0], (unsigned)post[1], (unsigned)post[2], (unsigned)post[3],
	    (unsigned)post[4], (unsigned)post[5], (unsigned)post[6]);
	return 0;
}

/* one three-command RPMh vote through an idle ACTIVE TCS (dodge's proven format) */
static int
s39_tcs_vote(struct s39_hw *h, const uint32_t addrs[3], const uint32_t values[3])
{
	uintptr_t base = h->rsc + 0xd00, t = 0;

	for (unsigned slot = 0; slot < 3; slot++) {
		uintptr_t candidate = base + slot * 672;                /* tcs-distance 0x2a0 */

		if (s39_rd(candidate + 0x28) && !(s39_rd(candidate + 0x24) & 0x1000000) && !s39_rd(candidate + 0x2c)) {
			t = candidate;
			h->slot = slot;
			break;
		}
	}
	if (!t) {
		return -12;
	}
	uint32_t mask = 1u << h->slot, irq = s39_rd(base);
	uint32_t control = s39_rd(t + 0x24), wait = s39_rd(t + 0x20);
	uint32_t saved[9];

	s39_wr(t + 0x24, control & ~0x10000u);
	for (unsigned i = 0; i < 3; i++) {
		for (unsigned j = 0; j < 3; j++) {
			saved[i * 3 + j] = s39_rd(t + 0x34 + i * 24 + j * 4);
		}
	}
	s39_wr(base + 8, mask);
	for (unsigned i = 0; i < 3; i++) {
		s39_wr(t + 0x34 + i * 24, 0x10108);                     /* WRITE_ACK */
		s39_wr(t + 0x38 + i * 24, addrs[i]);
		s39_wr(t + 0x3c + i * 24, values[i]);
	}
	s39_wr(t + 0x20, 7);
	s39_wr(t + 0x2c, 7);
	s39_wr(base, irq | mask);
	s39_wr(t + 0x24, 0x10000);
	s39_wr(t + 0x24, 0x1010000);
	unsigned i;
	for (i = 0; i < 2000 && !(s39_rd(base + 4) & mask); i++) {
		s39_delay(100);
	}
	h->last_status = s39_rd(base + 4);
	if (i == 2000) {
		s39_wr(t + 0x24, 0x10000);
		s39_wr(t + 0x24, 0);
		s39_wr(t + 0x2c, 0);
		s39_wr(t + 0x20, wait);
		s39_wr(base + 8, mask);
		s39_wr(base, irq);
		return -13;
	}
	s39_wr(t + 0x24, 0x10000);
	s39_wr(t + 0x24, 0);
	s39_wr(t + 0x2c, 0);
	s39_wr(t + 0x20, wait);
	s39_wr(base + 8, mask);
	s39_wr(base, irq);
	for (unsigned a = 0; a < 3; a++) {
		for (unsigned j = 0; j < 3; j++) {
			s39_wr(t + 0x34 + a * 24 + j * 4, saved[a * 3 + j]);
		}
	}
	s39_wr(t + 0x24, control);
	return 0;
}

static int
s39_power(struct s39_hw *h)
{
	h->rsc_id = s39_rd(h->rsc);
	if (s39_iovdd_on) {
		h->regulator = s39_find_iovdd(h);
		if (!h->regulator) {
			printf("synaptics: cmd-db has neither %s nor %s; no VDD_IO vote\n", s39_iovdd_name, S39_IOVDD_FALLBACK);
		} else {
			uint32_t la[3] = { h->regulator + 0, h->regulator + 4, h->regulator + 8 };
			uint32_t lv[3] = { s39_iovdd_mv, 1, s39_iovdd_mode };
			int rc;

			s39_stage("VDD_IO vote (RPMh)");
			rc = s39_tcs_vote(h, la, lv);
			printf("synaptics: vote %s %u mV rc=%d status=%#x RSC=%#x\n",
			    s39_iovdd_name, s39_iovdd_mv, rc, h->last_status, h->rsc_id);
			if (rc) {
				return rc;
			}
		}
	}
	if (s39_avdd_on) {
		s39_stage("AVDD (SPMI)");
		(void)s39_avdd(h);
	}
	s39_delay(S39_POWER_SETTLE_US);
	return 0;
}

/* ---- bit-banged SPI, mode 0, MSB first (dodge's transport; lafa's pins) --------------------------- */

static void
s39_bus_init(struct s39_hw *h)
{
	s39_pin(h, S39_PIN_CS, 1, 1, S39_PULL_NONE);    /* CS inactive first */
	s39_pin(h, S39_PIN_CLK, 1, 0, S39_PULL_NONE);
	s39_pin(h, S39_PIN_MOSI, 1, 1, S39_PULL_NONE);
	s39_pin(h, S39_PIN_MISO, 0, 0, S39_PULL_NONE);
	s39_pin(h, s39_pin_irq, 0, 0, S39_PULL_UP);     /* lafa.dts:26087 bias-pull-up */
}

static void
s39_reset(struct s39_hw *h)
{
	s39_pin(h, s39_pin_reset, 1, 0, S39_PULL_NONE);  /* reset asserted (low) */
	s39_delay(S39_RESET_LOW_US);
	s39_set(h, s39_pin_reset, 1);                    /* released (high) */
	s39_delay(S39_RESET_BOOT_US);
}

static void
s39_spi(struct s39_hw *h, const uint8_t *tx, uint8_t *rx, unsigned n)
{
	s39_set(h, S39_PIN_CS, 0);
	s39_delay(2);
	for (unsigned i = 0; i < n; i++) {
		uint8_t v = tx ? tx[i] : 0xff, r = 0;

		for (unsigned b = 0; b < 8; b++) {
			s39_set(h, S39_PIN_MOSI, (v >> (7 - b)) & 1);
			s39_delay(s39_bang_us);
			s39_set(h, S39_PIN_CLK, 1);
			s39_delay(s39_bang_us);
			r = (uint8_t)(((unsigned)r << 1) | s39_get(h, S39_PIN_MISO));
			s39_set(h, S39_PIN_CLK, 0);
		}
		if (rx) {
			rx[i] = r;
		}
	}
	s39_delay(2);
	s39_set(h, S39_PIN_CS, 1);
	s39_delay(10);
}

/* Read one report. Returns its code, or a negative transport error. */
static int
s39_read(struct s39_hw *h)
{
	h->length = 0;
	s39_spi(h, 0, h->header, 4);
	if (h->header[0] != 0xa5) {
		return -20;
	}
	unsigned n = s39_le16(h->header + 2);

	if (h->header[1] == 0 || h->header[1] == 0xff) {
		return 0;
	}
	if (n > S39_MAX) {
		return -21;
	}
	if (n) {
		s39_spi(h, 0, h->data, n + 3);
		if (h->data[0] != 0xa5 || h->data[1] != 3 || h->data[n + 2] != 0x5a) {
			return -22;
		}
		for (unsigned i = 0; i < n; i++) {
			h->data[i] = h->data[i + 2];
		}
	}
	h->length = n;
	return h->header[1];
}

static int
s39_command(struct s39_hw *h, uint8_t cmd, const uint8_t *p, unsigned n)
{
	uint8_t out[259];

	if (n > 256) {
		return -23;
	}
	out[0] = cmd;
	out[1] = (uint8_t)n;
	out[2] = (uint8_t)(n >> 8);
	for (unsigned i = 0; i < n; i++) {
		out[i + 3] = p[i];
	}
	s39_spi(h, out, 0, n + 3);
	for (unsigned i = 0; i < 100; i++) {
		s39_delay(2000);
		if (s39_get(h, s39_pin_irq)) {
			continue;
		}
		int r = s39_read(h);

		if (r < 0 || (r > 0 && r < 0x10)) {
			return r;
		}
	}
	return -24;
}

/* ---- TouchComm: the same minimal flow as dodge (Android's recovery flow) -------------------------- */

static uint8_t rep_cfg[S39_MAX_CFG];
static unsigned rep_cfg_len;
static unsigned fw_max_x, fw_max_y;

struct s39_obj {
	unsigned id, cls, x, y;
};

/* LSB-first bit extraction, as the reference driver */
static unsigned
s39_bits(const uint8_t *rep, unsigned rep_bits, unsigned off, unsigned bits)
{
	unsigned out = 0, rem = bits, bo = off % 8, by = off / 8;

	if (!bits || bits > 32 || off + bits > rep_bits) {
		return 0;
	}
	while (rem) {
		unsigned d = rep[by] >> bo;
		unsigned avail = 8 - bo, take = avail < rem ? avail : rem;

		d &= 0xffu >> (8 - take);
		out |= d << (bits - rem);
		bo = 0;
		by++;
		rem -= take;
	}
	return out;
}

static void
s39_commit(struct s39_obj cur, struct s39_obj objs[10], unsigned *mask, unsigned *seen)
{
	if (cur.id >= 10 || (*seen & (1u << cur.id))) {
		return;
	}
	*seen |= 1u << cur.id;
	/* finger(1), gloved(2), stylus(3), small object(5), edge touched(8);
	 * lift(0), palm(6), hover(9) do not -- edge touches are the home gesture */
	if (cur.cls == 1 || cur.cls == 2 || cur.cls == 3 || cur.cls == 5 || cur.cls == 8) {
		objs[cur.id].cls = cur.cls;
		objs[cur.id].x = cur.x;
		objs[cur.id].y = cur.y;
		*mask |= 1u << cur.id;
	}
}

/* Parse one touch report with the firmware's own report config. 0 on a well-formed
 * frame; fills objs[] (raw IC coordinates) and the finger mask. */
static int
s39_decode_frame(const uint8_t *rep, unsigned rep_len, struct s39_obj objs[10], unsigned *mask)
{
	unsigned rep_bits, off = 0, num_active = 0, have_num = 0;
	unsigned seen = 0, idx = 0, loop_next = 0, objects = 0;
	struct s39_obj cur = { 0, 0, 0, 0 };
	int cur_valid = 0;

	if (!rep_cfg_len) {
		return -1;
	}
	rep_bits = rep_len * 8;
	*mask = 0;
	memset(objs, 0, 10 * sizeof(*objs));
	while (idx < rep_cfg_len) {
		unsigned code = rep_cfg[idx++];

		switch (code) {
		case 0x00: /* END */
			goto done;
		case 0x01: /* FOREACH_ACTIVE_OBJECT */
		case 0x02: /* FOREACH_OBJECT */
			loop_next = idx;
			objects = 0;
			cur_valid = 0;
			break;
		case 0x03: /* FOREACH_END */
			if (cur_valid) {
				s39_commit(cur, objs, mask, &seen);
				cur_valid = 0;
			}
			objects++;
			if ((have_num && objects < num_active) || (!have_num && off < rep_bits)) {
				idx = loop_next;
			}
			break;
		case 0x04: /* PAD_TO_NEXT_BYTE */
			off = (off + 7) & ~7u;
			break;
		default: { /* entity codes carry one length byte */
			unsigned bits, v;

			if (idx >= rep_cfg_len) {
				goto done;
			}
			bits = rep_cfg[idx++];
			v = s39_bits(rep, rep_bits, off, bits);
			switch (code) {
			case 0x18: num_active = v; have_num = 1; break;
			case 0x06: cur.id = v; cur_valid = 1; break;
			case 0x07: cur.cls = v; break;
			case 0x08: cur.x = v; break;
			case 0x09: cur.y = v; break;
			default: break;                     /* timestamp, z, widths... */
			}
			off += bits;
			break; }
		}
	}
done:
	if (cur_valid) {
		s39_commit(cur, objs, mask, &seen);
	}
	for (unsigned i = 0; i < 10; i++) {
		if (*mask & (1u << i)) {
			if (objs[i].x > fw_max_x) {
				objs[i].x = fw_max_x;
			}
			if (objs[i].y > fw_max_y) {
				objs[i].y = fw_max_y;
			}
		}
	}
	return 0;
}

static uint32_t
s39_norm(uint32_t raw, uint32_t max)
{
	if (max == 0) {
		return 0;
	}
	uint32_t v = (uint32_t)((uint64_t)raw * 65535u / max);

	return v > 65535 ? 65535 : v;
}

/* post a sample, applying the bring-up flip/swap bits */
static void
s39_post(uint32_t type, uint32_t finger, uint32_t raw_x, uint32_t raw_y)
{
	uint32_t x = s39_norm(raw_x, fw_max_x), y = s39_norm(raw_y, fw_max_y);

	if (s39_flip & 4) {
		uint32_t t = x;

		x = y;
		y = t;
	}
	if (s39_flip & 1) {
		x = 65535 - x;
	}
	if (s39_flip & 2) {
		y = 65535 - y;
	}
	hakios_touch_post(type, finger, x, y);
}

static struct s39_obj last[10];
static unsigned active;

static void
s39_release_all(void)
{
	for (unsigned i = 0; i < 10; i++) {
		if (active & (1u << i)) {
			s39_post(HAKIOS_TOUCH_UP, i, last[i].x, last[i].y);
		}
	}
	active = 0;
}

/* (re)start the report stream: the whole proven recipe after any reset */
static int
s39_bringup(struct s39_hw *h)
{
	int rc;

	rc = s39_command(h, 0x2d, 0, 0); /* CMD_EXIT_DEEP_SLEEP */
	if (rc != 1) {
		printf("synaptics: exit deep sleep rc=%d\n", rc);
	}
	rc = s39_command(h, 0x27, 0, 0); /* CMD_REZERO */
	(void)rc;
	rc = s39_command(h, 0x20, 0, 0); /* GET_APP_INFO (also proves the fw answers) */
	if (rc != 1 || h->length < 38) {
		printf("synaptics: GET_APP_INFO rc=%d len=%u\n", rc, h->length);
		return -1;
	}
	if (!fw_max_x) {
		fw_max_x = s39_le16(h->data + 32);
		fw_max_y = s39_le16(h->data + 34);
		printf("synaptics: app status=%#x max=%u,%u objs=%u cfgid=%.16s\n",
		    (unsigned)s39_le16(h->data + 2), fw_max_x, fw_max_y, (unsigned)s39_le16(h->data + 36),
		    (const char *)h->data + 16);
	}
	rc = s39_command(h, 0x25, 0, 0); /* GET_TOUCH_REPORT_CONFIG: preserve the fw default */
	if (rc == 1 && h->length && h->length <= S39_MAX_CFG && !rep_cfg_len) {
		rep_cfg_len = h->length;
		memcpy(rep_cfg, h->data, rep_cfg_len);
		printf("synaptics: report config kept (%u bytes)\n", rep_cfg_len);
	}
	{ uint8_t q[3] = { 0x01, 1, 0 }; (void)s39_command(h, 0x24, q, 3); }  /* DC_DISABLE_DOZE */
	{ uint8_t q[3] = { 0xd4, 0, 0 }; (void)s39_command(h, 0x24, q, 3); }  /* touch-and-hold off */
	{ uint8_t q[3] = { 0xfe, 0, 0 }; (void)s39_command(h, 0x24, q, 3); }  /* gestures off */
	{ uint8_t q[1] = { 0x11 }; rc = s39_command(h, 0x05, q, 1); }       /* enable REPORT_TOUCH */
	if (rc != 1) {
		printf("synaptics: enable REPORT_TOUCH rc=%d\n", rc);
		return -2;
	}
	{ uint8_t q[3] = { 0xf2, 150, 0 }; (void)s39_command(h, 0x24, q, 3); } /* 150 Hz (dodge's proven rate) */
	{ uint8_t q[3] = { 0xf5, 150, 0 }; (void)s39_command(h, 0x24, q, 3); }
	return 0;
}

/* Ask the fw why it went quiet BEFORE resetting it: app status and the report-rate dynamic configs. */
static void
s39_stall_diag(struct s39_hw *h)
{
	int rc = s39_command(h, 0x20, 0, 0);
	unsigned st = (rc == 1 && h->length >= 4) ? s39_le16(h->data + 2) : 0xdead;
	static const uint8_t ids[] = { 0xf2, 0xf5, 0x11, 0x01, 0xd4 };

	printf("synaptics: stall diag: app status=%#x", st);
	for (unsigned i = 0; i < sizeof(ids); i++) {
		rc = s39_command(h, 0x23, (const uint8_t *)&ids[i], 1); /* GET_DYNAMIC_CONFIG */
		printf(" dc%02x=", (unsigned)ids[i]);
		if (rc == 1 && h->length >= 2) {
			printf("%u", (unsigned)s39_le16(h->data));
		} else {
			printf("?");
		}
	}
	printf("\n");
}

/* Full recovery after a stall: lift every finger (a stuck touch freezes the UI), reset the chip and
 * bring the stream up again. The 0x07 bus magic after the reset is Android's detect_device, and
 * without it a reset chip never reports again (dodge's finding). */
static void
s39_recover(struct s39_hw *h)
{
	printf("synaptics: stream stalled -- recovering\n");
	s39_stall_diag(h);
	s39_release_all();
	s39_bus_init(h);
	s39_reset(h);
	{
		uint8_t bare[4] = { 0 };
		uint8_t magic[1] = { 0x07 };

		s39_spi(h, magic, 0, 1);
		s39_delay(100);
		s39_spi(h, 0, bare, 4);
		printf("synaptics: detect bare: %02x %02x %02x %02x\n", (unsigned)bare[0], (unsigned)bare[1],
		    (unsigned)bare[2], (unsigned)bare[3]);
		unsigned n = bare[2] | (unsigned)bare[3] << 8;

		if (bare[0] == 0xa5 && n >= 24 && n <= 200) {
			s39_spi(h, 0, h->data, n + 3);
			for (unsigned i = 0; i < n; i++) {
				h->data[i] = h->data[i + 2];
			}
			h->length = n;
		}
	}
	if (s39_bringup(h)) {
		printf("synaptics: recovery bringup FAILED\n");
	}
}

/* ---- the driver thread --------------------------------------------------------------------------- */

static void
s3910_thread(__unused void *arg, __unused wait_result_t wait)
{
	struct s39_hw *h = &hw;
	int rc = -1;
	unsigned reports = 0, bad = 0, errors = 0, deltas = 0;

	s39_stage("map TLMM / RSC / cmd-db / SPMI");
	h->gpio = ml_io_map(s39_tlmm_pa, S39_TLMM_SIZE);
	h->rsc = ml_io_map(s39_rsc_pa, S39_RSC_SIZE);
	h->db = ml_io_map_wcomb(s39_db_pa, S39_DB_SIZE);
	h->spmi_core = ml_io_map(s39_spmi_core_pa, S39_SPMI_CORE_SIZE);
	h->spmi_obs = ml_io_map(s39_spmi_obs_pa, S39_SPMI_OBS_SIZE);
	h->spmi_chn = ml_io_map(s39_spmi_chn_pa, S39_SPMI_CHN_SIZE);
	if (!h->gpio || !h->rsc || !h->db || !h->spmi_core || !h->spmi_obs || !h->spmi_chn) {
		printf("synaptics: can't map: gpio=%#lx rsc=%#lx db=%#lx core=%#lx obs=%#lx chn=%#lx\n",
		    (unsigned long)h->gpio, (unsigned long)h->rsc, (unsigned long)h->db,
		    (unsigned long)h->spmi_core, (unsigned long)h->spmi_obs, (unsigned long)h->spmi_chn);
		goto failed;
	}

	rc = s39_power(h);
	if (rc) {
		goto failed;
	}

	s39_stage("bus / reset");
	s39_bus_init(h);
	s39_reset(h);
	{
		uint8_t bare[4] = { 0 };

		{
			uint8_t magic[1] = { 0x07 };

			s39_spi(h, magic, 0, 1);
			s39_delay(100);
			s39_spi(h, 0, bare, 4);
		}
		printf("synaptics: detect bare: %02x %02x %02x %02x\n", (unsigned)bare[0], (unsigned)bare[1],
		    (unsigned)bare[2], (unsigned)bare[3]);
		unsigned n = bare[2] | (unsigned)bare[3] << 8;

		if (bare[0] != 0xa5 || n < 24 || n > 200) {
			rc = -52;
			goto failed;
		}
		s39_spi(h, 0, h->data, n + 3);
		if (h->data[0] != 0xa5 || h->data[1] != 3 || h->data[n + 2] != 0x5a) {
			rc = -53;
			goto failed;
		}
		for (unsigned i = 0; i < n; i++) {
			h->data[i] = h->data[i + 2];
		}
		h->length = n;
		rc = bare[1];
	}
	printf("synaptics: boot msg rc=%d len=%u data=%02x %02x %.8s\n", rc, h->length,
	    (unsigned)h->data[0], (unsigned)h->data[1],
	    (const char *)(h->data + 2));
	/* rc 0x10 is the identify report; 1/1 is version/application-firmware mode. The part string is
	 * accepted as anything that starts with "S3910" (S3910 and S3910P are both fine). */
	if (rc != 0x10 || h->data[0] != 1 || h->data[1] != 1 || memcmp(h->data + 2, "S3910", 5) != 0) {
		printf("synaptics: not an S3910 in application-firmware mode; stopping\n");
		goto failed;
	}
	if (s39_bringup(h)) {
		rc = -60;
		goto failed;
	}

	long last_report = 0, recovering = 0;
	for (unsigned tick = 0;; tick++) {
		if (active && !recovering && (long)tick - last_report > 500) {
			recovering = 2000;
			s39_recover(h);
			last_report = tick;
		}
		if (recovering) {
			recovering--;
		}
		if (!s39_get(h, s39_pin_irq) || tick % 20 == 0) {
			rc = s39_read(h);
			while (1) { /* drain back-to-back while reports keep coming */
				if (rc < 0) {
					if (++errors >= 20) {
						errors = 0;
						recovering = 2000;
						s39_recover(h);
						last_report = tick;
						continue;
					}
					bad++;
				} else {
					errors = 0;
					if (rc == 0x11) { /* REPORT_TOUCH */
						struct s39_obj point[10];
						unsigned mask = 0;

						if (s39_decode_frame(h->data, h->length, point, &mask)) {
							bad++;
							s39_release_all();
						} else {
							for (unsigned i = 0; i < 10; i++) {
								if (mask & (1u << i)) {
									s39_post(active & (1u << i) ? HAKIOS_TOUCH_MOVE : HAKIOS_TOUCH_DOWN,
									    i, point[i].x, point[i].y);
									last[i] = point[i];
								} else if (active & (1u << i)) {
									s39_post(HAKIOS_TOUCH_UP, i, last[i].x, last[i].y);
								}
							}
							active = mask;
							reports++;
							last_report = tick;
							if (reports <= 20) {
								printf("synaptics: report=%u active=%#x\n", reports, active);
							}
						}
					} else if (rc == 0x10) {
						/* the firmware rebooted itself: bring the stream back */
						s39_release_all();
						s39_recover(h);
						last_report = tick;
					} else if (rc == 0x12) {
						/* REPORT_DELTA: the raw frames are not decoded here (dodge kept
						 * them for offline work); count them so the log says they arrive */
						deltas++;
					}
				}
				if (rc != 0x23) {
					break;
				}
				rc = s39_read(h);
			}
		}
		if (tick % 2000 == 0) {
			printf("synaptics: t=%u.%03us reports=%u bad=%u deltas=%u active=%#x irq=%u\n",
			    tick / 1000, tick % 1000, reports, bad, deltas, active, s39_get(h, s39_pin_irq));
		}
		s39_delay(s39_poll_us);
	}
failed:
	printf("synaptics: stopped rc=%d header=%02x %02x %02x %02x\n", rc,
	    (unsigned)h->header[0], (unsigned)h->header[1], (unsigned)h->header[2], (unsigned)h->header[3]);
	thread_terminate(current_thread());
}

/* A thread call does the start, so the startup thread never waits on the touch controller
 * (the same shape as hakios.pmic.c). */
static void
s3910_kick(__unused thread_call_param_t p0, __unused thread_call_param_t p1)
{
	thread_t thread;

	if (kernel_thread_start(s3910_thread, NULL, &thread) == KERN_SUCCESS) {
		thread_deallocate(thread);
	} else {
		printf("synaptics: no thread to read the touch screen with\n");
	}
}

/* boot-argument helpers: one place for the [看到->可覆盖] constants */
static void
s39_arg32(const char *name, uint32_t *value)
{
	uint32_t v;

	if (PE_parse_boot_argn(name, &v, sizeof(v))) {
		*value = v;
	}
}

__startup_func
static void
hakios_synaptics_init(void)
{
	if (!PE_parse_boot_argn("synaptics", &s39_enabled, sizeof(s39_enabled)) || s39_enabled != 1) {
		return;
	}
	s39_arg32("synaptics_rsc", &s39_rsc_pa);
	s39_arg32("synaptics_db", &s39_db_pa);
	s39_arg32("synaptics_spmi_core", &s39_spmi_core_pa);
	s39_arg32("synaptics_spmi_obs", &s39_spmi_obs_pa);
	s39_arg32("synaptics_spmi_chn", &s39_spmi_chn_pa);
	s39_arg32("synaptics_avdd_ppid", &s39_avdd_ppid);
	s39_arg32("synaptics_avdd_apid", &s39_avdd_apid);
	s39_arg32("synaptics_avdd", &s39_avdd_on);
	s39_arg32("synaptics_iovdd", &s39_iovdd_on);
	s39_arg32("synaptics_iovdd_mv", &s39_iovdd_mv);
	s39_arg32("synaptics_iovdd_mode", &s39_iovdd_mode);
	s39_arg32("synaptics_pin_irq", &s39_pin_irq);
	s39_arg32("synaptics_pin_reset", &s39_pin_reset);
	s39_arg32("synaptics_bang_us", &s39_bang_us);
	s39_arg32("synaptics_step", &s39_step_ms);
	s39_arg32("synaptics_flip", &s39_flip);
	if (PE_parse_boot_argn("synaptics_poll_us", &s39_poll_us, sizeof(s39_poll_us)) && (s39_poll_us < 200 || s39_poll_us > 100000)) {
		s39_poll_us = 1000;
	}
	(void)PE_parse_boot_argn("synaptics_iovdd_name", s39_iovdd_name, sizeof(s39_iovdd_name));
	if (s39_pin_irq > 200 || s39_pin_reset > 200) {
		printf("synaptics: pin numbers out of range (%u/%u); using %u/%u\n",
		    s39_pin_irq, s39_pin_reset, S39_PIN_IRQ, S39_PIN_RESET);
		s39_pin_irq = S39_PIN_IRQ;
		s39_pin_reset = S39_PIN_RESET;
	}
	printf("synaptics: S3910 on GPIO SPI (lafa): rsc=%#x db=%#x spmi=%#x/%#x/%#x avdd_ppid=%#x irq=%u reset=%u flip=%u poll=%uus\n",
	    s39_rsc_pa, s39_db_pa, s39_spmi_core_pa, s39_spmi_obs_pa, s39_spmi_chn_pa,
	    s39_avdd_ppid, s39_pin_irq, s39_pin_reset, s39_flip, s39_poll_us);
	printf("synaptics: written, not yet run on lafa; the IC is touched only after this line\n");
	thread_call_t call = thread_call_allocate(s3910_kick, NULL);

	if (call != NULL) {
		thread_call_enter(call);
	} else {
		printf("synaptics: no thread call to start with; off\n");
	}
}
STARTUP(EARLY_BOOT, STARTUP_RANK_LAST, hakios_synaptics_init);
