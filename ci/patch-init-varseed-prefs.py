#!/usr/bin/env python3
"""HAKIOS-VARSEED-PREFS: put the data-volume preferences in place before launchd.

A second, independent seed step for init's mount_writable(): after patch-init-varseed.py has put
the account records on the data volume, this copies the preferences the K90 Pro Max (data-a-live/
myron) and ios-fuxi (sweet-root-tweaks.py) bake into their images:

    com.apple.migration                       LastSystemVersion -> no hour-long DataMigration
    com.apple.springboard                     BKNoWatchdogs, no cloud-configuration UI
    com.apple.purplebuddy                     setup already done; every mini-buddy off
    com.apple.purplebuddy.notbackedup         the mini-buddy flags
    com.apple.managedconfiguration.notbackedup  no lockdown cloud configuration

They live in the payload as /varseed/mobile/Library/Preferences/*.plist and are owned by mobile
(501) so SpringBoard can read them.  init is linked against a bare libc that has strcpy but no
snprintf/strcat/strlen, so the paths are built with explicit loops here.

Idempotent.

    python3 ci/patch-init-varseed-prefs.py <userland dir>
"""
import pathlib
import sys

MARK = "HAKIOS-VARSEED-PREFS"

FUNC = '''
/*
 * @MARK@: the data-volume preferences the K90 Pro Max / ios-fuxi image ships, put in place next
 * to the account records (patch-init-varseed.py) and before launchd runs.  Without these a fresh
 * volume runs the migration and the Setup wizard instead of showing SpringBoard.
 * init links a bare libc: no snprintf/strcat/strlen here, so the paths are copied by loop.
 */
static void
varseed_prefs_path(char *out, const char *prefix, const char *name)
{
	while (*prefix != 0) {
		*out++ = *prefix++;
	}
	while (*name != 0) {
		*out++ = *name++;
	}
	*out++ = '.';
	*out++ = 'p';
	*out++ = 'l';
	*out++ = 'i';
	*out++ = 's';
	*out++ = 't';
	*out = 0;
}

static void
varseed_prefs(void)
{
	static const char *const prefs[] = {
		"com.apple.migration",
		"com.apple.springboard",
		"com.apple.purplebuddy",
		"com.apple.purplebuddy.notbackedup",
		"com.apple.managedconfiguration.notbackedup",
	};
	static const char src_prefix[] = "/varseed/mobile/Library/Preferences/";
	static const char dst_prefix[] = "/private/var/mobile/Library/Preferences/";
	char src[160], dst[160];
	unsigned i, put = 0;
	int ok;

	ok = mkdir("/private/var/mobile/Library", 0755) == 0 || errno == 17;
	if (ok) {
		ok = mkdir("/private/var/mobile/Library/Preferences", 0755) == 0 || errno == 17;
	}
	if (!ok) {
		printf("  varseed prefs: %s\\n", strerror(errno));
		return;
	}
	for (i = 0; i < sizeof(prefs) / sizeof(prefs[0]); i++) {
		varseed_prefs_path(src, src_prefix, prefs[i]);
		varseed_prefs_path(dst, dst_prefix, prefs[i]);
		if (copy_file(in_image(src), dst, 0600, 501, 501)) {
			put++;
		} else {
			printf("  varseed prefs: %s: %s\\n", dst, strerror(errno));
		}
	}
	printf("  varseed prefs: %u of %u preferences\\n", put, i);
}
'''
FUNC = FUNC.replace("@MARK@", MARK)

CALL_ANCHOR = "\tvarseed();\n"
CALL_ADD = "\tvarseed_prefs(); /* " + MARK + " */\n"

FUNC_ANCHOR = "static void\nmount_writable(void)\n{\n"


def main() -> int:
    root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "hakios/userland")
    init = root / "src" / "init.c"
    if not init.exists():
        hits = list(root.rglob("src/init.c"))
        init = hits[0] if hits else None
    if init is None:
        print(f"patch-init-varseed-prefs: MISS init.c under {root}")
        return 1
    t = init.read_text(encoding="utf-8", errors="replace")
    if MARK in t:
        print("patch-init-varseed-prefs: already applied")
        return 0
    if CALL_ANCHOR not in t:
        print("patch-init-varseed-prefs: MISS varseed() call (apply patch-init-varseed.py first)")
        return 1
    if FUNC_ANCHOR not in t:
        print("patch-init-varseed-prefs: MISS mount_writable() anchor")
        return 1
    t = t.replace(FUNC_ANCHOR, FUNC + "\n" + FUNC_ANCHOR, 1)
    t = t.replace(CALL_ANCHOR, CALL_ANCHOR + CALL_ADD, 1)
    init.write_text(t, encoding="utf-8")
    print("patch-init-varseed-prefs: prefs seeded before launchd")
    return 0


if __name__ == "__main__":
    sys.exit(main())
