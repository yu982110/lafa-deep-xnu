#!/usr/bin/env python3
"""patch-init-varskel-paths.py -- the var.skel "f" entries copy from a path that exists.

mount_writable() takes /etc/var.skel from the image it is running out of (in_image()) and, for
every "f" line, copies the file named by the fifth field into /private/var.  The image the init is
in may be reached as "" (the root itself) or as "/redwood" (the flash boot's second volume); when
in_image() resolves to the wrong one, every such seed failed with ENOENT (the eight
com.apple.*.plist of the mobile preferences among them) while the same files were there under
/redwood.  Try both spellings, and print the source on failure so the next boot says which one was
looked at.

Place in the chain next to patch-init-varseed.py (after it is fine; the anchors are unique).
    python3 ci/patch-init-varskel-paths.py <userland dir>
Exit: 0 applied (or already applied), 1 MISS, 2 usage.
"""
import pathlib
import sys

MARK = "HAKIOS-VARSKEL-PATHS"

OLD = '''			if (var_kept && lstat(f[4], &st) == 0) {
				files++;
			} else if (!copy_file(in_image(f[5]), f[4], (int)parse_number(f[1], 8), (int)parse_number(f[2], 10),
			    (int)parse_number(f[3], 10))) {
				printf("  %s: %s\\n", f[4], strerror(errno));
			}
			files++;'''

NEW = '''			if (var_kept && lstat(f[4], &st) == 0) {
				files++;
			} else {
				/* HAKIOS-VARSKEL-PATHS: the image is the root itself ("") or /redwood */
				static char varskel_src[256], varskel_alt[256];
				int varskel_ok;

				strcpy(varskel_src, in_image(f[5]));
				varskel_ok = copy_file(varskel_src, f[4], (int)parse_number(f[1], 8),
				    (int)parse_number(f[2], 10), (int)parse_number(f[3], 10));
				if (!varskel_ok) {
					strcpy(varskel_alt, "/redwood");
					strcpy(varskel_alt + 8, f[5]);
					varskel_ok = copy_file(varskel_alt, f[4], (int)parse_number(f[1], 8),
					    (int)parse_number(f[2], 10), (int)parse_number(f[3], 10));
					if (varskel_ok) {
						printf("  %s: from %s\\n", f[4], varskel_alt);
					}
				}
				if (!varskel_ok) {
					printf("  %s <- %s: %s\\n", f[4], varskel_src, strerror(errno));
				}
			}
			files++;'''


def main() -> int:
    root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else ".")
    src = next(iter(root.rglob("init.c")), None)
    if src is None:
        print("patch-init-varskel-paths: no init.c under %s" % root)
        return 1
    text = src.read_text(encoding="utf-8", errors="surrogateescape")
    if MARK in text:
        print("patch-init-varskel-paths: already applied")
        return 0
    if text.count(OLD) != 1:
        print("patch-init-varskel-paths: MISS (anchor %d times)" % text.count(OLD))
        return 1
    text = text.replace(OLD, NEW, 1)
    src.write_text(text, encoding="utf-8", errors="surrogateescape")
    print("patch-init-varskel-paths: var.skel file sources try in_image() and /redwood")
    return 0


if __name__ == "__main__":
    sys.exit(main())
