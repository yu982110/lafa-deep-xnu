#!/usr/bin/env python3
"""patch-init-gputest.py -- run the GPU self test (vktest) before launchd takes over.

launchd reads its jobs from the image's MRM cache and does not start a job that only exists as a
new plist, so vktest cannot be started as a LaunchDaemon here.  init's own hand-over point is a
place that runs once, with /System mounted and the kernel's IOKit services already published:

    mount_writable();            <- data volume there
    configure_inject();          <- the kernel's insert table
    execve("/sbin/launchd.darwin")   <- never returns

Inserted right before configure_inject(), after a pause that gives the pandora_gpu driver's own
kernel thread the time to run its bring-up levels (1-15 take several seconds, SCM/PAS included):
vktest then dlopen()s /usr/lib/libvulkan_freedreno.dylib, opens the kernel's Adreno user client and
prints VKTEST: lines to /dev/console, where the loader log carries them home.  It runs and returns;
the boot then continues to launchd as before.

    python3 ci/patch-init-gputest.py <userland dir>

Exit: 0 applied (or already applied), 1 MISS, 2 usage.
"""
import pathlib
import sys

MARK = "HAKIOS-GPUTEST"

# patch-init-exec-launchd.py inserts its hand-over block at mount_writable(); configure_inject()
# is the first statement of that block.  The two lines make the spot unique.
ANCHOR = "\tconfigure_inject();\n\t{\n\t\tstatic const char *const hk_ld[] = {\n"

ADD = '''\t/*
\t * HAKIOS-GPUTEST: the Adreno bring-up is a kernel thread of its own (pandora_gpu=15); give it
\t * the seconds it needs and run the userland half -- Turnip (Mesa's freedreno Vulkan driver) over
\t * the PandoraAdrenoGpu user client -- before launchd takes process 1.  vktest writes VKTEST:
\t * lines to /dev/console by itself.
\t */
\tif (boot_arg("pandora_gpu") != NULL) {
\t\tusleep(15000000);
\t\trun_command("/usr/libexec/vktest");
\t}
'''

PROTO = "static void run_command(char *line);\n"
PROTO_ANCHOR = "static void\nflash_root("


def main(where):
    p = pathlib.Path(where)
    f = None
    for c in (p / "src" / "init.c", p / "init.c"):
        if c.is_file():
            f = c
            break
    if f is None:
        print("patch-init-gputest: init.c not found")
        return 1
    text = f.read_text(errors="surrogateescape")
    if MARK in text:
        print("patch-init-gputest: already applied (%s)" % f)
        return 0
    if text.count(ANCHOR) != 1:
        print("patch-init-gputest: MISS hand-over anchor (%d times)" % text.count(ANCHOR))
        return 1
    if text.count(PROTO_ANCHOR) != 1:
        print("patch-init-gputest: MISS flash_root prototype anchor")
        return 1
    text = text.replace(PROTO_ANCHOR, PROTO + "\n" + PROTO_ANCHOR, 1)
    text = text.replace(ANCHOR, ADD + ANCHOR, 1)
    f.write_text(text, errors="surrogateescape")
    print("patch-init-gputest: vktest runs 15 s after mount_writable(), before launchd (%s)" % f)
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(__doc__)
        raise SystemExit(2)
    raise SystemExit(main(sys.argv[1]))
