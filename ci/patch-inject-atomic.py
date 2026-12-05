#!/usr/bin/env python3
"""HAKIOS-ATOMIC-WRITE-SHIM: make Foundation's atomic writes work on this data volume.

What the phone prints (good40) after keybagd --init succeeds via AppleKeyStore:

    Failed to atomically write /private/var//keybags/usersession.kb:
      Failed to atomically swap writing file: Operation not supported (45)

and the kernel probes showed NO renameatx_np and NO exchangedata: Foundation decides in
userspace -- on this volume it will not attempt its swap-based atomic replace, even for a
file that does not exist yet (persona.kb).  No kernel patch can change that decision, so the
fix belongs where the decision is made: in the process.

libhakios.dylib is already inserted into stock Darwin programs (src/inject.c).  This appends a
constructor to it that replaces the two atomic-write entry points with their non-atomic
equivalent, and only for the programs that carry this library:

    -[NSData writeToFile:options:error:]      options & ~NSDataWritingAtomic
    -[NSDictionary writeToFile:atomically:]   atomically = NO

The data is small (a keybag plist); losing the temp-file swap costs nothing here, and the
write still lands.  programs get the library through etc/inject.conf (build.sh INJECT /
payload etc/inject.conf): keybagd and usermanagerd are added there.

Idempotent.

    python3 ci/patch-inject-atomic.py <userland dir>
"""
import pathlib
import sys

MARK = "HAKIOS-ATOMIC-WRITE-SHIM"

CODE = r'''
/* @MARK@: Foundation's atomic writes (NSData/NSDictionary) ask the volume for a
 * rename-swap the data volume cannot do, and Foundation gives up in userspace before any
 * syscall.  Only this library's processes are affected; they are the keybag writers.
 * Written in C on purpose: inject.c is compiled as C, and the ObjC runtime is reachable from
 * here. */
#include <limits.h>

typedef signed char hkBOOL;
typedef unsigned long hkNSUInteger;

static IMP hk_orig_data_write;
static IMP hk_orig_dict_write;

static hkBOOL
hk_data_write(id self, SEL _cmd, id path, hkNSUInteger options, id *error)
{
	/* NSDataWritingAtomic == 1 */
	hkBOOL (*orig)(id, SEL, id, hkNSUInteger, id *) = (void *)hk_orig_data_write;

	return orig(self, _cmd, path, options & ~(hkNSUInteger)1, error);
}

static hkBOOL
hk_dict_write(id self, SEL _cmd, id path, hkBOOL atomically)
{
	hkBOOL (*orig)(id, SEL, id, hkBOOL) = (void *)hk_orig_dict_write;

	(void)atomically;
	return orig(self, _cmd, path, 0);
}

__attribute__((constructor))
static void
hk_atomic_write_shim(void)
{
	Class cls;
	Method m;

	cls = objc_getClass("NSData");
	if (cls != Nil && (m = class_getInstanceMethod(cls, sel_registerName("writeToFile:options:error:"))) != NULL) {
		hk_orig_data_write = method_setImplementation(m, (IMP)hk_data_write);
	}
	cls = objc_getClass("NSDictionary");
	if (cls != Nil && (m = class_getInstanceMethod(cls, sel_registerName("writeToFile:atomically:"))) != NULL) {
		hk_orig_dict_write = method_setImplementation(m, (IMP)hk_dict_write);
	}
}
'''.replace("@MARK@", MARK)


def find(root: pathlib.Path, rel: str):
    p = root / rel
    if p.exists():
        return p
    hits = [x for x in root.rglob(pathlib.Path(rel).name) if x.is_file()]
    return hits[0] if hits else None


def patch_inject_list(root: pathlib.Path) -> bool:
    f = find(root, "build.sh")
    if f is None:
        print("patch-inject-atomic: MISS build.sh")
        return False
    t = f.read_text(encoding="utf-8", errors="replace")
    if "keybagd usermanagerd" in t:
        print("patch-inject-atomic: INJECT list already carries keybagd/usermanagerd")
        return True
    old = "/redwood/lib/libhakios.dylib backboardd containermanagerd containermanagerd_system\n"
    if old not in t:
        print("patch-inject-atomic: MISS INJECT libhakios line")
        return False
    add_line = old + "/redwood/lib/libhakios.atomic.dylib keybagd usermanagerd\n"
    t = t.replace(old, add_line, 1)
    f.write_text(t, encoding="utf-8")
    print("patch-inject-atomic: keybagd and usermanagerd carry libhakios.atomic.dylib only")
    return True


def main() -> int:
    root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "hakios/userland")
    f = find(root, "src/inject.c")
    if f is None:
        print("patch-inject-atomic: MISS src/inject.c")
        return 1
    t = f.read_text(encoding="utf-8", errors="replace")
    if MARK in t:
        print("patch-inject-atomic: already applied")
        return 0
    t = t + "\n" + CODE + "\n"
    f.write_text(t, encoding="utf-8")
    print("patch-inject-atomic: libhakios.dylib downgrades atomic writes to plain writes")
    return 0 if patch_inject_list(root) else 1


if __name__ == "__main__":
    sys.exit(main())
