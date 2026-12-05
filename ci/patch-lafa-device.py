#!/usr/bin/env python3
"""HAKIOS-LAFA: put the lafa device package and its touch driver into the hakios clone.

The kernel that our bare workflow builds comes from a fresh clone of
`oosexgang/hakios-xnu-kernel` (`hakios/`). The lafa device package itself is the copy the
workflow makes from the device package in this repository (`cp -r lafa hakios/devices/lafa`).
Two things the device package does not have yet are prepared here, from `ci/conf/lafa/`:

  1. `ci/conf/lafa/drivers/**`        -> `hakios/devices/lafa/drivers/**`
     the phone's own drivers: today `drivers/input/hakios.synaptics.c` and its `conf`
     (`driver SYNAPTICS`), which `xnu/apply.sh` copies to `bsd/dev/hakios.synaptics.c` into the
     kernel tree by the conf's `file` line (tools/hakios-config.py external-files);
  2. `ci/conf/lafa/configs/**`        -> `hakios/devices/lafa/configs/**`
     the lafa fragment and defconfig (`lafa.config`, `lafa_defconfig`);
  3. `ci/conf/lafa/soc/configs/**`   -> `hakios/devices/lafa/soc/configs/**`
     the sm8850 family fragment, if the overlay carries one;
  4. `CONFIG_HAKIOS_SYNAPTICS=y` appended to `hakios/devices/lafa/configs/lafa.config`
     under the marker comment below, so the configure step (`make lafa_defconfig`) builds the
     touch driver in (`HAKIOS_SYNAPTICS` -> `optional hakios_synaptics`).

That order matters: all of it has to be in place BEFORE the workflow's configure step
(`make lafa_defconfig`), and after the clone. The script is idempotent: the second run finds
everything already in place and writes nothing; running it with --check only says what it
would do and exits 0 (or 1 when the tree is not one it can patch).

Usage:
    python3 ci/patch-lafa-device.py [REPO-ROOT] [--check]

    REPO-ROOT   the checkout root: the directory with `ci/conf/lafa/` and the `hakios/` clone
                (default: the current directory; in the workflow that is $GITHUB_WORKSPACE)
    --check     report only, write nothing (exit 0 when the anchors are there)

Exit codes: 0 = in place / nothing to do, 1 = the tree or the overlay is not what this expects
(MISS; nothing written), 2 = usage.
"""
import sys
from pathlib import Path

MARK = "HAKIOS-LAFA-DEVICE"
TOUCH_SYMBOL = "CONFIG_HAKIOS_SYNAPTICS"
TOUCH_LINE = TOUCH_SYMBOL + "=y"
MARKER_LINES = (
    "# " + MARK + ": the Synaptics S3910 touch screen of the realme GT8 Pro (lafa).",
    "# It is in ci/conf/lafa/drivers/input/ (hakios.synaptics.c + conf); see docs/TOUCH-PORT-NOTES.md.",
    TOUCH_LINE,
)

# files of the overlay that must be there, or nothing is copied (a broken overlay is a MISS, not
# a half-patched tree)
REQUIRED_OVERLAY = (
    "configs/lafa.config",
    "configs/lafa_defconfig",
    "drivers/input/conf",
    "drivers/input/hakios.synaptics.c",
)

# trees copied over the device package, in order: (overlay subdirectory, device subdirectory)
TREES = (
    ("drivers", "drivers"),
    ("configs", "configs"),
    ("soc/configs", "soc/configs"),
)

# lafa.config is not copied byte for byte: the copy has one extra block (MARKER_LINES) that this
# script owns, so the second run compares the destination against "overlay + that block".
LAFA_CONFIG = "configs/lafa.config"

USAGE = "usage: patch-lafa-device.py [REPO-ROOT] [--check]"


def fail(message: str) -> int:
    print("patch-lafa-device: " + message, file=sys.stderr)
    return 1


def read_text(path: Path) -> str:
    with path.open("r", encoding="utf-8", errors="surrogateescape", newline="") as f:
        return f.read()


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", errors="surrogateescape", newline="") as f:
        f.write(text)


def split_lafline(line: str) -> bool:
    """Is this line a setting (or a 'is not set') of the touch driver's symbol?"""
    s = line.strip()
    return s.startswith(TOUCH_SYMBOL + "=") or s == "# " + TOUCH_SYMBOL + " is not set"


def without_owned_block(text: str) -> str:
    """The config without the lines this script owns (stale values, an old marker block).

    Used to make the destination equal to "the overlay, made current": the second run then
    compares equal and writes nothing, and a changed overlay still propagates.
    """
    kept = []
    for line in text.splitlines():
        if split_lafline(line):
            continue
        if line.strip().startswith("# " + MARK + ":") or line.strip() in MARKER_LINES:
            continue
        kept.append(line)
    while kept and not kept[-1].strip():
        kept.pop()
    return "\n".join(kept) + "\n"


def desired_lafa_config(overlay_path: Path, device_path: Path) -> str:
    """What lafa.config must be: the overlay's own text, then the marker block."""
    base = read_text(overlay_path) if overlay_path.is_file() else read_text(device_path)
    base = without_owned_block(base)
    crlf = "\r\n" in base
    if crlf:
        base = base.replace("\r\n", "\n")
    block = "\n".join(MARKER_LINES) + "\n"
    out = base + block
    return out.replace("\n", "\r\n") if crlf else out


def copy_tree(src: Path, dst: Path, skip: str, check: bool) -> tuple:
    """Copy src/** over dst/**, file by file. Returns (changes:list, unchanged:int)."""
    changes, unchanged = [], 0
    for path in sorted(src.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(src).as_posix()
        if rel in skip:
            continue
        target = dst / rel
        data = path.read_bytes()
        if target.is_file():
            try:
                old = target.read_bytes()
            except OSError:
                old = None
            if old == data:
                unchanged += 1
                continue
            changes.append(("~", rel, len(data)))
        else:
            changes.append(("+", rel, len(data)))
        if not check:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
    return changes, unchanged


def apply_lafa_config(overlay: Path, device_config: Path, check: bool) -> tuple:
    """Make devices/lafa/configs/lafa.config = overlay lafa.config + the marker block."""
    overlay_path = overlay / LAFA_CONFIG
    device_path = device_config / "lafa.config"
    if device_path.is_file():
        current = read_text(device_path)
    else:
        current = None
    desired = desired_lafa_config(overlay_path, device_path)
    if current == desired:
        return ("=", "configs/lafa.config", len(desired.encode("utf-8", "surrogateescape")))
    if current is None:
        action = "+"
        what = "configs/lafa.config (created)"
    elif split_lafline(current) or MARK in current:
        action = "~"
        what = "configs/lafa.config (" + TOUCH_LINE + " already enabled)"
    else:
        action = "~"
        what = "configs/lafa.config (" + TOUCH_LINE + " added)"
    if not check:
        write_text(device_path, desired)
    return (action, what, len(desired.encode("utf-8", "surrogateescape")))


def main(argv) -> int:
    root = None
    check = False
    for arg in argv[1:]:
        if arg in ("--check", "-n"):
            check = True
        elif arg in ("-h", "--help"):
            print(USAGE)
            return 0
        elif arg.startswith("-"):
            print("patch-lafa-device: unknown option %r\n%s" % (arg, USAGE), file=sys.stderr)
            return 2
        elif root is None:
            root = arg
        else:
            print("patch-lafa-device: one REPO-ROOT only (got %r too)\n%s" % (arg, USAGE), file=sys.stderr)
            return 2
    root = Path(root or ".").resolve()

    overlay = root / "ci" / "conf" / "lafa"
    device = root / "hakios" / "devices" / "lafa"
    if not overlay.is_dir():
        return fail("%s is not the checkout root: no ci/conf/lafa/ there" % root)
    missing = [rel for rel in REQUIRED_OVERLAY if not (overlay / rel).is_file()]
    if missing:
        return fail("ci/conf/lafa/ is incomplete: missing " + ", ".join(missing) + " (MISS)")
    if not device.is_dir():
        return fail("%s is not a hakios clone yet: no devices/lafa/ (run after `git clone` and "
                    "`cp -r lafa hakios/devices/lafa`) (MISS)" % (root / "hakios"))

    print("patch-lafa-device: %s%s -> %s" % (root, " (--check, nothing written)" if check else "",
                                             device.relative_to(root)))
    changes = []
    unchanged = 0
    for overlay_sub, device_sub in TREES:
        src = overlay / overlay_sub
        if not src.is_dir():
            continue
        skip = {LAFA_CONFIG.split("/", 1)[1]} if overlay_sub == "configs" else set()
        tree_changes, tree_unchanged = copy_tree(src, device / device_sub, skip, check)
        changes += [(action, "%s/%s" % (overlay_sub, rel), size) for action, rel, size in tree_changes]
        unchanged += tree_unchanged

    config_dir = device / "configs"
    changes.append(apply_lafa_config(overlay, config_dir, check))

    for action, rel, size in changes:
        print("  %s %s%s" % (action, rel, "" if action == "=" else " (%d bytes)" % size))
    changed = sum(1 for action, _rel, _size in changes if action != "=")
    print("patch-lafa-device: %d file(s) %s, %d already in place; %s is %s lafa.config"
          % (changed, "would be written" if check else "written", unchanged, TOUCH_LINE,
             "planned for" if check else "in"))
    if check:
        print("patch-lafa-device: --check only; the next run without it does the copies above")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
