#!/usr/bin/env python3
"""HAKIOS-SWEETTWEAKS: seed the /private/var preference files that
refs/sweet-root-tweaks.py (data-a-live / SWEET, the images that reach the home
screen) writes into the root image.

That script cannot run here: this port keeps Darwin's root volume read-only on
the phone, so its /System/Library/xpc/launchd.plist and /private/var prefs cannot
be edited in place.  Everything sweet-root-tweaks puts under /private/var can be
seeded by init instead, the same way patch-init-varseed.py seeds the user
database: the files travel in the ramdisk under /varseed/private/var and init
copies them to the mounted data volume before launchd is execed.

Seeded (values from refs/sweet-root-tweaks.py):
  mobile/Library/Preferences/com.apple.springboard.plist        BKNoWatchdogs,
                                                                FBLaunchWatchdogExceptions,
                                                                MCForceShowCloudConfigurationUI=False
  mobile/Library/Preferences/com.apple.purplebuddy.plist        SetupDone, SetupFinishedAllSteps,
                                                                SetupVersion 11
  mobile/Library/Preferences/com.apple.purplebuddy.notbackedup.plist
  mobile/Library/Preferences/com.apple.migration.plist          LastSystemVersion 20F66
  mobile/Library/Preferences/com.apple.managedconfiguration.notbackedup.plist
  containers/{Bundle,Bundle/Application,Data,Data/System,Shared,Shared/SystemGroup,Temp}

Applied after patch-init-varseed.py (its varseed() call is the anchor) in
build-init.yml.  Idempotent; a missing anchor exits 1.
"""
import sys
from pathlib import Path

MARK = "HAKIOS-SWEETTWEAKS"

FN_ANCHOR = "static void\nmount_writable(void)\n{\n"

CALL_ANCHOR = "\tvarseed();\n"

# the seed list; uid 501 mobile, mode 0644, /varseed paths are in_image() names
HELPER = r'''/*
 * HAKIOS-SWEETTWEAKS: the /private/var half of refs/sweet-root-tweaks.py (which
 * edits a writable root image this port cannot have).  The files travel in the
 * ramdisk under /varseed and are copied to the mounted data volume here.
 */
struct sweettweak_seed {
	const char *from, *to;
};

static void
sweettweaks(void)
{
	static const char *const dirs[] = {
		"/private/var/containers",
		"/private/var/containers/Bundle",
		"/private/var/containers/Bundle/Application",
		"/private/var/containers/Data",
		"/private/var/containers/Data/System",
		"/private/var/containers/Shared",
		"/private/var/containers/Shared/SystemGroup",
		"/private/var/containers/Temp",
		"/private/var/mobile",
		"/private/var/mobile/Library",
		"/private/var/mobile/Library/Preferences",
	};
	static const struct sweettweak_seed seeds[] = {
		{ "/varseed/private/var/mobile/Library/Preferences/com.apple.springboard.plist",
		  "/private/var/mobile/Library/Preferences/com.apple.springboard.plist" },
		{ "/varseed/private/var/mobile/Library/Preferences/com.apple.purplebuddy.plist",
		  "/private/var/mobile/Library/Preferences/com.apple.purplebuddy.plist" },
		{ "/varseed/private/var/mobile/Library/Preferences/com.apple.purplebuddy.notbackedup.plist",
		  "/private/var/mobile/Library/Preferences/com.apple.purplebuddy.notbackedup.plist" },
		{ "/varseed/private/var/mobile/Library/Preferences/com.apple.migration.plist",
		  "/private/var/mobile/Library/Preferences/com.apple.migration.plist" },
		{ "/varseed/private/var/mobile/Library/Preferences/com.apple.managedconfiguration.notbackedup.plist",
		  "/private/var/mobile/Library/Preferences/com.apple.managedconfiguration.notbackedup.plist" },
	};
	unsigned i;

	for (i = 0; i < sizeof(dirs) / sizeof(dirs[0]); i++) {
		if (mkdir(dirs[i], 0755) != 0 && errno != 17) {   /* 17: EEXIST, freestanding init has no errno.h */
			printf("  sweettweaks: mkdir %s: %s\n", dirs[i], strerror(errno));
		}
	}
	for (i = 0; i < sizeof(seeds) / sizeof(seeds[0]); i++) {
		/* HAKIOS-SWEETTWEAKS-PATHS: the image is the root itself ("") or /redwood */
		static char st_src[256], st_alt[256];
		int st_ok;

		strcpy(st_src, in_image(seeds[i].from));
		st_ok = copy_file(st_src, seeds[i].to, 0644, 501, 501);
		if (!st_ok) {
			strcpy(st_alt, "/redwood");
			strcpy(st_alt + 8, seeds[i].from);
			st_ok = copy_file(st_alt, seeds[i].to, 0644, 501, 501);
		}
		if (!st_ok) {
			printf("  sweettweaks: %s <- %s: %s\n", seeds[i].to, st_src, strerror(errno));
		}
	}
	printf("-- sweettweaks: springboard/purplebuddy/migration preferences and containers --\n");
}

'''

CALL = "\tvarseed();\n\tsweettweaks();\n"


def main() -> int:
    root = Path(sys.argv[1] if len(sys.argv) > 1 else ".")
    src = next(iter(root.rglob("init.c")), None)
    if src is None:
        print("patch-init-sweettweaks: MISS init.c", file=sys.stderr)
        return 1
    text = src.read_text(encoding="utf-8", errors="replace")
    if MARK in text:
        print("patch-init-sweettweaks: already applied")
        return 0
    if text.count(FN_ANCHOR) != 1:
        print("patch-init-sweettweaks: MISS mount_writable anchor", file=sys.stderr)
        return 1
    if text.count(CALL_ANCHOR) != 1:
        print("patch-init-sweettweaks: MISS varseed() call (apply patch-init-varseed.py first)",
              file=sys.stderr)
        return 1
    text = text.replace(FN_ANCHOR, HELPER + FN_ANCHOR, 1)
    text = text.replace(CALL_ANCHOR, CALL, 1)
    src.write_text(text, encoding="utf-8")
    print("patch-init-sweettweaks: sweet-root-tweaks /private/var seeds added to init")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
