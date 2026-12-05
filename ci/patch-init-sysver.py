#!/usr/bin/env python3
"""patch-init-sysver.py -- payload files the slim image does not have, in front of the volume's.

Two directories are union-mounted (MNT_UNION) from the payload at the end of flash_root(), the way
ci/patch-init-xpcproxy.py puts xpcproxy over /usr/libexec: names the payload provides come from it,
every other name still comes from the volume (vfs_lookup.c, lookup_traverse_union(); the kernel is
built with CONFIG_UNION_MOUNTS).

  /redwood/patch/CoreServices   -> /System/Library/CoreServices
      SystemVersion.plist: the image has no such file and CoreServices/SpringBoard read it (the
      boot log shows OPENFAIL on it, then SpringBoard exits rv 5).
  /redwood/patch/HIDPlugins     -> /System/Library/HIDPlugins
      the slim image keeps only part of the directory; the full rootfs has 9.4 MB of filters and
      plugins, and backboardd probes them.

    python3 ci/patch-init-sysver.py <userland dir or hakios tree root>

Exit: 0 applied (or already applied), 1 MISS, 2 usage.
"""
import pathlib
import sys

MARK = "HAKIOS-SYSVER-UNION"
ANCHOR = "\tflash_root_mode = 1;\n"

BLOCK = '''\
\t/*
\t * HAKIOS-SYSVER-UNION: the image has no SystemVersion.plist and CoreServices/SpringBoard need
\t * it (the boot log shows OPENFAIL on it, then SpringBoard exits rv 5).  A file cannot be bound
\t * over a file, so union-mount the payload's CoreServices directory, which carries only
\t * SystemVersion.plist; every other name still comes from the volume.
\t */
\t{
\t\tstruct stat sv_st;

\t\tif (stat("/redwood/patch/CoreServices", &sv_st) == 0) {
\t\t\tint sv_m = mount("bindfs", "/System/Library/CoreServices",
\t\t\t    MNT_RDONLY | MNT_UNION, (void *)"/redwood/patch/CoreServices");

\t\t\tprintf("  sysver: union mount: %s\\n", sv_m == 0 ? "ok" : strerror(errno));
\t\t}
\t}
\t/*
\t * HAKIOS-HIDPLUGINS-UNION: the slim image's HIDPlugins directory is partial; overlay the
\t * payload's copy from the full rootfs (a directory union mount, as above).
\t */
\t{
\t\tstruct stat hid_st;

\t\tif (stat("/redwood/patch/HIDPlugins", &hid_st) == 0) {
\t\t\tint hid_m = mount("bindfs", "/System/Library/HIDPlugins",
\t\t\t    MNT_RDONLY | MNT_UNION, (void *)"/redwood/patch/HIDPlugins");

\t\t\tprintf("  hidplugins: union mount: %s\\n", hid_m == 0 ? "ok" : strerror(errno));
\t\t}
\t}
'''


def find_init_c(where):
    p = pathlib.Path(where)
    for c in (p / "src" / "init.c", p / "userland" / "src" / "init.c", p / "init.c"):
        if c.is_file():
            return c
    for c in p.rglob("init.c"):
        if c.parent.name == "src":
            return c
    return None


def main(where):
    f = find_init_c(where)
    if f is None:
        print("patch-init-sysver: init.c not found (looked under %s)" % where)
        return 1
    text = f.read_text(errors="surrogateescape")
    if MARK in text:
        print("patch-init-sysver: already applied (%s)" % f)
        return 0
    n = text.count(ANCHOR)
    if n != 1:
        print("patch-init-sysver: MISS: flash_root_mode = 1 appears %d times" % n)
        return 1
    i = text.index(ANCHOR)
    text = text.replace(ANCHOR, BLOCK + ANCHOR, 1)
    f.write_text(text, errors="surrogateescape")
    line = text[:i].count("\n") + 1
    print("patch-init-sysver: payload CoreServices + HIDPlugins union mounts at the end of "
          "flash_root (%s line %d)" % (f, line))
    print("patch-init-sysver: payload /redwood/patch/CoreServices, /redwood/patch/HIDPlugins")
    print("patch-init-sysver: boot log: grep -a 'sysver:' and 'hidplugins:'")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(__doc__)
        raise SystemExit(2)
    raise SystemExit(main(sys.argv[1]))
