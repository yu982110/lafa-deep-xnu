#!/usr/bin/env python3
"""HAKIOS-ENT-PROBE: why SecTaskLoadEntitlements fails on this kernel.

The boot log shows tccd/lockdownd dying right after

    SecTaskLoadEntitlements failed error=22 cs_flags=26000001

error=22 is EINVAL from csops().  In bsd/kern/kern_proc.c the two entitlement operations
(CS_OPS_ENTITLEMENTS_BLOB, CS_OPS_DER_ENTITLEMENTS_BLOB) answer through the AMFI function
table (amfi->OSEntitlements_get_xml / csblob_get_der_entitlements).  Our AMFI stand-in
(libkern/amfi/miniamfi.c) fills that table with stubs that always fail, so the XML answer is
unavailable even though the signature blob is on disk.

This patch:
  * prints what each operation sees (pid name, cs flags, blob, entitlement object), so one
    boot says which half fails;
  * for the XML operation, falls back to cs_entitlements_blob_get() (the parser the stand-in
    itself uses) instead of giving up when the AMFI table returns false.

Idempotent.

    python3 ci/patch-kernel-ent-probe.py <xnu tree>
"""
import pathlib
import sys

MARK = "HAKIOS-ENT-PROBE"

OLD_XML = "\t\tvoid* osent = csblob_os_entitlements_get(blob);\n"
NEW_XML = (
    "\t\tvoid* osent = csblob_os_entitlements_get(blob);\n"
    "\t\tprintf(\"HAKIOS-ENT: xml pid=%d name=%s flags=0x%x blob=%p osent=%p\\n\",\n"
    "\t\t    proc_pid(pt), pt->p_comm, proc_getcsflags(pt), blob, osent);\n"
).replace("\t\\t", "\t\t")

FALLBACK = (
    "\t\t/* @MARK@: the AMFI stand-in cannot answer OSEntitlements_get_xml; the signature\n"
    "\t\t * blob on disk has them, and cs_entitlements_blob_get() parses it (that is how\n"
    "\t\t * miniamfi_entitlement_boolean() reads them). */\n"
    "\t\tif (osent == NULL) {\n"
    "\t\t\tvoid *fallback_start = NULL;\n"
    "\t\t\tsize_t fallback_length = 0;\n"
    "\n"
    "\t\t\tif (cs_entitlements_blob_get(pt, &fallback_start, &fallback_length) == 0 &&\n"
    "\t\t\t    fallback_start != NULL && fallback_length > 0) {\n"
    "\t\t\t\terror = csops_copy_token(fallback_start, fallback_length, usize, uaddr);\n"
    "\t\t\t}\n"
    "\t\t\tgoto out;\n"
    "\t\t}\n"
).replace("@MARK@", MARK)


def main() -> int:
    root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "xnu")
    f = root / "bsd" / "kern" / "kern_proc.c"
    if not f.exists():
        hits = list(root.rglob("bsd/kern/kern_proc.c"))
        if not hits:
            print("patch-ent-probe: MISS kern_proc.c")
            return 1
        f = hits[0]
    t = f.read_text(encoding="utf-8", errors="replace")
    if MARK in t:
        print("patch-ent-probe: already applied")
        return 0
    if OLD_XML not in t:
        print("patch-ent-probe: MISS os_entitlements anchor")
        return 1
    t = t.replace(OLD_XML, NEW_XML, 1)
    # insert the fallback right after the AMFI table call's else-block start
    anchor = "\t\tCS_GenericBlob* xmlblob = NULL;\n"
    if anchor in t:
        t = t.replace(anchor, FALLBACK + anchor, 1)
    f.write_text(t, encoding="utf-8")

    # DER path probe
    d = root / "bsd" / "kern" / "kern_proc.c"
    t = d.read_text(encoding="utf-8", errors="replace")
    a2 = "\t\terror = csblob_get_der_entitlements(blob, (const CS_GenericBlob **)&start, &length);\n"
    if a2 in t:
        t = t.replace(a2, a2 + ("\t\tprintf(\"HAKIOS-ENT: der pid=%d name=%s err=%d start=%p len=%zu\\n\",\n"
                                "\t\t    proc_pid(pt), pt->p_comm, error, start, length);\n"), 1)
        d.write_text(t, encoding="utf-8")
        print("patch-ent-probe: der path instrumented")
    print("patch-ent-probe: xml path instrumented + fallback")

    # --- csops entry/exit probes (added by the second revision) ---
    t = f.read_text(encoding="utf-8", errors="replace")
    if "HAKIOS-CS:" not in t:
        entry = "\tforself = error = 0;\n"
        if entry in t:
            t = t.replace(entry,
                "\tprintf(\"HAKIOS-CS: pid=%d ops=%d usize=%zu\\n\", pid, ops, (size_t)usersize);\n" + entry, 1)
        tail = "out:\n\tproc_rele(pt);\n\treturn error;\n"
        if tail in t:
            t = t.replace(tail,
                "out:\n\tprintf(\"HAKIOS-CS: pid=%d ops=%d -> %d\\n\", pid, ops, error);\n\tproc_rele(pt);\n\treturn error;\n", 1)
        f.write_text(t, encoding="utf-8")
        print("patch-ent-probe: csops entry/exit instrumented")
    else:
        print("patch-ent-probe: csops probes already there")

    # --- csops_audittoken wrapper: the NULL audit token returns EINVAL before csops_internal,
    # which is exactly the error=22 SecTaskLoadEntitlements reports. Allow it and log. ---
    t = f.read_text(encoding="utf-8", errors="replace")
    old = ("if (uap->uaudittoken == USER_ADDR_NULL) {\n"
           "\t\treturn EINVAL;\n"
           "\t}\n")
    new = ('printf("HAKIOS-CSA: pid=%d ops=%d token=%llx\\n", uap->pid, uap->ops,\n'
           '\t    (unsigned long long)uap->uaudittoken);\n'
           '\t/* HAKIOS-CSA: SecTask queries its own task with a NULL token; the internal routine\n'
           '\t * handles pid==0/self without it, so do not refuse here. */\n')
    if old in t:
        t = t.replace(old, new, 1)
        f.write_text(t, encoding="utf-8")
        print("patch-ent-probe: csops_audittoken NULL token allowed + logged")
    else:
        print("patch-ent-probe: MISS audittoken anchor")
    return 0




if __name__ == "__main__":
    sys.exit(main())
