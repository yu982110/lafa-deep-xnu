#!/usr/bin/env python3
"""HAKIOS-CONSOLEDUMP: mirror interesting console lines into the loader ring.

The upstream wheel is refs/ios-popsicle/patches/0047-sweet-persistent-console-log.patch:
every character that reaches the console (kernel printf AND /dev/console writes
of daemons) passes through `_cnputs()` in osfmk/console/serial_console.c, so
that is where the port hooks its 4 MiB ring.  This port has no sweet_ufs(), but
it has the loader ring (loader_log_line, readable with `oem logtail` over the
host chain), so capture the lines that matter and put them there:

  * a 512-byte line buffer filled from _cnputs();
  * on a newline, if the line mentions one of CONSOLE_KEYWORDS, hand it to
    loader_log_line();
  * capture starts at bsd_init (vfsinit) so no early-boot console output
    reaches the ring before the port's own logging is up.

That is how SpringBoard's abort reason (dyld stderr, launchd messages) becomes
readable from the host without filming the panel.

Idempotent; exits 1 on a drifted anchor.

    python3 ci/patch-kernel-consoledump.py hakios/xnu-src/xnu-8796.121.2
"""
import sys
from pathlib import Path

MARK = "HAKIOS-CONSOLEDUMP"

NEW_FILE = r"""/*
 * HAKIOS-CONSOLEDUMP: the interesting part of the console, in the loader ring.
 *
 * Upstream (refs/ios-popsicle 0047) keeps a 4 MiB ring of every console
 * character and writes it to flash.  This port's loader ring is small and the
 * host chain can read it with `oem logtail`, so keep only the lines that say
 * why something died: dyld's diagnostics, SpringBoard's aborts, the kernel's
 * fatal messages.
 */
#include <sys/types.h>

extern void loader_log_line(const char *line);

volatile int hakios_console_ready;

static const char *const hakios_console_keywords[] = {
	"dyld", "Dyld", "DYLD",
	"SpringBoard",
	"Abort", "abort", "EXC_", "Fatal", "fatal",
	"Library not loaded", "Symbol not found",
	"assertion", "Assertion", "assert",
	"panic", "Panic",
	"failed to", "Failed to",
	"Terminating app", "uncaught exception", "NSException", "NSInternalInconsistency",
	"reason:", "could not initialize", "XPC", "xpc", "bootstrap",
	"sandbox", "Sandbox", "denied", "Denied", "entitlement", "Entitlement",
};

static int
hakios_console_interesting(const char *line, int len)
{
	unsigned i;
	if (len < 6) {
		return 0;
	}
	for (i = 0; i < sizeof(hakios_console_keywords) / sizeof(hakios_console_keywords[0]); i++) {
		const char *k = hakios_console_keywords[i];
		int klen = 0;
		while (k[klen] != 0) {
			klen++;
		}
		for (int at = 0; at + klen <= len; at++) {
			int j = 0;
			while (j < klen && line[at + j] == k[j]) {
				j++;
			}
			if (j == klen) {
				return 1;
			}
		}
	}
	return 0;
}

void
hakios_console_capture(const char *c, int size)
{
	static char line[512];
	static int pos;
	char out[560];

	if (!hakios_console_ready || size <= 0) {
		return;
	}
	for (int i = 0; i < size; i++) {
		char ch = c[i];
		if (ch == '\r') {
			continue;
		}
		if (ch == '\n') {
			if (pos > 0 && hakios_console_interesting(line, pos)) {
				int at = 0;
				out[at++] = 'C';
				out[at++] = ':';
				out[at++] = ' ';
				for (int j = 0; j < pos && at < (int)sizeof(out) - 1; j++) {
					out[at++] = line[j];
				}
				out[at] = 0;
				loader_log_line(out);
			}
			pos = 0;
		} else if (pos < (int)sizeof(line) - 1) {
			line[pos++] = ch;
		}
	}
}
"""

# serial_console.c: all console output goes through _cnputs()
CONSOLE_ANCHOR = """\
static inline void
_cnputs(char *c, int size, bool poll)
{
	extern int disableConsoleOutput;

	if (disableConsoleOutput) {
		return;
	}
"""

CONSOLE_INSERT = """\
extern void hakios_console_capture(const char *c, int size); /* HAKIOS-CONSOLEDUMP */

static inline void
_cnputs(char *c, int size, bool poll)
{
	extern int disableConsoleOutput;

	hakios_console_capture(c, size);

	if (disableConsoleOutput) {
		return;
	}
"""

# bsd_init.c: capture starts once bsd_init runs (vfsinit)
INIT_ANCHOR = "\tvfsinit();\n"
INIT_INSERT = """\
	vfsinit();
	{
		/* HAKIOS-CONSOLEDUMP: from here the console is worth keeping */
		extern volatile int hakios_console_ready;
		hakios_console_ready = 1;
	}
"""

FILES_ANCHOR = "bsd/kern/hakios_bootprogress.c\t\t\tstandard\n"
FILES_INSERT = ("bsd/kern/hakios_bootprogress.c\t\t\tstandard\n"
                "bsd/kern/hakios_console_dump.c\t\t\tstandard\n")


def main() -> int:
    root = Path(sys.argv[1] if len(sys.argv) > 1 else "xnu")
    console = next(iter(root.rglob("osfmk/console/serial_console.c")), None)
    bsdinit = next(iter(root.rglob("bsd/kern/bsd_init.c")), None)
    files = next(iter(root.rglob("bsd/conf/files")), None)
    for p, name in ((console, "serial_console.c"), (bsdinit, "bsd_init.c"), (files, "bsd/conf/files")):
        if p is None:
            print(f"patch-consoledump: MISS {name}", file=sys.stderr)
            return 1
    ctext = console.read_text(encoding="utf-8", errors="replace")
    if MARK in ctext:
        print("patch-consoledump: already applied")
        return 0
    if ctext.count(CONSOLE_ANCHOR) != 1:
        print("patch-consoledump: MISS _cnputs anchor", file=sys.stderr)
        return 1
    itext = bsdinit.read_text(encoding="utf-8", errors="replace")
    if itext.count(INIT_ANCHOR) != 1:
        print("patch-consoledump: MISS vfsinit anchor", file=sys.stderr)
        return 1
    ftext = files.read_text(encoding="utf-8", errors="replace")
    if ftext.count(FILES_ANCHOR) != 1:
        print("patch-consoledump: MISS conf/files anchor (apply patch-kernel-bootprogress.py first)",
              file=sys.stderr)
        return 1

    new = root / "bsd/kern/hakios_console_dump.c"
    new.write_text("/* " + MARK + " */\n" + NEW_FILE, encoding="utf-8")
    console.write_text(ctext.replace(CONSOLE_ANCHOR, CONSOLE_INSERT, 1), encoding="utf-8")
    bsdinit.write_text(itext.replace(INIT_ANCHOR, INIT_INSERT, 1), encoding="utf-8")
    files.write_text(ftext.replace(FILES_ANCHOR, FILES_INSERT, 1), encoding="utf-8")
    print("patch-consoledump: console keywords mirrored to the loader ring")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
