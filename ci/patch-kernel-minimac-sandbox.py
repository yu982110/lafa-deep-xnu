#!/usr/bin/env python3
"""patch-kernel-minimac-sandbox.py -- answer the sandbox extension requests in MiniMAC.

This kernel's AMFI+Sandbox stand-in is kern_minimac.c (the SweetAMFI provider is not part of this
build).  It answers request 4 (container path) properly, but requests 5 ("issue an extension") and
6 ("consume one") fell through to "allow" -- return 0 with the caller's buffer untouched.  The
callers (tccd, PlugInKit, assetsd, ...) read the token back and log "Failed to issue sandbox
extension", and extension hosts stop with "plugin has invalid sandbox or container", which is the
CoreServices abort that stops lsd/backboardd/SpringBoard here.

Upstream data-a-live 0329 answers those two from a permissive policy: a token in the form
Sandbox.kext writes (hash; flags; three words; the class's length; the class; 01; the type; a serial;
the name) and a handle for any token.  This patch puts the same answers in MiniMAC.

    python3 ci/patch-kernel-minimac-sandbox.py <xnu source dir>

Exit: 0 applied (or already applied), 1 MISS, 2 usage.
"""
import pathlib
import sys

MARK = "HAKIOS-MINIMAC-SANDBOX"

INCLUDE_OLD = "#include <kern/task.h>\n"
INCLUDE_NEW = INCLUDE_OLD + "#include <kern/kalloc.h>\n"

DEFS_OLD = "#define SANDBOX_SYSCALL_CONTAINER_PATH  4\n"
DEFS_NEW = DEFS_OLD + """#define SANDBOX_SYSCALL_EXTENSION_ISSUE    5
#define SANDBOX_SYSCALL_EXTENSION_CONSUME  6
"""

HELPERS = r'''/*
 * HAKIOS-MINIMAC-SANDBOX (upstream data-a-live 0329): requests 5 and 6, "issue an extension" and
 * "consume one". The policy allows everything, so an extension needs no meaning: issue writes a
 * token in the form Sandbox.kext's (hash; flags; three words; the class's length; the class; 01; the
 * type; a serial; the name), consume gives a handle for any token. Only the answer to issue matters
 * to the caller (tccd, PlugInKit, assetsd, extensions): an empty token makes every later check fail
 * with "Failed to issue sandbox extension"/"plugin has invalid sandbox or container".
 */
struct minimac_sb_issue {
	user_addr_t class_name;
	uint64_t type;                  /* 3 = generic */
	user_addr_t name;               /* a path or a service name, or 0 */
	uint64_t flags;
	user_addr_t token;              /* 0x800 bytes */
	int64_t pid;
	uint64_t extra;
};
struct minimac_sb_consume {
	user_addr_t token;
	uint64_t length;                /* with the NUL */
	user_addr_t handle;             /* int64_t */
};
#define MINIMAC_SB_TOKEN                0x800
static uint64_t minimac_sb_serial;

static int
minisandbox_extension_issue(user_addr_t arg)
{
	struct minimac_sb_issue a;
	char cls[128];
	size_t len = 0;
	int error = copyin(arg, &a, sizeof(a));

	if (error) {
		return error;
	}
	error = copyinstr(a.class_name, cls, sizeof(cls), &len);
	if (error) {
		return error;
	}
	char *name = kalloc_data(MAXPATHLEN, Z_WAITOK | Z_ZERO);
	char *token = kalloc_data(MINIMAC_SB_TOKEN, Z_WAITOK | Z_ZERO);

	if (name == NULL || token == NULL) {
		error = ENOMEM;
	} else {
		if (a.name && copyinstr(a.name, name, MAXPATHLEN, &len) != 0) {
			name[0] = 0;
		}
		const uint64_t serial = __atomic_add_fetch(&minimac_sb_serial, 1, __ATOMIC_RELAXED);
		uint64_t h = serial * 0x9e3779b97f4a7c15ull ^ (uint64_t)strlen(cls) << 48;
		uint64_t w[4];

		for (unsigned i = 0; i < 4; i++) {
			h ^= h >> 31;
			h *= 0xbf58476d1ce4e5b9ull;
			w[i] = h ^ (h >> 29);
		}
		int n = snprintf(token, MINIMAC_SB_TOKEN,
		    "%016llx%016llx%016llx%016llx;00;00000000;00000000;00000000;%016llx;%s;01;%08llx;%016llx;%s",
		    w[0], w[1], w[2], w[3], (unsigned long long)strlen(cls), cls,
		    (unsigned long long)a.type, (unsigned long long)serial, name);
		error = n <= 0 || n >= MINIMAC_SB_TOKEN ? ENAMETOOLONG : copyout(token, a.token, (size_t)n + 1);
	}
	if (name != NULL) {
		kfree_data(name, MAXPATHLEN);
	}
	if (token != NULL) {
		kfree_data(token, MINIMAC_SB_TOKEN);
	}
	return error;
}

static int
minisandbox_extension_consume(user_addr_t arg)
{
	struct minimac_sb_consume a;
	int error = copyin(arg, &a, sizeof(a));

	if (!error) {
		const int64_t handle = (int64_t)__atomic_add_fetch(&minimac_sb_serial, 1, __ATOMIC_RELAXED);

		error = copyout(&handle, a.handle, sizeof(handle));
	}
	return error;
}

'''

TAIL_OLD = """	if (call == SANDBOX_SYSCALL_CONTAINER_PATH) {
		return minisandbox_container_path(arg);
	}
	return 0;
}
"""

TAIL_NEW = """	switch (call) {
	case SANDBOX_SYSCALL_CONTAINER_PATH:
		return minisandbox_container_path(arg);
	case SANDBOX_SYSCALL_EXTENSION_ISSUE:
		return minisandbox_extension_issue(arg);
	case SANDBOX_SYSCALL_EXTENSION_CONSUME:
		return minisandbox_extension_consume(arg);
	default:
		return 0;
	}
}
"""

ANCHOR_HELPERS = "/* Which request numbers have been seen: one log line each, to learn what user space asks for. */"


def main() -> int:
    root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else ".")
    src = next(iter(root.rglob("kern_minimac.c")), None)
    if src is None:
        print("patch-kernel-minimac-sandbox: no kern_minimac.c under %s" % root)
        return 1
    text = src.read_text(encoding="utf-8", errors="surrogateescape")
    if MARK in text:
        print("patch-kernel-minimac-sandbox: already applied")
        return 0
    for old, what in ((INCLUDE_OLD, "include"), (DEFS_OLD, "defines"), (TAIL_OLD, "syscall tail"),
                      (ANCHOR_HELPERS, "helpers anchor")):
        if text.count(old) != 1:
            print("patch-kernel-minimac-sandbox: MISS %s (%d)" % (what, text.count(old)))
            return 1
    text = text.replace(INCLUDE_OLD, INCLUDE_NEW, 1)
    text = text.replace(DEFS_OLD, DEFS_NEW, 1)
    text = text.replace(ANCHOR_HELPERS, HELPERS + ANCHOR_HELPERS, 1)
    text = text.replace(TAIL_OLD, TAIL_NEW, 1)
    src.write_text(text, encoding="utf-8", errors="surrogateescape")
    print("patch-kernel-minimac-sandbox: requests 5/6 answered (upstream 0329)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
