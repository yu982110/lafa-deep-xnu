#!/usr/bin/env python3
"""patch-kernel-hide-rd.py -- keep the init ramdisk's rd=md0 out of what launchd reads.

launchd decides its boot environment from kern.bootargs; with rd=md0 in it (this port boots an
init ramdisk) launchd printed

    Restore environment starting.

and skipped the boot tasks that create the user database and its login persona (keybag,
usermanagerd, ...). containermanagerd then answered USER_HOME_DIRECTORY_MISSING, backboardd died
on -[NSURL initFileURLWithPath:]: nil, and SpringBoard lost its window server.

v1 blanked rd=md0 inside PE_boot_args()' buffer from bsd_init -- that buffer lives in the kernel's
static (read-only after relocation) region and the write panicked ("Unexpected fault in kernel
static region", boots 41f/42).  v2 looked for `KERN_BOOTARGS + PE_boot_args()` in a file, which
this XNU does not have (boot 45, run 61: MISS).

v3 patches what actually serves the sysctl: `sysctl_sysctl_bootargs()` in
bsd/kern/kern_sysctl.c copies PE_boot_args() into a **local array** with strlcpy and hands that
copy to sysctl_io_string().  Blanking rd=md0 there touches only the stack copy; the kernel keeps
parsing the real command line, and userspace (launchd) gets a line without rd=md0.

    python3 ci/patch-kernel-hide-rd.py <xnu tree>
"""
import pathlib
import sys

MARK = "HAKIOS-HIDE-RD"

ANCHOR = "strlcpy(buf, PE_boot_args(), BOOT_LINE_LENGTH);"

# Inserted right after the strlcpy in sysctl_sysctl_bootargs().  buf is char[BOOT_LINE_LENGTH]
# on the stack; the loop only ever reads inside it and only writes the six token bytes.
PATCH = r'''	/* HAKIOS-HIDE-RD: kern.bootargs is where launchd decides its boot environment.  Keep the
	 * rd=md0 of this port's init ramdisk out of the *copy* handed to userspace, or launchd takes
	 * the restore path and the boot tasks that create the user's persona never run.  The kernel's
	 * own parsing still sees the real PE_boot_args() string. */
	for (int hakios_hi = 0; hakios_hi + 6 < BOOT_LINE_LENGTH && buf[hakios_hi] != 0; hakios_hi++) {
		if (buf[hakios_hi] == 'r' && buf[hakios_hi + 1] == 'd' && buf[hakios_hi + 2] == '=' &&
		    buf[hakios_hi + 3] == 'm' && buf[hakios_hi + 4] == 'd' && buf[hakios_hi + 5] == '0' &&
		    (buf[hakios_hi + 6] == ' ' || buf[hakios_hi + 6] == 0)) {
			for (int hakios_hk = 0; hakios_hk < 6; hakios_hk++) {
				buf[hakios_hi + hakios_hk] = ' ';
			}
		}
	}
'''


def find_file(root):
    p = root / "bsd/kern/kern_sysctl.c"
    if p.is_file() and ANCHOR in p.read_text(errors="surrogateescape"):
        return p
    for cand in (root / "bsd/kern").glob("*.c"):
        t = cand.read_text(errors="surrogateescape")
        if ANCHOR in t:
            return cand
    return None


def main(where):
    root = pathlib.Path(where)
    if not (root / "bsd/kern").is_dir():
        print("patch-kernel-hide-rd: MISS: %s has no bsd/kern" % root)
        return 1
    f = find_file(root)
    if f is None:
        print("patch-kernel-hide-rd: MISS: no file with %r" % ANCHOR)
        return 1
    t = f.read_text(errors="surrogateescape")
    if MARK in t:
        print("patch-kernel-hide-rd: already applied (%s)" % f)
        return 0
    if t.count(ANCHOR) != 1:
        print("patch-kernel-hide-rd: MISS: %r occurs %d times" % (ANCHOR, t.count(ANCHOR)))
        return 1
    t = t.replace(ANCHOR, ANCHOR + "\n" + PATCH, 1)
    f.write_text(t, errors="surrogateescape")
    print("patch-kernel-hide-rd: kern.bootargs copy blanked of rd=md0 (%s)" % f)
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(__doc__)
        raise SystemExit(2)
    raise SystemExit(main(sys.argv[1]))
