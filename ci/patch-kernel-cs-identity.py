#!/usr/bin/env python3
"""HAKIOS-CSIDENT: give every process a synthesized code signing identifier.

The container server names a client's system-group container after the client's signing
identifier (systemgroup.com.apple.<name>), and asks the kernel for it through
csops(CS_OPS_IDENTITY) -> cs_identity_get().  MiniAMFI deliberately keeps no signature
blobs, so the kernel has never been able to answer:

    containermanagerd [xpc] Could not get code sign identifier from audit token
      to initialize a client object for pid [97]
    Error creating client identity; error = (98|2|0)

and with no client identity the MCM never creates lsd's systemgroup container, so lsd
and then backboardd keep aborting and SpringBoard is never started.

Deeper than patching userland: this makes the kernel itself answer.  A process whose binary
carries no signature (all of ours) reports "com.apple.<p_comm>", the identifier the system's
own binaries are signed with (lsd -> com.apple.lsd, backboardd -> com.apple.backboardd), so
containermanagerd can build a client identity and create the containers.

Two edits:
  bsd/kern/kern_cs.c   cs_identity_get(): fall back to the synthesized identifier.
  bsd/kern/kern_proc.c csops CS_OPS_IDENTITY: the CS_VALID|CS_DEBUGGED gate would reject a
                       process before the fallback runs, so it only rejects when the identity
                       cannot be synthesized either.

Idempotent.

    python3 ci/patch-kernel-cs-identity.py <xnu tree>
"""
import pathlib
import re
import sys

MARK = "HAKIOS-CSIDENT"

NEW_FUNC = '''cs_identity_get(proc_t p)
{
	struct cs_blob *csblob;
	const char *ident = NULL;

	if (proc_getcsflags(p) & CS_SIGNED) {
		if (p->p_textvp != NULL &&
		    (csblob = ubc_cs_blob_get(p->p_textvp, -1, -1, p->p_textoff)) != NULL) {
			ident = csblob_get_identity(csblob);
		}
	}
	if (ident == NULL) {
		/* %s: MiniAMFI keeps no signature blobs, but the container server names a
		 * client's system group container after its signing identifier
		 * (systemgroup.com.apple.<name>).  Derive one from the process's own name so
		 * lsd/backboardd get containers instead of appearing as unknown clients. */
		static char ident_bufs[8][MAXCOMLEN + 16];
		static unsigned ident_next;
		char *buf = ident_bufs[ident_next++ %% 8];
		const char *name = p->p_comm;

		if (name == NULL || name[0] == '\\0') {
			name = "unknown";
		}
		strlcpy(buf, "com.apple.", sizeof(ident_bufs[0]));
		strlcat(buf, name, sizeof(ident_bufs[0]));
		ident = buf;
	}
	return ident;
}
''' % MARK


def find_one(root: pathlib.Path, suffix: str):
    hits = [p for p in root.rglob(suffix) if p.is_file()]
    return hits[0] if hits else None


def patch_identity(root: pathlib.Path) -> bool:
    f = root / "bsd" / "kern" / "kern_cs.c"
    if not f.exists():
        f = find_one(root, "kern_cs.c")
    if f is None:
        print("patch-cs-identity: MISS bsd/kern/kern_cs.c")
        return False
    text = f.read_text(encoding="utf-8", errors="replace")
    if MARK in text:
        print("patch-cs-identity: kern_cs.c already patched")
        return True
    anchor = "cs_identity_get(proc_t p)\n{\n"
    i = text.find(anchor)
    if i < 0:
        print("patch-cs-identity: MISS cs_identity_get")
        return False
    start = i
    # find the function's closing brace by brace counting from its opening brace
    j = text.index("{", i)
    depth = 0
    k = j
    while k < len(text):
        ch = text[k]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                break
        k += 1
    old = text[start:k + 1]
    text = text[:start] + NEW_FUNC + text[k + 1:]
    f.write_text(text, encoding="utf-8")
    print("patch-cs-identity: kern_cs.c cs_identity_get synthesized (com.apple.<p_comm>)")
    return True


def patch_csops_gate(root: pathlib.Path) -> bool:
    f = root / "bsd" / "kern" / "kern_proc.c"
    if not f.exists():
        f = find_one(root, "kern_proc.c")
    if f is None:
        print("patch-cs-identity: MISS bsd/kern/kern_proc.c")
        return False
    text = f.read_text(encoding="utf-8", errors="replace")
    if MARK + "-GATE" in text:
        print("patch-cs-identity: kern_proc.c already patched")
        return True
    old = """		proc_lock(pt);
		if ((proc_getcsflags(pt) & (CS_VALID | CS_DEBUGGED)) == 0) {
			proc_unlock(pt);
			error = EINVAL;
			break;
		}
		identity = ops == CS_OPS_TEAMID ? csproc_get_teamid(pt) : cs_identity_get(pt);"""
    new = """		proc_lock(pt);
		/* %s-GATE: a synthesized identity (kern_cs.c cs_identity_get) is enough for
		 * the container server even when the process carries no CS_VALID signature. */
		if ((proc_getcsflags(pt) & (CS_VALID | CS_DEBUGGED)) == 0 &&
		    cs_identity_get(pt) == NULL) {
			proc_unlock(pt);
			error = EINVAL;
			break;
		}
		identity = ops == CS_OPS_TEAMID ? csproc_get_teamid(pt) : cs_identity_get(pt);""" % MARK
    if old not in text:
        print("patch-cs-identity: MISS CS_OPS_IDENTITY gate anchor")
        return False
    text = text.replace(old, new, 1)
    f.write_text(text, encoding="utf-8")
    print("patch-cs-identity: kern_proc.c CS_OPS_IDENTITY gate opened")
    return True


def main() -> int:
    root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "xnu")
    ok = patch_identity(root) and patch_csops_gate(root)
    print("patch-cs-identity: installed" if ok else "patch-cs-identity: NOT installed")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
