#!/usr/bin/env python3
"""patch-kernel-nodisp-gate.py -- one runtime switch that keeps display code off the panel.

boot18/boot19 showed the BootProgress console up to "S6b root mounted" and then a black panel,
even with hakios_services=0.  The display patches cannot simply be removed from the build (the
patch chain depends on them: conf tables, GenericARMPE anchors, SweetFramebuffer.cpp itself), so
this patch keeps them all in the tree and switches their RUNTIME effect off with a boot argument:

    hakios_nodisp=1  ->  nothing on the display path paints, remaps, presents or disables:

  1. bsd_init.c -- the `lafa_fb_fill()` call inserted by ci/patch-kernel-fb.py (the full-screen
     fill that paints the blue screen boot11-boot19 showed) is skipped:
         HAKIOS-NODISP: lafa_fb_fill() skipped
  2. iokit/Kernel/GenericARMPE.cpp -- the `hakios_svc_on()` helper inserted by
     ci/patch-kernel-svc-off.py also returns 0, so the four by-hand starts do not run:
     sweet_surface_start / sweet_framebuffer_start / sweet_hid_start / pandora_adreno_start
     (this is on top of hakios_services=0, so it also covers call sites the service switch does
     not know about yet):
         HAKIOS-NODISP: by-hand display/HID/GPU starts gated
  3. iokit/Kernel/SweetFramebuffer.cpp -- AppleCLCD::start() returns false before it maps or
     publishes anything, and AppleCLCD::swap() returns at once.  That is where the whole
     display stack lives: the lazy map, the DPU probe/scanout calls from ci/patch-kernel-dpu.py,
     the present path, and PE_initialize_console(kPEDisableScreen) (the call that turns the
     panel's console off):
         HAKIOS-NODISP: AppleCLCD::start gated
         HAKIOS-NODISP: AppleCLCD::swap gated

  With hakios_nodisp absent (or 0) every one of these is the boot18/boot19 behaviour, unchanged.

Every gate prints its function name into the kernel log ring (printf / IOLog / loader_log_line),
so a boot that still blanks names the place that did it in the log.

Idempotent (HAKIOS-NODISP markers); exits 1 with MISS when an anchor is gone, so a drifted tree
stops the build instead of shipping a kernel whose gate silently does nothing.

    python3 ci/patch-kernel-nodisp-gate.py <xnu source tree>
"""
import pathlib
import sys

MARK = "HAKIOS-NODISP"

# ---- 1. bsd_init.c: the full-screen fill from ci/patch-kernel-fb.py --------------------------
FB_ANCHOR = ("\t\t/* HAKIOS-LAFA-FB: map and paint the panel before mountroot */\n"
             "\t\t{ lafa_fb_fill(); }\n")
FB_INSERT = """\
\t\t/* HAKIOS-LAFA-FB: map and paint the panel before mountroot */
\t\t/*
\t\t * HAKIOS-NODISP: hakios_nodisp=1 keeps every display writer out of the panel -- this
\t\t * one fill is what paints the screen boot11-boot19 showed before the text -- and lets
\t\t * BootProgress own the framebuffer.  Absent/0: unchanged.
\t\t */
\t\t{
\t\t\tuint32_t hakios_nodisp = 0;

\t\t\tif (PE_parse_boot_argn("hakios_nodisp", &hakios_nodisp, sizeof(hakios_nodisp)) &&
\t\t\t    hakios_nodisp != 0) {
\t\t\t\tprintf("HAKIOS-NODISP: lafa_fb_fill() skipped\\n");
\t\t\t} else {
\t\t\t\tlafa_fb_fill();
\t\t\t}
\t\t}
"""
FB_MARKER = "HAKIOS-NODISP: lafa_fb_fill() skipped"

# ---- 2. GenericARMPE.cpp: the service switch helper from ci/patch-kernel-svc-off.py ----------
PE_ANCHOR = """\
static int
hakios_svc_on(void)
{
\tuint32_t lafa_svc = 1;

\tPE_parse_boot_argn("hakios_services", &lafa_svc, sizeof(lafa_svc));
\treturn lafa_svc != 0;
}
"""
PE_INSERT = """\
static int
hakios_svc_on(void)
{
\tuint32_t lafa_svc = 1;
\tuint32_t lafa_nodisp = 0;

\tPE_parse_boot_argn("hakios_services", &lafa_svc, sizeof(lafa_svc));
\t/*
\t * HAKIOS-NODISP: hakios_nodisp=1 also skips the by-hand display/HID/GPU starts, whatever
\t * hakios_services says and whatever call sites this helper grows later.
\t */
\tif (lafa_svc == 0) {
\t\treturn 0;
\t}
\tif (PE_parse_boot_argn("hakios_nodisp", &lafa_nodisp, sizeof(lafa_nodisp)) &&
\t    lafa_nodisp != 0) {
\t\tIOLog("HAKIOS-NODISP: by-hand display/HID/GPU starts gated\\n");
\t\treturn 0;
\t}
\treturn 1;
}
"""
PE_MARKER = "HAKIOS-NODISP: by-hand display/HID/GPU starts gated"

# ---- 3. SweetFramebuffer.cpp: AppleCLCD::start() and AppleCLCD::swap() -----------------------
START_ANCHOR = """\
bool
AppleCLCD::start(IOService *provider)
{
        loader_log_line("HAKIOS-DISPLAY: AppleCLCD start\\n");
"""
START_INSERT = START_ANCHOR + """\
\t/* HAKIOS-NODISP: hakios_nodisp=1: this service does not even come into existence */
\t{
\t\tuint32_t hakios_nodisp = 0;

\t\tif (PE_parse_boot_argn("hakios_nodisp", &hakios_nodisp, sizeof(hakios_nodisp)) &&
\t\t    hakios_nodisp != 0) {
\t\t\tloader_log_line("HAKIOS-NODISP: AppleCLCD::start gated\\n");
\t\t\treturn false;
\t\t}
\t}
"""
START_MARKER = "HAKIOS-NODISP: AppleCLCD::start gated"

SWAP_ANCHOR = """\
void
AppleCLCD::swap(const uint8_t *rec)
{
        loader_log_line("HAKIOS-DISPLAY: swap\\n");
"""
SWAP_INSERT = SWAP_ANCHOR + """\
\t/*
\t * HAKIOS-NODISP: with hakios_nodisp=1 nothing is presented, cleared or console-paused:
\t * this is also where ci/patch-kernel-dpu.py's scanout calls and the
\t * PE_initialize_console(kPEDisableScreen) live.
\t */
\t{
\t\tuint32_t hakios_nodisp = 0;

\t\tif (PE_parse_boot_argn("hakios_nodisp", &hakios_nodisp, sizeof(hakios_nodisp)) &&
\t\t    hakios_nodisp != 0) {
\t\t\tloader_log_line("HAKIOS-NODISP: AppleCLCD::swap gated\\n");
\t\t\treturn;
\t\t}
\t}
"""
SWAP_MARKER = "HAKIOS-NODISP: AppleCLCD::swap gated"



# ---- 4. osfmk/console/video_console.c: initialize_screen(kPEDisableScreen/kPEReleaseScreen) ----
# The kernel's traditional "screen off" operations.  PE_initialize_console() calls this, and the
# video console calls it directly too (vcattach, kPEReleaseScreen); gating it here covers every
# caller there will ever be.
VC_ANCHOR = """\
void
initialize_screen(PE_Video * boot_vinfo, unsigned int op)
{
"""
VC_INSERT = VC_ANCHOR + """\
\t/*
\t * HAKIOS-NODISP: with hakios_nodisp=1 the two operations that take the panel away
\t * (kPEDisableScreen, kPEReleaseScreen) do nothing at all.
\t */
\t{
\t\tuint32_t hakios_nodisp = 0;

\t\tif ((op == kPEDisableScreen || op == kPEReleaseScreen) &&
\t\t    PE_parse_boot_argn("hakios_nodisp", &hakios_nodisp, sizeof(hakios_nodisp)) &&
\t\t    hakios_nodisp != 0) {
\t\t\tprintf("HAKIOS-NODISP: initialize_screen op %u gated\\n", op);
\t\t\treturn;
\t\t}
\t}
"""
VC_MARKER = "HAKIOS-NODISP: initialize_screen op"

# ---- 5. pexpert/arm/pe_init.c: PE_initialize_console() belt --------------------------------
PEIC_ANCHOR = """\
int
PE_initialize_console(PE_Video * info, int op)
{
\tstatic int last_console = -1;
"""
PEIC_INSERT = PEIC_ANCHOR + """\

\t/*
\t * HAKIOS-NODISP: a belt to the initialize_screen() gate above -- with hakios_nodisp=1 the
\t * two screen-off operations return before the console switch as well.
\t */
\t{
\t\tuint32_t hakios_nodisp = 0;

\t\tif ((op == kPEDisableScreen || op == kPEReleaseScreen) &&
\t\t    PE_parse_boot_argn("hakios_nodisp", &hakios_nodisp, sizeof(hakios_nodisp)) &&
\t\t    hakios_nodisp != 0) {
\t\t\tkprintf("HAKIOS-NODISP: PE_initialize_console op %d gated\\n", op);
\t\t\treturn 0;
\t\t}
\t}
"""
PEIC_MARKER = "HAKIOS-NODISP: PE_initialize_console op"

# ---- 6. bsd/kern/bsd_init.c: the device-init cluster and the BaseSystem-dmg search ----------
HELPER_ANCHOR = "extern void hakios_bp_printf(const char *format, ...);\n"
HELPER_INSERT = HELPER_ANCHOR + """\
/* HAKIOS-NODISP: one place to ask whether the display path is gated off for this boot */
static int
hakios_nodisp_requested(void)
{
\tuint32_t hakios_nodisp = 0;

\treturn PE_parse_boot_argn("hakios_nodisp", &hakios_nodisp, sizeof(hakios_nodisp)) &&
\t    hakios_nodisp != 0;
}
"""
HELPER_MARKER = "hakios_nodisp_requested(void)"

DEVS_ANCHOR = """\
\t\thakios_input_init();           /* /dev/hakios-touch */
\t\thakios_audio_init();           /* /dev/hakios-audio */
\t\thakios_virtio_blk_init();      /* /dev/rvblk0, a disk image of the host (QEMU) */
\t\thakios_sparse_init();          /* /dev/rsp0, part of an image too big to hold */
#if APFS
\t\t/* mounts and walks /dev/rvblk0 once userland has /private/var up */
\t\thakios_apfs_check_init();
#endif
"""
DEVS_INSERT = """\
\t\tif (hakios_nodisp_requested()) {
\t\t\t/*
\t\t\t * HAKIOS-NODISP: this is the phone's device-init cluster (input/touch, audio, the
\t\t\t * virtio block image, the sparse image, the APFS walk).  It comes after the loader
\t\t\t * page-less UFS early return, so leaving it out changes nothing the screen needs.
\t\t\t */
\t\t\tprintf("HAKIOS-NODISP: the DEVFS device-init cluster (input/audio/virtio_blk/sparse/apfs) gated\\n");
\t\t} else {
\t\thakios_input_init();           /* /dev/hakios-touch */
\t\thakios_audio_init();           /* /dev/hakios-audio */
\t\thakios_virtio_blk_init();      /* /dev/rvblk0, a disk image of the host (QEMU) */
\t\thakios_sparse_init();          /* /dev/rsp0, part of an image too big to hold */
#if APFS
\t\t/* mounts and walks /dev/rvblk0 once userland has /private/var up */
\t\thakios_apfs_check_init();
#endif
\t\t}
"""
DEVS_MARKER = "HAKIOS-NODISP: the DEVFS device-init cluster"

BSDIMG_ANCHOR = "\tif (bsdmgroot_bootable()) {\n"
BSDIMG_INSERT = """\
\tif (hakios_nodisp_requested()) {
\t\t/* HAKIOS-NODISP: the BaseSystem-dmg probe enumerates IOKit media; leave it out */
\t\tprintf("HAKIOS-NODISP: the BaseSystem-dmg search gated\\n");
\t} else if (bsdmgroot_bootable()) {
"""
BSDIMG_MARKER = "HAKIOS-NODISP: the BaseSystem-dmg search"


def apply_site(text, label, anchor, insert, marker, problems, applied):
    if marker in text:
        applied.append(label + " (already)")
        return text
    count = text.count(anchor)
    if count != 1:
        problems.append("%s: anchor found %d times (expected 1)" % (label, count))
        return text
    applied.append(label)
    return text.replace(anchor, insert, 1)


def main(root):
    root = pathlib.Path(root)
    bsd = root / "bsd/kern/bsd_init.c"
    pe = root / "iokit/Kernel/GenericARMPE.cpp"
    fb = root / "iokit/Kernel/SweetFramebuffer.cpp"
    for p in (bsd, pe, fb):
        if not p.is_file():
            print("patch-nodisp-gate: MISS %s" % p)
            return 1

    problems = []
    applied = []

    text = bsd.read_text(encoding="utf-8", errors="surrogateescape")
    text = apply_site(text, "bsd_init.c lafa_fb_fill()", FB_ANCHOR, FB_INSERT, FB_MARKER,
                      problems, applied)
    if not problems:
        bsd.write_text(text, encoding="utf-8", errors="surrogateescape")

    text = pe.read_text(encoding="utf-8", errors="surrogateescape")
    text = apply_site(text, "GenericARMPE.cpp hakios_svc_on()", PE_ANCHOR, PE_INSERT, PE_MARKER,
                      problems, applied)
    if not problems:
        pe.write_text(text, encoding="utf-8", errors="surrogateescape")

    text = fb.read_text(encoding="utf-8", errors="surrogateescape")
    text = apply_site(text, "SweetFramebuffer.cpp AppleCLCD::start()", START_ANCHOR, START_INSERT,
                      START_MARKER, problems, applied)
    text = apply_site(text, "SweetFramebuffer.cpp AppleCLCD::swap()", SWAP_ANCHOR, SWAP_INSERT,
                      SWAP_MARKER, problems, applied)
    if not problems:
        fb.write_text(text, encoding="utf-8", errors="surrogateescape")

    # ---- 4. video_console.c: initialize_screen() screen-off ops ------------------------------
    vc = root / "osfmk/console/video_console.c"
    if not vc.is_file():
        problems.append("%s not found" % vc)
    else:
        text = vc.read_text(encoding="utf-8", errors="surrogateescape")
        text = apply_site(text, "video_console.c initialize_screen()", VC_ANCHOR, VC_INSERT,
                          VC_MARKER, problems, applied)
        if not problems:
            vc.write_text(text, encoding="utf-8", errors="surrogateescape")

    # ---- 5. pexpert/arm/pe_init.c: PE_initialize_console() belt ------------------------------
    peic = root / "pexpert/arm/pe_init.c"
    if not peic.is_file():
        problems.append("%s not found" % peic)
    else:
        text = peic.read_text(encoding="utf-8", errors="surrogateescape")
        text = apply_site(text, "pe_init.c PE_initialize_console()", PEIC_ANCHOR, PEIC_INSERT,
                          PEIC_MARKER, problems, applied)
        if not problems:
            peic.write_text(text, encoding="utf-8", errors="surrogateescape")

    # ---- 6. bsd_init.c: helper + device-init cluster + BaseSystem-dmg search -----------------
    text = bsd.read_text(encoding="utf-8", errors="surrogateescape")
    text = apply_site(text, "bsd_init.c hakios_nodisp_requested()", HELPER_ANCHOR, HELPER_INSERT,
                      HELPER_MARKER, problems, applied)
    text = apply_site(text, "bsd_init.c DEVFS device-init cluster", DEVS_ANCHOR, DEVS_INSERT,
                      DEVS_MARKER, problems, applied)
    text = apply_site(text, "bsd_init.c BaseSystem-dmg search", BSDIMG_ANCHOR, BSDIMG_INSERT,
                      BSDIMG_MARKER, problems, applied)
    if not problems:
        bsd.write_text(text, encoding="utf-8", errors="surrogateescape")

    if problems:
        print("patch-nodisp-gate: MISS: " + "; ".join(problems))
        return 1

    btext = bsd.read_text(encoding="utf-8", errors="surrogateescape")
    ptext = pe.read_text(encoding="utf-8", errors="surrogateescape")
    ftext = fb.read_text(encoding="utf-8", errors="surrogateescape")
    vctext = (root / "osfmk/console/video_console.c").read_text(
        encoding="utf-8", errors="surrogateescape")
    pectext = (root / "pexpert/arm/pe_init.c").read_text(
        encoding="utf-8", errors="surrogateescape")
    checks = [
        ("bsd_init.c gate", FB_MARKER in btext and 'PE_parse_boot_argn("hakios_nodisp"' in btext),
        ("GenericARMPE gate", PE_MARKER in ptext and 'PE_parse_boot_argn("hakios_nodisp"' in ptext),
        ("AppleCLCD::start signature kept",
         "bool\nAppleCLCD::start(IOService *provider)\n{\n" in ftext),
        ("AppleCLCD::swap signature kept",
         "void\nAppleCLCD::swap(const uint8_t *rec)\n{\n" in ftext),
        ("AppleCLCD::start gate", START_MARKER in ftext),
        ("AppleCLCD::swap gate", SWAP_MARKER in ftext),
        ("initialize_screen gate", VC_MARKER in vctext),
        ("PE_initialize_console gate", PEIC_MARKER in pectext),
        ("bsd_init.c nodisp helper", HELPER_MARKER in btext),
        ("DEVFS device-init gate", DEVS_MARKER in btext),
        ("BaseSystem-dmg gate", BSDIMG_MARKER in btext),
        ("the boot-arg name", MARK in btext and MARK in ptext and MARK in ftext),
    ]
    failed = [label for label, ok in checks if not ok]
    if failed:
        print("patch-nodisp-gate: MISS: " + "; ".join(failed))
        return 1

    print("patch-nodisp-gate: %d site(s): %s" % (len(applied), ", ".join(applied)))
    print("patch-nodisp-gate: hakios_nodisp=1 skips lafa_fb_fill(), the four by-hand starts, "
          "AppleCLCD::start()/swap(), initialize_screen(kPEDisableScreen/kPEReleaseScreen), "
          "PE_initialize_console() for the same two ops, the DEVFS device-init cluster and "
          "the BaseSystem-dmg search; default (absent) is unchanged")
    print("patch-nodisp-gate: each gate prints its function name into the log ring")
    return 0


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        raise SystemExit(2)
    raise SystemExit(main(sys.argv[1]))
