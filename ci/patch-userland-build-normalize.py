#!/usr/bin/env python3
"""HAKIOS-USERLAND-NORMALIZE: run the image normalizers from inside build.sh.

The job plists (`root/LaunchDaemons/`) are written by `mkjobs.py` and the launchd cache does not
exist at all until the image build: it is the stock cache of the sysimage
(`$DARWIN/rootfs/System/Library/xpc/launchd.plist`), which the payload has to carry so launchd
reads the whole job table from it.  So neither can be adjusted before `build.sh` runs -- this
patches build.sh to call the two normalizers after the jobs are generated and before mkapfs
packs the image:

    ci/patch-userland-varseed-prefs.py  .   the data-volume preferences (Setup/migration skipped)
    ci/patch-userland-jobs-cache.py     .   feature-flag args flattened, containermanagerd on,
                                            CommCenter off, and the stock cache brought in first

$GITHUB_WORKSPACE is what the GitHub job sets; without it (a local build) this is a no-op.

Idempotent.

    python3 ci/patch-userland-build-normalize.py <userland dir>
"""
import pathlib
import sys

MARK = "HAKIOS-USERLAND-NORMALIZE"

ANCHOR = "chmod 0644 root/LaunchDaemons/*.plist 2>/dev/null || true\n"

BLOCK = """# %s: after mkjobs.py wrote root/LaunchDaemons and before mkapfs packs the image, normalise
# the job table and seed the data-volume preferences (ci/patch-userland-*.py).  The launchd
# cache is the sysimage's stock one; the payload carries it so launchd reads every job from it.
if [ -n "${GITHUB_WORKSPACE:-}" ]; then
	if [ ! -f root/xpc/launchd.plist ] && [ -f "$DARWIN/rootfs/System/Library/xpc/launchd.plist" ]; then
		cp "$DARWIN/rootfs/System/Library/xpc/launchd.plist" root/xpc/launchd.plist
	fi
	python3 "$GITHUB_WORKSPACE/ci/patch-userland-varseed-prefs.py" . || true
	python3 "$GITHUB_WORKSPACE/ci/patch-userland-jobs-cache.py" . || true
fi
""" % MARK


def main() -> int:
    root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "hakios/userland")
    build = root / "build.sh"
    if not build.exists():
        hits = list(root.rglob("build.sh"))
        build = hits[0] if hits else None
    if build is None:
        print("patch-userland-build-normalize: MISS build.sh")
        return 1
    t = build.read_text(encoding="utf-8", errors="replace")
    if MARK in t:
        print("patch-userland-build-normalize: already applied")
        return 0
    inserted = False
    if ANCHOR in t:
        t = t.replace(ANCHOR, BLOCK + ANCHOR, 1)
        inserted = True
    else:
        # the upstream build.sh writes the jobs with mkjobs.py and has no chmod line of ours:
        # put the block right after that call (the cache copy and packing come later).
        import re
        m = re.search(r"^[^\n]*\./mkjobs\.py[^\n]*\n", t, re.M)
        if m:
            t = t[:m.end()] + BLOCK + t[m.end():]
            inserted = True
        elif "mkdir -p root/empty root/xpc root/hal\n" in t:
            t = t.replace("mkdir -p root/empty root/xpc root/hal\n",
                          BLOCK + "mkdir -p root/empty root/xpc root/hal\n", 1)
            inserted = True
    if not inserted:
        print("patch-userland-build-normalize: MISS anchor in build.sh")
        return 1
    build.write_text(t, encoding="utf-8")
    print("patch-userland-build-normalize: build.sh runs the normalizers before packing")
    return 0


if __name__ == "__main__":
    sys.exit(main())
