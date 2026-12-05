#!/usr/bin/env python3
"""HAKIOS-CSOPS-ENT: serve a process's real entitlements from its signature blob.

kern_proc.c's CS_OPS_ENTITLEMENTS_BLOB answers through the AMFI policy's OSEntitlements
table:

    void *osent = csblob_os_entitlements_get(blob);
    if (amfi->OSEntitlements_get_xml(osent, &xmlblob)) { ... }

On this port there is no Apple AMFI kext (MiniMAC is a stand-in without that table), so the
call can neither produce the XML blob nor report EINVAL; Security.framework's SecTask then
sees a failed/empty answer (SecTaskLoadEntitlements failed error=22) and every daemon that
asks for its own entitlements (tccd, lockdownd, ...) aborts.

The signature blob on disk is present (the MiniMAC vnode hook reads it, and
cs_entitlements_blob_get() parses it), so answer the csops directly from it.  A blob is a
CS_GenericBlob whose length is network order.

Idempotent; replaces the case body in every copy found in bsd/kern/kern_proc.c.

    python3 ci/patch-kernel-csops-ent-serving.py <xnu tree>
"""
import pathlib
import re
import sys

MARK = "HAKIOS-CSOPS-ENT"

XML_START = "\tcase CS_OPS_ENTITLEMENTS_BLOB: {\n"
XML_END = "\tcase CS_OPS_DER_ENTITLEMENTS_BLOB: {\n"

XML_BODY = '''\tcase CS_OPS_ENTITLEMENTS_BLOB: {
\t\t/*
\t\t * @MARK@: no Apple AMFI table on this port; return the entitlements the signature
\t\t * blob carries, the same data Security.framework asks the kernel for.
\t\t */
\t\tvoid *ent_blob = NULL;
\t\tsize_t ent_len = 0;
\t\tstruct cs_blob *blob;

\t\tproc_lock(pt);
\t\tif ((proc_getcsflags(pt) & (CS_VALID | CS_DEBUGGED)) == 0) {
\t\t\tproc_unlock(pt);
\t\t\terror = EINVAL;
\t\t\tgoto out;
\t\t}
\t\tblob = csproc_get_blob(pt);
\t\tproc_unlock(pt);

\t\tif (!blob) {
\t\t\terror = EBADEXEC;
\t\t\tgoto out;
\t\t}

\t\tif (cs_entitlements_blob_get(pt, &ent_blob, &ent_len) != 0 || !ent_blob || ent_len < 8) {
\t\t\terror = EBADEXEC;
\t\t\tgoto out;
\t\t}
\t\t{
\t\t\tuint32_t total = ntohl(((CS_GenericBlob *)ent_blob)->length);
\t\t\tif (total < 8 || total > ent_len) {
\t\t\t\ttotal = (uint32_t)ent_len;
\t\t\t}
\t\t\terror = csops_copy_token(ent_blob, total, usize, uaddr);
\t\t}
\t\tgoto out;
\t}
'''.replace("@MARK@", MARK)


def main() -> int:
    root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "xnu")
    f = root / "bsd" / "kern" / "kern_proc.c"
    if not f.exists():
        hits = list(root.rglob("bsd/kern/kern_proc.c"))
        if not hits:
            print("patch-csops-ent: MISS bsd/kern/kern_proc.c")
            return 1
        f = hits[0]
    t = f.read_text(encoding="utf-8", errors="replace")
    if MARK in t:
        print("patch-csops-ent: already applied")
        return 0
    n = 0
    while True:
        i = t.find(XML_START)
        if i < 0:
            break
        j = t.find(XML_END, i + len(XML_START))
        if j < 0:
            break
        t = t[:i] + XML_BODY + t[j:]
        n += 1
        # keep searching after the replacement for a second copy
        t = t.replace(XML_START + XML_START, XML_START)
        break
    if n == 0:
        print("patch-csops-ent: MISS CS_OPS_ENTITLEMENTS_BLOB case")
        return 1
    f.write_text(t, encoding="utf-8")
    print("patch-csops-ent: %d entitlements case(s) now served from the signature blob" % n)
    return 0


if __name__ == "__main__":
    sys.exit(main())
