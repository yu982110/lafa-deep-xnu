#!/usr/bin/env python3
"""Add an early framebuffer console to the pandora/lafa kernel.

The pandora kernel panics before pe_init() sets up the console, so on this phone --
which has no debug UART -- a crash there is completely silent.  This patch appends a
tiny printer to osfmk/arm/arm_init.c that writes straight into the panel framebuffer
(0xfc800000, 1440x3136, stride 5760; measured on the real device and identical to the
value pandora's own mkadt_pandora.py uses) and calls it from the first C entry points:

    arm_init()            osfmk/arm/arm_init.c          -- the first C code that runs
    machine_startup()     osfmk/arm64/machine_routines.c
    kernel_bootstrap()    osfmk/kern/startup.c

Every call prints a tag, so the last line on the screen names the last milestone that
was reached.  No new file is added (the build's file lists are not touched): the code
is appended to arm_init.c and prototypes are injected into the other two files.

    python3 ci/patch-kernel-pandora-earlyfb.py <xnu tree>

Idempotent: a tree that already carries the marker is left alone.
"""
import pathlib
import sys

MARK = "HAKIOS-EARLYFB"
FONT = pathlib.Path(__file__).with_name("hakios") / "earlyfb-font.inc"

ARM_INIT = "osfmk/arm/arm_init.c"
MACHINE_ROUTINES = "osfmk/arm64/machine_routines.c"
STARTUP = "osfmk/kern/startup.c"

# anchors: exact lines from xnu-8796.121.2 (verified against apple-oss-distributions/xnu)
ANCHOR_ARM_INIT = "\tarm_setup_pre_sign();\n"
ANCHOR_MACHINE_STARTUP = "\tmachine_conf();\n"
ANCHOR_KERNEL_BOOTSTRAP = "\tprintf(\"%s\\n\", version); /* log kernel version */\n"

CODE = r"""
/* ------------------------------------------------------------------------------------------------
 * HAKIOS-EARLYFB: a console that exists before the kernel has one.
 *
 * Writes 8x16 glyphs straight into the panel framebuffer with the MMU off (the only mode this can
 * be reached in before arm_vm_init) and prints nothing else.  The point is that the last line on
 * the screen names the last place the boot reached: with no UART and the panic console not up yet,
 * this is the only way to see where a crash happens.
 * ------------------------------------------------------------------------------------------------ */
#define EARLYFB_PA       0xfc800000ULL
#define EARLYFB_W        1440
#define EARLYFB_H        3136
#define EARLYFB_STRIDE   5760
#define EARLYFB_COLS     (EARLYFB_W / 8)
#define EARLYFB_ROWS     (EARLYFB_H / 16)

static const unsigned char earlyfb_font[95][16] = {
FONT_TABLE
};

static uint32_t earlyfb_col, earlyfb_row;
static volatile uint32_t *earlyfb_fb;
static int earlyfb_ready;

void earlyfb_init(void);
void earlyfb_putc(char c);
void earlyfb_puts(const char *s);
void earlyfb_kv(const char *tag, uint64_t value);

void
earlyfb_init(void)
{
	earlyfb_fb = (volatile uint32_t *)(uintptr_t)EARLYFB_PA;
	earlyfb_col = earlyfb_row = 0;
	earlyfb_ready = 1;
	for (uint32_t y = 0; y < EARLYFB_ROWS; y++) {
		for (uint32_t x = 0; x < EARLYFB_W; x++) {
			earlyfb_fb[y * 16 * (EARLYFB_STRIDE / 4) + x] = 0;
		}
	}
}

static void
earlyfb_glyph(char c)
{
	const unsigned char *g;
	uint32_t px = earlyfb_col * 8, py = earlyfb_row * 16;

	if (c < 32 || c > 126) {
		c = '?';
	}
	g = earlyfb_font[(unsigned)c - 32];
	for (uint32_t row = 0; row < 16; row++) {
		uint32_t bits = g[row];
		volatile uint32_t *line = earlyfb_fb + (py + row) * (EARLYFB_STRIDE / 4) + px;
		for (uint32_t bit = 0; bit < 8; bit++) {
			line[bit] = (bits & (0x80u >> bit)) ? 0x00ffffffu : 0x00000000u;
		}
	}
}

void
earlyfb_putc(char c)
{
	if (!earlyfb_ready) {
		return;
	}
	if (c == '\n') {
		earlyfb_col = 0;
		earlyfb_row++;
	} else if (c == '\r') {
		earlyfb_col = 0;
	} else {
		earlyfb_glyph(c);
		if (++earlyfb_col >= EARLYFB_COLS) {
			earlyfb_col = 0;
			earlyfb_row++;
		}
	}
	if (earlyfb_row >= EARLYFB_ROWS) {          /* scroll: move the lines up 16 pixels */
		volatile uint32_t *fb = earlyfb_fb;
		for (uint32_t y = 0; y < (EARLYFB_ROWS - 1) * 16; y++) {
			for (uint32_t x = 0; x < EARLYFB_W; x++) {
				fb[y * (EARLYFB_STRIDE / 4) + x] = fb[(y + 16) * (EARLYFB_STRIDE / 4) + x];
			}
		}
		for (uint32_t y = (EARLYFB_ROWS - 1) * 16; y < EARLYFB_ROWS * 16; y++) {
			for (uint32_t x = 0; x < EARLYFB_W; x++) {
				fb[y * (EARLYFB_STRIDE / 4) + x] = 0;
			}
		}
		earlyfb_row = EARLYFB_ROWS - 1;
	}
}

void
earlyfb_puts(const char *s)
{
	while (*s) {
		earlyfb_putc(*s++);
	}
}

/* "<tag> 0x<value>\n", for the milestones that carry one */
void
earlyfb_kv(const char *tag, uint64_t value)
{
	static const char hex[] = "0123456789abcdef";
	char buf[17];
	int i = 16;

	buf[16] = 0;
	do {
		buf[--i] = hex[value & 0xf];
		value >>= 4;
	} while (value != 0 && i > 0);
	earlyfb_puts(tag);
	earlyfb_putc(' ');
	earlyfb_putc('0');
	earlyfb_putc('x');
	earlyfb_puts(buf + i);
	earlyfb_putc('\n');
}
"""

PROTO = """/* HAKIOS-EARLYFB: the printer appended to osfmk/arm/arm_init.c */
void earlyfb_init(void);
void earlyfb_puts(const char *s);
void earlyfb_kv(const char *tag, uint64_t value);
"""

CALL_ARM_INIT = """\t/* HAKIOS-EARLYFB: first C frame in the kernel; the last line on the screen is the last milestone */
	earlyfb_init();
	earlyfb_puts("EARLYFB arm_init\\n");
	earlyfb_kv("EARLYFB boot_args", (uint64_t)(uintptr_t)args);
"""

CALL_MACHINE_STARTUP = """\t/* HAKIOS-EARLYFB */
	earlyfb_puts("EARLYFB machine_startup\\n");
"""

CALL_BOOTSTRAP = """\t/* HAKIOS-EARLYFB */
	earlyfb_puts("EARLYFB kernel_bootstrap\\n");
"""


def read(p):
    return p.read_text(encoding="utf-8", errors="replace")


def write(p, t):
    p.write_bytes(t.encode("utf-8"))


def patch(tree):
    arm = tree / ARM_INIT
    mr = tree / MACHINE_ROUTINES
    st = tree / STARTUP
    for p in (arm, mr, st):
        if not p.exists():
            raise SystemExit("patch-kernel-pandora-earlyfb: missing %s" % p)
        if MARK in read(p):
            print("already patched:", p.relative_to(tree))
    if MARK in read(arm):
        return 0

    # 1) append the printer to arm_init.c
    src = read(arm)
    table = FONT.read_text(encoding="utf-8")
    code = CODE.replace("FONT_TABLE", table.rstrip("\n"))
    write(arm, src + "\n" + code)

    # 2) first C entry: arm_init(); the prototypes go at the top of the file because the
    #    implementation is appended at the bottom
    src = read(arm)
    if ANCHOR_ARM_INIT not in src:
        raise SystemExit("patch-kernel-pandora-earlyfb: arm_init anchor not found")
    src = src.replace(ANCHOR_ARM_INIT, CALL_ARM_INIT + ANCHOR_ARM_INIT, 1)
    lines = src.split("\n")
    for i, l in enumerate(lines):
        if l.startswith("#include"):
            lines.insert(i + 1, PROTO)
            break
    write(arm, "\n".join(lines))

    # 3) machine_startup()
    src = read(mr)
    if ANCHOR_MACHINE_STARTUP not in src:
        raise SystemExit("patch-kernel-pandora-earlyfb: machine_startup anchor not found")
    src = src.replace(ANCHOR_MACHINE_STARTUP, CALL_MACHINE_STARTUP + ANCHOR_MACHINE_STARTUP, 1)
    if "#include <arm/cpuid_internal.h>\n" in src:
        src = src.replace("#include <arm/cpuid_internal.h>\n", "#include <arm/cpuid_internal.h>\n" + PROTO, 1)
    write(mr, src)

    # 4) kernel_bootstrap()
    src = read(st)
    if ANCHOR_KERNEL_BOOTSTRAP not in src:
        raise SystemExit("patch-kernel-pandora-earlyfb: kernel_bootstrap anchor not found")
    src = src.replace(ANCHOR_KERNEL_BOOTSTRAP, CALL_BOOTSTRAP + ANCHOR_KERNEL_BOOTSTRAP, 1)
    if "void\nkernel_bootstrap(void)\n" in src:
        src = src.replace("void\nkernel_bootstrap(void)\n", PROTO + "void\nkernel_bootstrap(void)\n", 1)
    write(st, src)

    print("patched: arm_init.c / machine_routines.c / startup.c")
    return 0


def main(argv):
    if len(argv) != 2:
        sys.exit(__doc__)
    return patch(pathlib.Path(argv[1]))


if __name__ == "__main__":
    sys.exit(main(sys.argv))
