#!/usr/bin/env python3
"""HAKIOS-USERLAND-JOBS: make the launchd job table a boot of this port can use.

What the K90 Pro Max (data-a-live/myron, ios-fuxi sweet-root-tweaks.py) does to the stock job
set, and this does the same to ours, in the one place launchd actually reads:

  1. the cache /System/Library/xpc/launchd.plist (bound from /redwood/xpc/launchd.plist) carries
     every job's plist verbatim -- including the feature-flag dictionaries inside
     ProgramArguments and Disabled.  launchd does not resolve them, so:
        - every ProgramArguments list is flattened to plain strings, taking the #Else branch
          (the feature flag is not enabled on this port);
        - every Disabled dictionary becomes false;
  2. containermanagerd and containermanagerd.system are enabled and their stderr goes to the
     console, because they are what names the clients of the system group containers;
  3. CommCenter jobs are disabled: no baseband, they crash-loop and CoreTelephony makes Setup
     block on them.

Idempotent.

    python3 ci/patch-userland-jobs-cache.py <userland dir>
"""
import pathlib
import plistlib
import sys

MARK = "HAKIOS-USERLAND-JOBS"


def flatten(args):
    out = []
    for a in args:
        if isinstance(a, str):
            out.append(a)
        elif isinstance(a, dict):
            pick = a.get("#Else") if "#IfFeatureFlagEnabled" in a else a.get("#Then")
            if isinstance(pick, str):
                out.append(pick)
    return out


def patch_daemon_plists(root: pathlib.Path) -> int:
    n = 0
    for p in sorted((root / "root" / "LaunchDaemons").glob("*.plist")):
        try:
            d = plistlib.loads(p.read_bytes())
        except Exception:
            continue
        if not isinstance(d, dict):
            continue
        changed = False
        if isinstance(d.get("ProgramArguments"), list):
            flat = flatten(d["ProgramArguments"])
            if flat != d["ProgramArguments"]:
                d["ProgramArguments"] = flat
                changed = True
        if isinstance(d.get("Disabled"), dict):
            d["Disabled"] = False
            changed = True
        if "containermanagerd" in p.name:
            d["Disabled"] = False
            d["StandardErrorPath"] = "/dev/console"
            d["StandardOutPath"] = "/dev/console"
            env = d.get("EnvironmentVariables") or {}
            env["OS_ACTIVITY_DT_MODE"] = "YES"
            d["EnvironmentVariables"] = env
            changed = True
        if "CommCenter" in p.name:
            d["Disabled"] = True
            changed = True
        if changed:
            p.write_bytes(plistlib.dumps(d, fmt=plistlib.FMT_BINARY))
            n += 1
    return n


def patch_cache(root: pathlib.Path) -> int:
    p = root / "root" / "xpc" / "launchd.plist"
    if not p.exists():
        print(f"patch-userland-jobs: no cache at {p}; job plists only")
        return 0
    d = plistlib.loads(p.read_bytes())
    jobs = d.get("LaunchDaemons") or {}
    n = 0
    for label, job in jobs.items():
        if not isinstance(job, dict):
            continue
        changed = False
        if isinstance(job.get("ProgramArguments"), list):
            flat = flatten(job["ProgramArguments"])
            if flat != job["ProgramArguments"]:
                job["ProgramArguments"] = flat
                changed = True
        if isinstance(job.get("Disabled"), dict):
            job["Disabled"] = False
            changed = True
        if "containermanagerd" in label:
            job["Disabled"] = False
            job["StandardErrorPath"] = "/dev/console"
            job["StandardOutPath"] = "/dev/console"
            env = job.get("EnvironmentVariables") or {}
            env["OS_ACTIVITY_DT_MODE"] = "YES"
            job["EnvironmentVariables"] = env
            changed = True
        if "CommCenter" in label:
            job["Disabled"] = True
            changed = True
        if changed:
            n += 1
    p.write_bytes(plistlib.dumps(d, fmt=plistlib.FMT_BINARY))
    return n


def main() -> int:
    root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "hakios/userland")
    daemons = patch_daemon_plists(root)
    cache = patch_cache(root)
    print(f"patch-userland-jobs: {daemons} job plists, {cache} cache entries adjusted ({MARK})")
    return 0 if cache >= 0 else 1


if __name__ == "__main__":
    sys.exit(main())
