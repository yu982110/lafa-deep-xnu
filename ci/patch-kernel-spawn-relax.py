#!/usr/bin/env python3
"""HAKIOS-LAFA-SPAWN-RELAX: the posix_spawn policy refusals, skippable with a boot argument.

The story so far
----------------
launchd's jobs died in posix_spawn with EPERM.  The probes found that the DRIVER spawn
attribute check was the visible one (ci/patch-kernel-execprobe.py, "EPERM site1"), and
ci/patch-kernel-spawndriver.py made that one condition never deny (the entitlement is not
visible through this tree's miniamfi and nothing is AMFI-enforced here).  That patch is a
hard-coded bypass: there is no way to have the check enforced again without editing the
patch, and it says nothing about the other refusals on the same path.

This patch makes the refusals a boot-argument decision instead:

    TUNABLE(uint32_t, hakios_spawn_relax, "hakios_spawn_relax", 0)

    hakios_spawn_relax=0 (or absent: the default)  the stock refusals stay exactly as they
                                                   are -- nothing changes.
    hakios_spawn_relax=1                           every EPERM exit of the spawn policy
                                                   path is skipped, and one line says so:

        HAKIOS-SPAWN-RELAX: enabled

The exits it covers, all in bsd/kern/kern_exec.c of the current tree (xnu-8796.121.2 +
xnu/hakios.patch at main, as of 2026-11-27):

  1. exec_validate_spawnattr_policy(): every `return EPERM;` in the function body -- today
     exactly one, the POSIX_SPAWN_PROC_TYPE_DRIVER entitlement check:
         if (!IOCurrentTaskHasEntitlement(POSIX_SPAWN_ENTITLEMENT_DRIVER)) return EPERM;
     The guard is per return site, not an early `return 0`, because:
       - with the switch off the function behaves as it did before (a false entitlement
         query still refuses);
       - the probe and numbering lines the other patches put in front of the check still
         print, so a boot with and without the switch can be compared;
       - if a future tree adds another `return EPERM;` here, this patch gates it too (the
         function is walked to its closing brace) instead of silently passing it.
     (ci/patch-kernel-spawndriver.py already short-circuits this one condition with
     `if (0 && ...)`; keeping the gate here costs nothing and means this patch alone is a
     complete answer to "exec_validate_spawnattr_policy must not deny" if that one is ever
     removed.  It also preserves the plain `return EPERM;` line, so
     ci/patch-kernel-spawn-ret.py still numbers the branch when it runs after this patch.)

  2. posix_spawn(): the posix-credential refusals -- POSIX_SPAWN_POSIX_CRED_* may only be
     asked for by root:
         if (!kauth_cred_issuser(kauth_cred_get())) { error = EPERM; goto bad; }
     With the switch on, the request is honoured (spawn_posix_cred_adopt() applies the
     uid/gid/groups the caller asked for).  This is a real privilege relaxation; it is
     needed only for a caller that was refused here, and it is off unless asked for.

  3. posix_spawn(): the coalition-spawn entitlement check -- only a task in a privileged
     coalition, or one carrying COALITION_SPAWN_ENTITLEMENT, may spawn into another
     coalition:
         if (!task_is_in_privileged_coalition(...) && !IOTaskHasEntitlement(...)) {
             ... error = EPERM; goto bad;
         }
     With the switch on the condition is not taken, so the coalition is still looked up and
     adopted (a coalition id that does not exist still fails with ESRCH -- this patch only
     removes the entitlement refusal, it does not invent a coalition).

Not covered here, on purpose
----------------------------
- The persona-management refusal of older trees is gone from current xnu/hakios.patch
  (spawn_validate_persona() no longer checks PERSONA_MGMT_ENTITLEMENT), and
  ci/patch-kernel-persona-relax.py is the patch for trees that still have it.
- The PSFA_INHERIT file-action guard is already bypassed unconditionally by
  ci/patch-kernel-fileactions.py; changing that to a switch would make today's builds
  stricter, not looser.
- Anything outside bsd/kern/kern_exec.c (MACF/AMFI hooks, load_machfile, code-signing
  policy) is not a spawnattr policy check and is not touched: if a spawn still fails with
  the switch on, ci/patch-kernel-spawn-diag.py prints the final errno and the caller.

Ordering
--------
Idempotent (a second run says "already applied" and exits 0), like the other ci patches;
a missing/ambiguous anchor prints MISS and exits 1 without writing.

Run it after ci/patch-kernel-execprobe.py (the probe lines sit in front of two of the
anchors), after ci/patch-kernel-spawndriver.py (it edits the same DRIVER condition), and
before ci/patch-kernel-posixspawn-audit.py (which numbers the `goto bad;` exits: this patch
adds no new ones).  Before or after ci/patch-kernel-spawn-ret.py both work: that one only
looks for a `return EPERM;` line, which the gate keeps.

    python3 ci/patch-kernel-spawn-relax.py <xnu tree>

Enabling it (host side, no rebuild of the kernel needed for the choice):
    XL_CMDLINE="-v ... hakios_spawn_relax=1"
(next to the other arguments the host passes in its payload command line, e.g.
ufs_native=1, ufs_coldstart=1; the loader hands the command line to the kernel as its
boot arguments, the same way systrace=1 and applog=1 arrive).
"""
import pathlib
import re
import sys

MARK = "HAKIOS-LAFA-SPAWN-RELAX"

FUNC = re.compile(r"exec_validate_spawnattr_policy\s*\([^)]*\)\s*\n\{\n", re.S)

# the comment block in front of the function: where the tunable and its helper go
HELPER_ANCHOR = "/*\n * exec_validate_spawnattr_policy\n"

HELPER = (
    "/*\n"
    " * " + MARK + " (ci/patch-kernel-spawn-relax.py): the kernel has no entitlement model\n"
    " * (miniamfi answers every entitlement query), so each policy refusal on the spawn path is\n"
    " * a refusal nobody can pass.  The boot argument makes them skippable: 0 (the default) is\n"
    " * the stock behaviour, 1 treats the entitlement as granted.  Say once, on the console,\n"
    " * which way the boot is configured.\n"
    " */\n"
    "static TUNABLE(uint32_t, hakios_spawn_relax, \"hakios_spawn_relax\", 0);\n"
    "\n"
    "static bool\n"
    "hakios_spawn_relax_active(void)\n"
    "{\n"
    "\textern void loader_log_line(const char *line);   /* the rest of the file calls it unprototyped */\n"
    "\tstatic bool announced = false;\n"
    "\n"
    "\tif (hakios_spawn_relax == 0) {\n"
    "\t\treturn false;\n"
    "\t}\n"
    "\tif (!announced) {\n"
    "\t\tannounced = true;\n"
    "\t\tloader_log_line(\"HAKIOS-SPAWN-RELAX: enabled\\n\");\n"
    "\t}\n"
    "\treturn true;\n"
    "}\n"
    "\n"
)

# posix_spawn(): the posix_cred_info check.  The condition gets the switch in front of it; the
# error path stays line for line, so the numbered audit still counts the same exits.
SITE3_FROM = (
    "\t\t\tif (!kauth_cred_issuser(kauth_cred_get())) {\n"
    "\t\t\t\terror = EPERM;\n"
)
SITE3_TO = (
    "\t\t\t/* " + MARK + ": only root may ask for posix_cred_info; with the switch on, the\n"
    "\t\t\t * request is honoured (spawn_posix_cred_adopt() applies it). */\n"
    "\t\t\tif (!hakios_spawn_relax_active() &&\n"
    "\t\t\t    !kauth_cred_issuser(kauth_cred_get())) {\n"
    "\t\t\t\terror = EPERM;\n"
)

# posix_spawn(): the coalition-spawn entitlement check.  Same treatment: the condition is
# ANDed with the switch, the dbg line and the EPERM exit keep their place.
SITE4_FROM = (
    "\t\t\t\tif (!task_is_in_privileged_coalition(proc_task(p), i) &&\n"
    "\t\t\t\t    !IOTaskHasEntitlement(proc_task(p), COALITION_SPAWN_ENTITLEMENT)) {\n"
)
SITE4_TO = (
    "\t\t\t\t/* " + MARK + ": an unentitled task may spawn into another coalition when the\n"
    "\t\t\t\t * boot argument says so; the coalition itself still has to exist. */\n"
    "\t\t\t\tif (!hakios_spawn_relax_active() &&\n"
    "\t\t\t\t    !task_is_in_privileged_coalition(proc_task(p), i) &&\n"
    "\t\t\t\t    !IOTaskHasEntitlement(proc_task(p), COALITION_SPAWN_ENTITLEMENT)) {\n"
)

# a statement of its own at the top of posix_spawn(): the announcement happens at the first
# spawn of the boot whether or not anything is refused, and the helper logs only once.
ANNOUNCE_ANCHOR = "\t} *__spawn_data;\n"
ANNOUNCE_ADD = (
    "\n"
    "\t/* " + MARK + ": say on the console, once, that the switch is on (nothing when off). */\n"
    "\t(void)hakios_spawn_relax_active();\n"
)


def gate_function(text):
    """Wrap every `return EPERM;` of exec_validate_spawnattr_policy() in the switch.
    Returns (new text, number guarded), or (None, 0) when the function is not found."""
    m = FUNC.search(text)
    if m is None:
        return None, 0
    start = m.end()
    end = text.find("\n}\n", start)          # the function ends with a brace at column 0
    if end < 0:
        return None, 0
    body = text[start:end]
    out = []
    n = 0
    for line in body.split("\n"):
        if line.strip() == "return EPERM;":
            indent = line[:len(line) - len(line.lstrip())]
            n += 1
            out.append(indent + "if (hakios_spawn_relax_active()) {")
            out.append('%s\tloader_log_line("HAKIOS-SPAWN-RELAX: '
                       'exec_validate_spawnattr_policy return %d skipped\\n");' % (indent, n))
            out.append(indent + "} else {")
            out.append(indent + "\treturn EPERM;")
            out.append(indent + "}")
        else:
            out.append(line)
    if n == 0:
        return None, 0
    return text[:start] + "\n".join(out) + text[end:], n


def main():
    if len(sys.argv) < 2:
        print("usage: patch-kernel-spawn-relax.py <xnu tree>")
        return 2
    root = pathlib.Path(sys.argv[1])
    f = next(root.rglob("bsd/kern/kern_exec.c"), None)
    if f is None:
        print("patch-spawn-relax: MISS bsd/kern/kern_exec.c")
        return 1
    text = f.read_text(encoding="utf-8", errors="surrogateescape")
    if MARK in text:
        print("patch-spawn-relax: already applied")
        return 0

    missing = []
    if text.count(HELPER_ANCHOR) != 1:
        missing.append("the exec_validate_spawnattr_policy comment block")
    if text.count(SITE3_FROM) != 1:
        missing.append("the posix_cred_info root check")
    if text.count(SITE4_FROM) != 1:
        missing.append("the coalition-spawn entitlement check")
    if text.count(ANNOUNCE_ANCHOR) != 1:
        missing.append("the top of posix_spawn()")
    if missing:
        for what in missing:
            print("patch-spawn-relax: MISS " + what)
        return 1

    # the function first: its body offsets are taken from the untouched text
    text, nret = gate_function(text)
    if text is None:
        print("patch-spawn-relax: MISS a `return EPERM;` in exec_validate_spawnattr_policy()")
        return 1

    text = text.replace(HELPER_ANCHOR, HELPER + HELPER_ANCHOR, 1)
    text = text.replace(SITE3_FROM, SITE3_TO, 1)
    text = text.replace(SITE4_FROM, SITE4_TO, 1)
    text = text.replace(ANNOUNCE_ANCHOR, ANNOUNCE_ANCHOR + ANNOUNCE_ADD, 1)

    f.write_text(text, encoding="utf-8", errors="surrogateescape")
    print("patch-spawn-relax: boot argument hakios_spawn_relax (default 0: stock refusals)")
    print("patch-spawn-relax: %d EPERM return(s) in exec_validate_spawnattr_policy() gated" % nret)
    print("patch-spawn-relax: posix_cred_info root check gated")
    print("patch-spawn-relax: coalition-spawn entitlement check gated")
    print('patch-spawn-relax: logs "HAKIOS-SPAWN-RELAX: enabled" once when the switch is on')
    return 0


if __name__ == "__main__":
    sys.exit(main())
