#!/usr/bin/env python3
"""Do not SIGKILL initproc when an exec fails; return the error to PID 1 instead.

Why: psignal_internal() panics on an unexpected SIGKILL of initproc, so every failed exec of
PID 1 -- a bad Mach-O, a signature or policy refusal, a "too late" failure after the image was
loaded -- kills the machine instead of the exec.  On this port the init program is the one that
picks what runs (it walks a list of candidates), so the machine resetting on the first rejected
candidate is exactly what a computer-free bring-up cannot afford: the rejection is what init
should be told.

kern_exec.c has three places that turn a failed exec into SIGKILL for the process doing (or
producing) the exec.  All are guarded on PID 1 only; every other process keeps the ordinary
code-signing kill:

    badtoolate:         exec_mach_imgact()   load_machfile() failed (LOAD_BADMACHO etc.) or a
                                             later failure before the image is handed over; the
                                             kill is on current_proc() -- PID 1 for an execve()
    posix_spawn()       the spawn attributes were bad and the child was already created
    process_signature() a signature/policy check refused the image

For initproc the patch logs one line into the kernel log *and* into the loader's durable ring
(loader_log_line, see ci/patch-kernel-livelog-probe.py) and returns the error:

    HAKIOS-INITNOKILL: exec failed error=<errno> reason_ns=<ns> reason_code=0x<code> not killing init [<site>]

badtoolate normally pretends success ("we can't stop this system call at this point"); for
initproc the error is kept and the call returns it, so init's execve() sees ENOEXEC/EACCES/etc.
-- which is the point of the patch.  The signature sites run after the point of no return (the
new image is already installed), so there the log line matters more than what init does next.

The badtoolate site is entered through a single `goto badtoolate;` and sits inside
`if (!spawn) { ... } else { os_reason_free(...); }`; the guard is inserted right after
`if (!spawn) {` and jumps to done: with the error preserved (the ordinary path overwrites it
with 0, which for init would make a failed execve() look successful).

Idempotent (MARK).  Exits 1 and prints MISS when an anchor is gone, so a drifted tree stops the
build loudly instead of shipping a kernel without the guard.

    python3 ci/patch-kernel-init-nokill.py <xnu source dir>
"""
import pathlib
import sys

MARK = "HAKIOS-INITNOKILL"

HELPER_ANCHOR = "static int\nexec_mach_imgact(struct image_params *imgp)\n{\n"

HELPER = """/*
 * HAKIOS-INITNOKILL: initproc must never be SIGKILLed because an exec failed.
 *
 * psignal_internal() panics on an unexpected SIGKILL of initproc (see kern_sig.c), so the
 * kernel resets the machine instead of telling init that the image was refused.  On a boot
 * with no computer attached that loses the only diagnosis there is, and init cannot try the
 * next candidate.  Log the failure -- to the loader's durable ring as well as kprintf -- and
 * let the caller return the errno to init.  Every other process keeps the ordinary kill.
 *
 * See ci/patch-kernel-init-nokill.py.
 */
static boolean_t
hakios_init_nokill_wanted(proc_t p)
{
\treturn (p != NULL) && (p->p_pid == 1);
}

static void
hakios_init_nokill_report(int error, os_reason_t reason, const char *where)
{
\tchar lafa_line[220];
\textern void loader_log_line(const char *line);   /* HAKIOS-LAFA-LIVEPROBE */

\tif (reason != OS_REASON_NULL) {
\t\tsnprintf(lafa_line, sizeof(lafa_line),
\t\t    "HAKIOS-INITNOKILL: exec failed error=%d reason_ns=%u reason_code=0x%llx"
\t\t    " not killing init [%s]\\n",
\t\t    error, (unsigned int)reason->osr_namespace,
\t\t    (unsigned long long)reason->osr_code, where);
\t} else {
\t\tsnprintf(lafa_line, sizeof(lafa_line),
\t\t    "HAKIOS-INITNOKILL: exec failed error=%d not killing init [%s]\\n",
\t\t    error, where);
\t}
\tprintf("%s", lafa_line);
\tloader_log_line(lafa_line);
}

"""

# ---- exec_mach_imgact(): badtoolate ---------------------------------------
# The whole block is left alone: the guard goes in right after `if (!spawn) {`, which is the
# first line of the site and the only line the dump below shows inside the `if`.
BADTOOLATE_OLD = """badtoolate:
\t/* Don't allow child process to execute any instructions */
\tif (!spawn) {
"""

BADTOOLATE_NEW = BADTOOLATE_OLD + """\t\t/*
\t\t * HAKIOS-INITNOKILL: a failed exec must not kill initproc (kern_sig.c panics on an
\t\t * unexpected SIGKILL of PID 1, and then the errno that says why the image was
\t\t * refused is gone with the machine).  Log it and return the error instead; done:
\t\t * is past the "pretend we succeeded" store below.
\t\t */
\t\tif (hakios_init_nokill_wanted(current_proc())) {
\t\t\tif (error == 0) {
\t\t\t\terror = EACCES;
\t\t\t}
\t\t\thakios_init_nokill_report(error, exec_failure_reason, "badtoolate");
\t\t\tos_reason_free(exec_failure_reason);
\t\t\texec_failure_reason = OS_REASON_NULL;
\t\t\tgoto done;
\t\t}
"""

# ---- posix_spawn(): the child was created, then the spawn attributes failed
SPAWN_OLD = """\tif (exec_failure_reason && !spawn_no_exec) {
\t\tpsignal_with_reason(p, SIGKILL, exec_failure_reason);
\t\texec_failure_reason = NULL;
\t}
"""

SPAWN_NEW = """\tif (exec_failure_reason && !spawn_no_exec) {
\t\t/* HAKIOS-INITNOKILL: initproc is never killed for a failed exec; see above. */
\t\tif (hakios_init_nokill_wanted(p)) {
\t\t\thakios_init_nokill_report(error, exec_failure_reason, "posix_spawn");
\t\t\tos_reason_free(exec_failure_reason);
\t\t} else {
\t\t\tpsignal_with_reason(p, SIGKILL, exec_failure_reason);
\t\t}
\t\texec_failure_reason = NULL;
\t}
"""

# ---- process_signature(): the signature/policy check refused the image ----
SIGNATURE_OLD = """\t} else {
\t\tif (!unexpected_failure) {
\t\t\tproc_csflags_set(p, CS_KILLED);
\t\t}
\t\t/* make very sure execution fails */
\t\tif (vfexec || spawn) {
\t\t\tassert(signature_failure_reason != OS_REASON_NULL);
\t\t\tpsignal_vfork_with_reason(p, proc_task(p), imgp->ip_new_thread,
\t\t\t    SIGKILL, signature_failure_reason);
\t\t\tsignature_failure_reason = OS_REASON_NULL;
\t\t\terror = 0;
\t\t} else {
\t\t\tassert(signature_failure_reason != OS_REASON_NULL);
\t\t\tpsignal_with_reason(p, SIGKILL, signature_failure_reason);
\t\t\tsignature_failure_reason = OS_REASON_NULL;
\t\t}
\t}
"""

SIGNATURE_NEW = """\t} else {
\t\t/* HAKIOS-INITNOKILL: initproc is never killed for a failed exec; see above. */
\t\tboolean_t hakios_init = hakios_init_nokill_wanted(p);

\t\tif (!unexpected_failure && !hakios_init) {
\t\t\tproc_csflags_set(p, CS_KILLED);
\t\t}
\t\t/* make very sure execution fails */
\t\tif (vfexec || spawn) {
\t\t\tassert(signature_failure_reason != OS_REASON_NULL);
\t\t\tif (hakios_init) {
\t\t\t\thakios_init_nokill_report(error, signature_failure_reason, "process_signature");
\t\t\t\tos_reason_free(signature_failure_reason);
\t\t\t} else {
\t\t\t\tpsignal_vfork_with_reason(p, proc_task(p), imgp->ip_new_thread,
\t\t\t\t    SIGKILL, signature_failure_reason);
\t\t\t\terror = 0;
\t\t\t}
\t\t\tsignature_failure_reason = OS_REASON_NULL;
\t\t} else {
\t\t\tassert(signature_failure_reason != OS_REASON_NULL);
\t\t\tif (hakios_init) {
\t\t\t\thakios_init_nokill_report(error, signature_failure_reason, "process_signature");
\t\t\t\tos_reason_free(signature_failure_reason);
\t\t\t} else {
\t\t\t\tpsignal_with_reason(p, SIGKILL, signature_failure_reason);
\t\t\t}
\t\t\tsignature_failure_reason = OS_REASON_NULL;
\t\t}
\t}
"""


def main(root):
    f = pathlib.Path(root) / "bsd/kern/kern_exec.c"
    if not f.exists():
        print("patch-initnokill: MISS bsd/kern/kern_exec.c in %s" % root)
        return 1
    text = f.read_text(errors="surrogateescape")
    if MARK in text:
        print("patch-initnokill: already applied")
        return 0

    problems = 0

    if text.count(HELPER_ANCHOR) != 1:
        print("patch-initnokill: MISS helper anchor (exec_mach_imgact definition, found %d)"
              % text.count(HELPER_ANCHOR))
        problems += 1
    else:
        text = text.replace(HELPER_ANCHOR, HELPER + HELPER_ANCHOR, 1)

    for name, old, new in (
            ("badtoolate", BADTOOLATE_OLD, BADTOOLATE_NEW),
            ("posix_spawn", SPAWN_OLD, SPAWN_NEW),
            ("process_signature", SIGNATURE_OLD, SIGNATURE_NEW)):
        if text.count(old) != 1:
            print("patch-initnokill: MISS %s site (found %d)" % (name, text.count(old)))
            problems += 1
            continue
        text = text.replace(old, new, 1)

    if problems:
        print("patch-initnokill: %d site(s) missing; kernel left untouched" % problems)
        return 1

    f.write_text(text, errors="surrogateescape")
    print("patch-initnokill: initproc exec failures now log and return the error "
          "(badtoolate + posix_spawn + process_signature)")
    return 0


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        raise SystemExit(2)
    raise SystemExit(main(sys.argv[1]))
