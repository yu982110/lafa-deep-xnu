#!/bin/bash
# HAKIOS-LAFA-MACOS-A: clean lafa-tree build on macOS with Apple toolchain and the real iig.
# Generated from .github/workflows/build-kernel-bare.yml: functional patches only, no probes.
set -euo pipefail
export GITHUB_WORKSPACE="${GITHUB_WORKSPACE:-$PWD}"
cd "$GITHUB_WORKSPACE"
# gpatch shim (Apple patch(1) does not take GNU --fuzz/--no-backup-if-mismatch)
mkdir -p .macos-bin
# IIG15: option B uses the preinstalled Xcode for clang/cctools and only Xcode 15's iig
if [ -n "${IIG15:-}" ] && [ -x "$IIG15" ]; then
  printf '#!/bin/sh\nfor a in "$@"; do [ "$a" = "iig" ] && { echo "%s"; exit 0; }; done\nexec /usr/bin/xcrun "$@"\n' "$IIG15" > .macos-bin/xcrun
  chmod +x .macos-bin/xcrun
  echo "iig15 wrapper: $IIG15"
fi
if command -v gpatch >/dev/null 2>&1; then ln -sfn "$(command -v gpatch)" .macos-bin/patch; fi
if command -v gsed >/dev/null 2>&1; then ln -sfn "$(command -v gsed)" .macos-bin/sed; fi
export PATH="$PWD/.macos-bin:$PATH"
export XNU_HOST_OS=Darwin
echo "=== tree state (must be the checked-out repo, no local experiment files) ==="
git status --porcelain | head -20 || true

echo "=== step 3: hakios source + lafa device package"
(
set -e
set -euo pipefail
# restore steps may have created hakios/ (cache paths live under it): clone aside, then merge
rm -rf /tmp/hakios-src
git clone --depth 1 --branch main https://github.com/oosexgang/hakios-xnu-kernel.git /tmp/hakios-src
mkdir -p hakios
cp -a /tmp/hakios-src/. hakios/
rm -rf /tmp/hakios-src
cp -r lafa hakios/devices/lafa
grep -q '^device lafa' hakios/devices/manifest.conf || \
  printf '\ndevice lafa\n\tpath        devices/lafa\n' >> hakios/devices/manifest.conf
cd hakios
python3 tools/hakios-device.py check lafa
) || { echo "step 3 FAILED"; exit 1; }

# HAKIOS-REAL-IIG: after the clone (which restores the fake iig) point the build at Xcode's own
# iig, and drop the fake pre-generated implementations; this is the upstream build's iig.
if REAL_IIG=$(xcrun --find iig 2>/dev/null) && [ -x "$REAL_IIG" ]; then
  HB=hakios/xnu-deps/host/bin
  mkdir -p "$HB"
  printf '#!/bin/bash\nexec "%s" "$@"\n' "$REAL_IIG" > "$HB/iig"
  chmod +x "$HB/iig"
  rm -f hakios/xnu-deps/iig-impl/*.iig.cpp
  echo "real iig: $REAL_IIG"
else
  echo "real iig: NOT FOUND (Xcode iig missing); the fake iig stays in place"
fi

echo "=== step 4: patch tree (strlcpy/strlcat, clang auto-var-init)"
(
set -e
python3 ci/patch-hostcompat.py hakios
) || { echo "step 4 FAILED"; exit 1; }

echo "=== step 5: configure"
(
set -e
cd hakios
make lafa_defconfig
make config
) || { echo "step 5 FAILED"; exit 1; }

echo "=== step 9: kernel tree (xnu/apply.sh)"
(
set -e
cd hakios
[ -f xnu-src/xnu-8796.121.2/makedefs/MakeInc.def ] || xnu/apply.sh
ls -d xnu-src/xnu-8796.121.2
) || { echo "step 9 FAILED"; exit 1; }

echo "=== step 10: host tools (xnu-deps/setup.sh)"
(
set -e
cd hakios
set +e
xnu-deps/setup.sh 2>&1 | tee /tmp/setup.log
rc=${PIPESTATUS[0]}
if [ $rc -ne 0 ]; then
  echo "::group::exporthdrs.log (tail)"
  tail -120 xnu-deps/exporthdrs.log 2>/dev/null || echo "(no exporthdrs.log)"
  echo "::endgroup::"
  echo "::group::setup.log (tail)"
  tail -60 /tmp/setup.log
  echo "::endgroup::"
fi
exit $rc
) || { echo "step 10 FAILED"; exit 1; }

# object cache is restored to RUNNER_TEMP (not under hakios/, which would defeat xnu/apply.sh)
if [ -n "${RUNNER_TEMP:-}" ] && [ -d "$RUNNER_TEMP/lafa-objcache" ]; then
  OSRC=$(find "$RUNNER_TEMP/lafa-objcache" -maxdepth 9 -type d -name BUILD 2>/dev/null | head -1)
  if [ -n "$OSRC" ]; then
    mkdir -p hakios/xnu-src/xnu-8796.121.2
    cp -a "$OSRC" hakios/xnu-src/xnu-8796.121.2/
    # cached files may be read-only; exporthdrs rewrites them and the header tree is regenerable
    chmod -R u+w hakios/xnu-src/xnu-8796.121.2/BUILD 2>/dev/null || true
    rm -rf hakios/xnu-src/xnu-8796.121.2/BUILD/obj/EXPORT_HDRS
    echo "object cache: merged $OSRC ($(du -sh hakios/xnu-src/xnu-8796.121.2/BUILD 2>/dev/null | cut -f1))"
  fi
fi

echo "=== step 11: patch kernel 4K pages"
(
set -e
python3 ci/patch-kernel-4k-pages.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 11 FAILED"; exit 1; }

echo "=== step 12: patch kernel pthread layout (match libpthread-514, 56 bytes)"
(
set +e
python3 ci/patch-kernel-pthread-layout.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 12 failed (non-fatal)"; }

echo "=== step 13: patch kernel SMP (all eight cores, Aff2 masks)"
(
set +e
python3 ci/patch-kernel-smp-aff2.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 13 failed (non-fatal)"; }

echo "=== step 14: patch kernel SweetCPU (IOCPU + PSCI CPU_ON, from the reference)"
(
set +e
python3 ci/patch-kernel-sweetcpu.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 14 failed (non-fatal)"; }

echo "=== step 15: patch kernel CPU entry (PSCI secondary entry in start.s)"
(
set +e
python3 ci/patch-kernel-cpu-entry.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 15 failed (non-fatal)"; }

echo "=== step 16: patch kernel SMP caches (clean what the secondary stub reads)"
(
set +e
python3 ci/patch-kernel-smp-caches.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 16 failed (non-fatal)"; }

echo "=== step 18: patch kernel native cs hash"
(
set -e
python3 ci/patch-kernel-native-cs-hash.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 18 FAILED"; exit 1; }

echo "=== step 19: patch kernel extent root for PANDORA (FUXI flag + guard)"
(
set +e
python3 ci/patch-kernel-lafa-extent-root.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 19 failed (non-fatal)"; }

echo "=== step 20: apply unixnu 4K patches"
(
set -e
cd hakios/xnu-src/xnu-8796.121.2
# GitHub runs steps with bash -e, and patch(1) exits non-zero when a hunk needed fuzz or
# an offset -- which is every hunk here. The patches still apply; the early exit was the
# whole failure.
set +e
# git apply is strict about the index and about context; these patches were made against
# a differently patched tree, so use patch(1) with fuzz, and keep going if one hunk is
# already there (--forward) or reversed (--reverse-safe is not a thing; -N does that).
for p in $GITHUB_WORKSPACE/ci/0028-sweet-ufs-root-device.patch \
         $GITHUB_WORKSPACE/ci/0030-sweet-ufs-writes.patch \
         $GITHUB_WORKSPACE/ci/0088-fuxi-extent-root.patch \
         $GITHUB_WORKSPACE/ci/0103-unixnu-native-4k-bootstrap-capacity.patch \
         $GITHUB_WORKSPACE/ci/0104-unixnu-native-4k-user-abi.patch \
         $GITHUB_WORKSPACE/ci/0105-unixnu-native-4k-signature-hash-cache.patch \
         $GITHUB_WORKSPACE/ci/0106-pandora-4k-build-fixes.patch \
         $GITHUB_WORKSPACE/ci/0107-pandora-ios-address-layout.patch \
         $GITHUB_WORKSPACE/ci/0120-pandora-ufs-driver-init.patch \
         $GITHUB_WORKSPACE/ci/0122-pandora-extent-table-16k-binary-search.patch \
         $GITHUB_WORKSPACE/ci/0127-pandora-cs-native4k-1mib-reads.patch ; do
  echo "== $(basename $p)"
  patch -p1 -N --fuzz=3 --no-backup-if-mismatch < "$p"
done
# No SweetAMFI built-in provider here: this tree has MiniMAC
# (xnu/files/bsd/kern/kern_minimac.c, AMFI+Sandbox stand-in) which already
# allows the exec signature check; the PANDORA SweetAMFI provider does not
# belong in this build.
echo "== patch leftovers"
find . -name '*.rej' -o -name '*.orig' | head -20
) || { echo "step 20 FAILED"; exit 1; }

echo "=== step 24: patch kernel native4k early"
(
set -e
python3 ci/patch-kernel-native4k-early.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 24 FAILED"; exit 1; }

echo "=== step 25: patch kernel shared cache config"
(
set -e
python3 ci/patch-kernel-sharedcache-config.py hakios
) || { echo "step 25 FAILED"; exit 1; }

echo "=== step 27: patch kernel cs skipbig"
(
set -e
python3 ci/patch-kernel-cs-skipbig.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 27 FAILED"; exit 1; }

echo "=== step 29: patch kernel ufsrw-all"
(
set -e
python3 ci/patch-kernel-ufsrw-all.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 29 FAILED"; exit 1; }

echo "=== step 31: patch kernel ufsrw-bounds"
(
set -e
python3 ci/patch-kernel-ufsrw-bounds.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 31 FAILED"; exit 1; }

echo "=== step 32: patch kernel darwin-min"
(
set -e
python3 ci/patch-kernel-darwin-min.py hakios
) || { echo "step 32 FAILED"; exit 1; }

echo "=== step 33: patch kernel ufsrw-force"
(
set -e
python3 ci/patch-kernel-ufsrw-force.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 33 FAILED"; exit 1; }

echo "=== step 34: patch kernel cs nocache"
(
set -e
python3 ci/patch-kernel-cs-nocache.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 34 FAILED"; exit 1; }

echo "=== step 35: patch kernel initwait"
(
set -e
python3 ci/patch-kernel-initwait.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 35 FAILED"; exit 1; }

echo "=== step 36: patch kernel framebuffer (the only patch in this build)"
(
set -e
python3 ci/patch-kernel-fb.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 36 FAILED"; exit 1; }

echo "=== step 37: patch kernel GIC redistributor stride"
(
set -e
python3 ci/patch-kernel-gicr.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 37 FAILED"; exit 1; }

echo "=== step 39: patch kernel skip debug-only inits"
(
set -e
python3 ci/patch-kernel-skip-debug-init.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 39 FAILED"; exit 1; }

echo "=== step 40: patch kernel keystore (AppleKeyStore registration)"
(
set +e
python3 ci/patch-kernel-keystore.py hakios/xnu-src/xnu-8796.121.2 2>&1 | tail -25
) || { echo "step 40 failed (non-fatal)"; }

echo "=== step 45: patch kernel cslog (signature logging for a named process)"
(
set +e
python3 ci/patch-kernel-cslog.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 45 failed (non-fatal)"; }

echo "=== step 46: patch kernel UFSHCI 4.0 acceptance (native UFS on this controller)"
(
set +e
python3 ci/patch-kernel-ufshc-ver4.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 46 failed (non-fatal)"; }

echo "=== step 47: patch kernel UFSHCI slot-0 proof (let native take the controller)"
(
set +e
python3 ci/patch-kernel-ufshc-noproof.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 47 failed (non-fatal)"; }

echo "=== step 48: patch kernel UFS cold start (power the controller + wake the HIBERN8 link)"
(
set -e
python3 ci/patch-kernel-ufs-coldstart.py hakios
) || { echo "step 48 FAILED"; exit 1; }

echo "=== step 49: patch kernel UFS extent root (PANDORA flash root through the extent table)"
(
set +e
python3 ci/patch-kernel-ufs-extent-root.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 49 failed (non-fatal)"; }

echo "=== step 50: patch kernel UFS data-volume window (start of the darwin partition)"
(
set +e
python3 ci/patch-kernel-ufs-writefirst.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 50 failed (non-fatal)"; }

echo "=== step 51: patch kernel data volume through the loader mailbox"
(
set +e
python3 ci/patch-kernel-data-mailbox.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 51 failed (non-fatal)"; }

echo "=== step 52: patch kernel ring persist (the kernel writes the log ring to hybridswap)"
(
set +e
python3 ci/patch-kernel-ringpersist.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 52 failed (non-fatal)"; }

echo "=== step 53: patch kernel native data volume (datavol_native=1: /dev/ufs_darwin_data without the loader)"
(
set +e
python3 ci/patch-kernel-native-datavol.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 53 failed (non-fatal)"; }

echo "=== step 54: patch kernel UFS native write (the one hybridswap ring window for ring_persist)"
(
set +e
python3 ci/patch-kernel-ufshc-write.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 54 failed (non-fatal)"; }

echo "=== step 57: patch kernel jetsam (no victim is not a panic)"
(
set +e
python3 ci/patch-kernel-jetsam.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 57 failed (non-fatal)"; }

echo "=== step 58: patch kernel proc_info zombie guard (PIDINFO about a dead child stops the machine)"
(
set +e
python3 ci/patch-kernel-procinfo-guard.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 58 failed (non-fatal)"; }

echo "=== step 64: patch kernel no core dumps (a crashed daemon must not cost the boot 10 s)"
(
set +e
python3 ci/patch-kernel-nocoredump.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 64 failed (non-fatal)"; }

echo "=== step 65: patch kernel hypervisor watchdog SET_TIME (PET alone does not move the deadline)"
(
set +e
python3 ci/patch-kernel-hv-wdt-settime.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 65 failed (non-fatal)"; }

echo "=== step 66: patch kernel skywalk nexus DEBUG assertions (seld panics the port)"
(
set +e
python3 ci/patch-kernel-nexus-noassert.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 66 failed (non-fatal)"; }

echo "=== step 68: patch kernel no DEBUG assertions (systemic: ASSERT compiled out)"
(
set +e
python3 ci/patch-kernel-noassert.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 68 failed (non-fatal)"; }

echo "=== step 69: patch kernel boot reset (reuse myron/UniXNU same-SoC Gunyah watchdog)"
(
set +e
python3 ci/patch-kernel-bootreset.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 69 failed (non-fatal)"; }

echo "=== step 70: patch kernel cs identity (synthesized signing identifier for MCM containers)"
(
set +e
python3 ci/patch-kernel-cs-identity.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 70 failed (non-fatal)"; }

echo "=== step 71: patch kernel 4k bootstrap tables (16-page pool + bound + invalidation)"
(
set +e
python3 ci/patch-kernel-4k-bootstrap.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 71 failed (non-fatal)"; }

echo "=== step 72: patch kernel idle (machine_idle -> plain wfi)"
(
set +e
python3 ci/patch-kernel-idle-wfi.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 72 failed (non-fatal)"; }

echo "=== step 74: patch kernel noserial (kprintf off the UART, which has nothing reading it)"
(
set -e
python3 ci/patch-kernel-noserial.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 74 FAILED"; exit 1; }

echo "=== step 75: patch kernel novideocon (kprintf keeps out of the video console's scroll)"
(
set -e
python3 ci/patch-kernel-novideocon.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 75 FAILED"; exit 1; }

echo "=== step 76: patch kernel km noout (user space console writes stop painting the panel)"
(
set -e
python3 ci/patch-kernel-kmnoout.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 76 FAILED"; exit 1; }

echo "=== step 77: patch kernel vcnoop (the video console draws nothing, so console writes return)"
(
set -e
python3 ci/patch-kernel-vcnoop.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 77 FAILED"; exit 1; }

echo "=== step 80: patch kernel spawn driver check (the condition, not the return form)"
(
set +e
python3 ci/patch-kernel-spawndriver.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 80 failed (non-fatal)"; }

echo "=== step 81: patch kernel spawn policy (allow DRIVER spawn type)"
(
set +e
python3 ci/patch-kernel-spawnpolicy.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 81 failed (non-fatal)"; }

echo "=== step 83: patch kernel persona spawn relax (no entitlement model)"
(
set +e
python3 ci/patch-kernel-persona-relax.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 83 failed (non-fatal)"; }

echo "=== step 85: patch kernel priv grant (root gets every privilege)"
(
set +e
python3 ci/patch-kernel-privgrant.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 85 failed (non-fatal)"; }

echo "=== step 86: patch kernel MiniMAC sandbox extensions (issue/consume answers, upstream 0329)"
(
set +e
python3 ci/patch-kernel-minimac-sandbox.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 86 failed (non-fatal)"; }

echo "=== step 87: patch kernel applog name filter (stderr redirect only for the named programs)"
(
set +e
python3 ci/patch-kernel-applog-filter.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 87 failed (non-fatal)"; }

echo "=== step 89: patch kernel file actions (name + ignore the inherit guard)"
(
set +e
python3 ci/patch-kernel-fileactions.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 89 failed (non-fatal)"; }

echo "=== step 90: patch kernel open ok (a failed PSFA_OPEN is not fatal)"
(
set +e
python3 ci/patch-kernel-openok.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 90 failed (non-fatal)"; }

echo "=== step 92: remove the GPU sources from the build before the display patch"
(
set -e
root=hakios/xnu-src/xnu-8796.121.2
sed -i '/hakios.gpu.cpp\|hakios.adreno\|hakios_gpu/d' "$root/iokit/conf/files" 2>/dev/null || true
sed -i '/hakios_adreno/s/^/# /' "$root/config/MASTER.hakios" 2>/dev/null || true
# the generated config uses CONFIG_HAKIOS_ADRENO (upper case); patch-display refuses while it is set
sed -i '/HAKIOS_ADRENO/s/^/# /' "$root/config/MASTER.hakios" 2>/dev/null || true
grep -n 'HAKIOS_ADRENO' "$root/config/MASTER.hakios" 2>/dev/null || true
echo 'GPU sources removed from the file list'
) || { echo "step 92 FAILED"; exit 1; }

echo "=== step 93: patch kernel display (Sweet IOSurface + IOMobileFramebuffer)"
(
set +e
python3 ci/patch-kernel-display.py hakios/xnu-src/xnu-8796.121.2 2>&1 | tail -25
) || { echo "step 93 failed (non-fatal)"; }

echo "=== step 94: patch kernel framebuffer present flush for GPU-written surfaces (data-a-live 0188)"
(
set -e
python3 ci/patch-kernel-fb-gpu-coherent.py hakios/xnu-src/xnu-8796.121.2 2>&1 | tail -5
) || { echo "step 94 FAILED"; exit 1; }

echo "=== step 95: patch kernel HID event services (SweetHID + IOHIDEvent, from the reference port)"
(
set +e
cd hakios/xnu-src/xnu-8796.121.2
patch -p1 --batch --forward < "$GITHUB_WORKSPACE/ci/0058-sweet-hid-event-services.patch"
) || { echo "step 95 failed (non-fatal)"; }

echo "=== step 96: patch kernel HID config (the two integration hunks the HID patch cannot apply)"
(
set +e
python3 ci/patch-kernel-hid-config.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 96 failed (non-fatal)"; }

echo "=== step 97: patch kernel DPU scanout"
(
set +e
python3 ci/patch-kernel-dpu.py hakios/xnu-src/xnu-8796.121.2 2>&1 | tail -25
) || { echo "step 97 failed (non-fatal)"; }

echo "=== step 98: patch kernel display start (the config table is not probed here, so start the services by hand)"
(
set +e
python3 ci/patch-kernel-display-start.py hakios/xnu-src/xnu-8796.121.2 2>&1 | tail -10
) || { echo "step 98 failed (non-fatal)"; }

echo "=== step 100: patch kernel HID start (IOResources provider, not the PE)"
(
set +e
python3 ci/patch-kernel-hid-start.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 100 failed (non-fatal)"; }

echo "=== step 103: patch kernel MiniIOSurface weak (the display build drops MiniIOSurface.cpp)"
(
set -e
python3 ci/patch-kernel-miniiosurface-weak.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 103 FAILED"; exit 1; }

echo "=== step 104: Adreno 840 bring-up (full pandora_gpu driver + SMMU + glue)"
(
set -e
python3 ci/patch-kernel-pandora-gpu-probe.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 104 FAILED"; exit 1; }

echo "=== step 105: patch kernel Adreno 840 user client (NativeAdreno ABI v1, what Turnip opens)"
(
set -e
python3 ci/patch-kernel-pandora-iokit.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 105 FAILED"; exit 1; }

echo "=== step 106: patch kernel hide rd=md0 from kern.bootargs (launchd environment)"
(
set -e
python3 ci/patch-kernel-hide-rd.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 106 FAILED"; exit 1; }

echo "=== step 107: patch kernel stop levels (spin before PE_init_iokit / EARLY_BOOT)"
(
set +e
python3 ci/patch-kernel-stop-level.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 107 failed (non-fatal)"; }

echo "=== step 108: patch kernel service switch (hakios_services=0 skips display/HID/GPU starts)"
(
set +e
python3 ci/patch-kernel-svc-off.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 108 failed (non-fatal)"; }

echo "=== step 111: patch kernel HFS RENAME_SWAP falls back to exchangedata"
(
set -e
python3 ci/patch-kernel-hfs-rename-swap.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 111 FAILED"; exit 1; }

echo "=== step 112: patch kernel hfs barrier + rename-swap without target (usermanagerd keybag)"
(
set +e
python3 ci/patch-kernel-hfs-barrier.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 112 failed (non-fatal)"; }

echo "=== step 113: patch kernel hfs caps (advertise RENAME_SWAP, barrier=fullfsync)"
(
set +e
python3 ci/patch-kernel-hfs-caps.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 113 failed (non-fatal)"; }

echo "=== step 114: patch kernel hfs swap2 (RENAME_SWAP fallback after compound rename)"
(
set +e
python3 ci/patch-kernel-hfs-swap2.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 114 failed (non-fatal)"; }

echo "=== step 116: patch kernel init nokill (PID 1 exec failure logs the error instead of SIGKILL)"
(
set +e
python3 ci/patch-kernel-init-nokill.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 116 failed (non-fatal)"; }

echo "=== step 117: patch kernel boot progress (the kernel paints its own stages and panic on the panel)"
(
set +e
python3 ci/patch-kernel-bootprogress.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 117 failed (non-fatal)"; }

echo "=== step 120: patch kernel spawn relax (boot arg hakios_spawn_relax -- skip spawn EPERM sites)"
(
set +e
python3 ci/patch-kernel-spawn-relax.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 120 failed (non-fatal)"; }

echo "=== step 121: patch kernel map_with_linking ENOSYS fallback (dyld mmap path)"
(
set -e
python3 ci/patch-kernel-mwl-enosys.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 121 FAILED"; exit 1; }

echo "=== step 123: patch kernel boot-progress hide after 20 s (AMOLED burn-in)"
(
set +e
python3 ci/patch-kernel-bp-hide.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 123 failed (non-fatal)"; }

echo "=== step 124: patch kernel csops platform binary (SpringBoardUI guard)"
(
set -e
python3 ci/patch-kernel-csplatform.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 124 FAILED"; exit 1; }

echo "=== step 125: patch kernel nodisp gate (hakios_nodisp boot arg -- no display fill/start/present at runtime)"
(
set +e
python3 ci/patch-kernel-nodisp-gate.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 125 failed (non-fatal)"; }

echo "=== step 128: csops entitlements served from the signature blob (no AMFI table)"
(
set +e
python3 ci/patch-kernel-csops-ent-serving.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 128 failed (non-fatal)"; }

echo "=== step 135: crash stop (upstream 0274) - a crash-looping daemon is not restarted"
(
set +e
python3 ci/patch-kernel-crashstop.py hakios/xnu-src/xnu-8796.121.2
) || { echo "step 135 failed (non-fatal)"; }


echo "=== build kernel (macOS: Apple clang + cctools + real iig via xcrun) ==="
cd "$GITHUB_WORKSPACE/hakios"
# exporthdrs installs the headers read-only; a cached BUILD makes the build's own copy fail
if [ -d xnu-src/xnu-8796.121.2/BUILD ]; then
  chmod -R u+w xnu-src/xnu-8796.121.2/BUILD 2>/dev/null || true
  rm -rf xnu-src/xnu-8796.121.2/BUILD/obj/EXPORT_HDRS
fi
make kernel JOBS=3 2>&1 | tee /tmp/lafa-macos-build.log
ls -l hakios-kernel
echo "A BUILD OK"
