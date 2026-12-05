#!/usr/bin/env python3
"""HAKIOS-USERLAND-PREFS: the data-volume preferences a boot needs before any daemon runs.

Taken from the K90 Pro Max / data-a-live (myron) and ios-fuxi (sweet-root-tweaks.py) bring-up,
which run iOS 16 with these keys baked into /private/var:

  com.apple.migration                   LastSystemVersion: DataMigration otherwise runs for an
                                        hour on every boot
  com.apple.springboard                 BKNoWatchdogs: one slow CPU path no longer lets the
                                        scene-create watchdog kill SpringBoard;
                                        no cloud-configuration UI
  com.apple.purplebuddy                 setup already done (SetupDone, SetupFinishedAllSteps,
                                        SetupVersion 11, daemonizeNeedsToRun false) and every
                                        mini-buddy off, so SpringBoard is the first UI shown
  com.apple.purplebuddy.notbackedup     the mini-buddy flags
  com.apple.managedconfiguration.notbackedup
                                        no lockdown cloud configuration

They are written into the payload's varseed/ tree, and patch-init-varseed.py copies them onto the
data volume right after the skeleton directories, before launchd, so a fresh data volume boots
into SpringBoard instead of into Setup.

    python3 ci/patch-userland-varseed-prefs.py <userland dir>
"""
import pathlib
import plistlib
import sys

BUILD = "20F66"          # what sysimage/ holds: iOS 16.5, iPhone X
MOBILE, STAFF = 501, 501

PREFS = {
    "com.apple.migration": {
        "LastSystemVersion": BUILD,
        "DMUserDataDisposition": {"SyntheticDidUpgrade": False, "buildVersion": BUILD},
    },
    "com.apple.springboard": {
        "BKNoWatchdogs": True,
        "FBLaunchWatchdogExceptions": {"com.apple.purplebuddy": 100.0},
        "MCForceShowCloudConfigurationUI": False,
    },
    "com.apple.purplebuddy": {
        "SetupDone": True,
        "SetupFinishedAllSteps": True,
        "SetupVersion": 11,
        "daemonizeNeedsToRun": False,
    },
    "com.apple.purplebuddy.notbackedup": {
        k: False
        for k in (
            "ShouldRunDiagnosticsMiniBuddy",
            "ShouldRunHSA2MiniBuddy",
            "ShouldRunKeychainSyncMiniBuddy",
            "ShouldRunMesaMiniBuddy",
            "ShouldRunPaymentMiniBuddy",
            "ShouldRunStandardMiniBuddy",
            "SilentICDPUpgrade",
        )
    },
    "com.apple.managedconfiguration.notbackedup": {
        "LockdownActivationIndicatesCloudConfigurationAvailable": False,
    },
}


def main() -> int:
    root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "hakios/userland")
    dst_dir = root / "root" / "varseed" / "mobile" / "Library" / "Preferences"
    dst_dir.mkdir(parents=True, exist_ok=True)
    for name, values in PREFS.items():
        p = dst_dir / (name + ".plist")
        p.write_bytes(plistlib.dumps(values, fmt=plistlib.FMT_BINARY))
        print(f"patch-userland-prefs: {p.relative_to(root)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
