#!/usr/bin/env python3
"""HAKIOS-AMFI-ENABLE: build the built-in AMFI provider on this board and repair its wiring.

The port's AMFI files (ci/0025, ci/0035, ci/0036, ci/0151, ci/0152) come from the SM8850/PANDORA
reference, whose board config defines ARM64_BOARD_CONFIG_SWEET (and SWEET).  This kernel is built
for BCM2837/HAKIOS, where neither macro is defined, so everything those patches add would be
compiled out -- the AMFI interface would stay unregistered, no binary would get
CS_PLATFORM_BINARY, and PID 1's exec would still be refused after the patches "succeeded".
The same fuzz also makes 0035's bsd_init.c hunk land inside the "Initialize the calendar." block
(#endif without #if), and 0151/0152 expect a reference file this tree never had (a
sweet_sandbox_mac_conf and prelink checks); this step repairs all of that deterministically:

  * bsd/kern/sweet_amfi.c               written from ci/0025 + ci/0035 + ci/0036, guard removed
                                        (one source of truth, no partial patch state);
  * iokit/Kernel/arm/SweetEntitlements.cpp  from ci/0035, guard removed;
  * bsd/kern/bsd_init.c                 the misplaced guard block removed again and an
                                        unconditional sweet_amfi_policy_register() call inserted
                                        right after vfsinit(), with the #if/#endif balance checked;
  * bsd/conf/files, iokit/conf/files.arm64  the two sources verified (added if a hunk missed).

It exits 1 and prints MISS when anything cannot be made so, so the build stops instead of
shipping a kernel that only looks patched.

    python3 ci/patch-kernel-amfi-enable.py <xnu source dir>
"""
import pathlib
import sys

MARK = "HAKIOS-AMFI-ENABLE"

SWEET_AMFI = r'''/*
 * Built-in AMFI interface for SWEET.
 *
 * On Apple platforms AppleMobileFileIntegrity registers this interface and
 * provides entitlements through the closed CoreEntitlements library. SWEET
 * has neither, and code signing reaches it on every exec (ubc_cs_blob_add).
 *
 * Entitlements: when a code signature is added, its XML entitlements blob
 * (already checked against the code directory) is parsed into a
 * SweetEntitlements object (iokit/Kernel/arm/SweetEntitlements.cpp), set as
 * the blob's csb_entitlements, and every query is answered from it. DER-only
 * signatures get none. Code signature and page hash validation stay with the
 * kernel. Trust caches remain unavailable (no Image4), so the TrustCache
 * interface is left at version 0.
 *
 * Platform binaries: AMFI marks binaries whose cdhash is in a trust cache
 * as platform binaries from its vnode_check_signature MAC hook. Without
 * trust caches, the SWEET policy below marks every binary on the root
 * filesystem instead (the iOS system binaries are ad-hoc signed and are
 * platform binaries only through the static trust cache).
 *
 * Interfaces no kernel path uses on SWEET (they serve other Apple kexts)
 * panic with a clear message instead of being NULL.
 */
#if 1 /* HAKIOS-AMFI-ENABLE: build the provider on this board too */
#include <kern/debug.h>
#include <kern/startup.h>
#include <libkern/amfi/amfi.h>
#include <mach/kern_return.h>
#include <sys/codesign.h>
#include <sys/mount.h>
#include <sys/proc.h>
#include <sys/systm.h>
#include <sys/ubc_internal.h>
#include <sys/vnode.h>
#include <security/mac_policy.h>
#include <pexpert/pexpert.h>
#include <sys/param.h>
#include <sys/proc_internal.h>
#include <kern/task.h>
#include <kern/kalloc.h>
#include <vm/vm_kern.h>
#include <vm/vm_map.h>

/* iokit/Kernel/arm/SweetEntitlements.cpp */
void *sweet_entitlements_create(const CS_GenericBlob *blob, size_t blob_len);
void *sweet_entitlements_copy_dict(const void *ent);
bool sweet_entitlements_copy_xml(const void *ent, CS_GenericBlob **out);
bool sweet_entitlements_bool(const void *ent, const char *name);
bool sweet_entitlements_string(const void *ent, const char *name, const char *value);
void *sweet_entitlements_copy_object(const void *ent, const char *name);
unsigned int sweet_entitlements_count(const void *ent);
extern void osobject_release(void *object);

/* boot-arg sweet_amfi_debug=1: log the entitlements attached to each signature. */
static TUNABLE(uint32_t, sweet_amfi_debug, "sweet_amfi_debug", 0);

/* The entitlements object of a process's main binary, or NULL. */
static void *
sweet_proc_entitlements(proc_t proc)
{
	struct cs_blob *blob = csproc_get_blob(proc);
	return blob != NULL ? csblob_os_entitlements_get(blob) : NULL;
}

static void
sweet_amfi_entitlements_invalidate(__unused void *os_entitlements)
{
	/* Queries already require a valid signature (csblob_get_entitlements). */
}

static void *
sweet_amfi_entitlements_as_dict(void *os_entitlements)
{
	return sweet_entitlements_copy_dict(os_entitlements);
}

static CEError_t
sweet_amfi_entitlements_query(__unused void *os_entitlements,
    __unused uint8_t cdhash[CS_CDHASH_LEN], __unused CEQuery_t query,
    __unused size_t query_length)
{
	panic("SWEET AMFI: CoreEntitlements queries are not implemented");
}

static bool
sweet_amfi_entitlements_get_transmuted(__unused void *os_entitlements,
    __unused const CS_GenericBlob **blob)
{
	return false;
}

static bool
sweet_amfi_entitlements_get_xml(void *os_entitlements, CS_GenericBlob **blob)
{
	return sweet_entitlements_copy_xml(os_entitlements, blob);
}

static bool
sweet_amfi_get_legacy_profile_exemptions(__unused const uint8_t **profile,
    __unused size_t *profile_length)
{
	return false;
}

static bool
sweet_amfi_get_udid(__unused const uint8_t **udid, __unused size_t *udid_length)
{
	return false;
}

static void *
sweet_amfi_query_context_to_object(__unused CEQueryContext_t ctx)
{
	panic("SWEET AMFI: CoreEntitlements query contexts are not implemented");
}

static kern_return_t
sweet_amfi_adjust_with_monitor(__unused void *os_entitlements,
    __unused const CEQueryContext_t ce_ctx, __unused const void *monitor_sig_obj,
    __unused const char *identity, __unused const uint32_t code_signing_flags)
{
	/* SWEET has no code signing monitor. */
	return KERN_NOT_SUPPORTED;
}

/*
 * Attach the parsed XML entitlements to a code signature being added. This
 * must happen in the vnode_check_signature MAC hook, like AMFI does: later,
 * converting a 4K-page signature to multilevel hashes drops the XML blob.
 * Nothing is granted when the blob is missing, unreadable or does not match
 * its code directory hash.
 */
static void
sweet_amfi_attach_entitlements(struct cs_blob *code_signing_blob)
{
	void *xml = NULL;
	size_t xml_len = 0;

	if (csblob_get_entitlements(code_signing_blob, &xml, &xml_len) != 0) {
		printf("SWEET AMFI: %s: entitlements do not match the code directory, granting none\n",
		    csblob_get_identity(code_signing_blob));
		return;
	}
	if (xml == NULL) {
		return;                 /* no XML entitlements */
	}
	void *ent = sweet_entitlements_create(xml, xml_len);
	if (ent == NULL) {
		printf("SWEET AMFI: %s: unreadable entitlements (%zu bytes), granting none\n",
		    csblob_get_identity(code_signing_blob), xml_len);
		return;
	}
	if (sweet_amfi_debug) {
		/* The test keys only exist in tools/mkinit.py test signatures. */
		printf("SWEET AMFI: %s: %u entitlements (test: bool %d string %d array %d)\n",
		    csblob_get_identity(code_signing_blob), sweet_entitlements_count(ent),
		    sweet_entitlements_bool(ent, "com.apple.private.sweet.test-bool"),
		    sweet_entitlements_string(ent, "com.apple.private.sweet.test-string", "hello"),
		    sweet_entitlements_string(ent, "com.apple.private.sweet.test-array", "two"));
	}
	csblob_os_entitlements_set(code_signing_blob, ent);    /* takes a reference */
	osobject_release(ent);
}

static kern_return_t
sweet_amfi_adjust_without_monitor(__unused void *os_entitlements,
    __unused struct cs_blob *code_signing_blob)
{
	/* Entitlements were attached in sweet_amfi_vnode_check_signature. */
	return KERN_SUCCESS;
}

static kern_return_t
sweet_amfi_query_boolean(const void *os_entitlements, const char *entitlement_name)
{
	return sweet_entitlements_bool(os_entitlements, entitlement_name) ? KERN_SUCCESS : KERN_DENIED;
}

static kern_return_t
sweet_amfi_query_boolean_with_proc(const proc_t proc, const char *entitlement_name)
{
	return sweet_amfi_query_boolean(sweet_proc_entitlements(proc), entitlement_name);
}

static kern_return_t
sweet_amfi_query_string(const void *os_entitlements,
    const char *entitlement_name, const char *entitlement_value)
{
	return sweet_entitlements_string(os_entitlements, entitlement_name, entitlement_value) ?
	       KERN_SUCCESS : KERN_DENIED;
}

static kern_return_t
sweet_amfi_query_string_with_proc(const proc_t proc,
    const char *entitlement_name, const char *entitlement_value)
{
	return sweet_amfi_query_string(sweet_proc_entitlements(proc), entitlement_name,
	           entitlement_value);
}

static kern_return_t
sweet_amfi_copy_object(const void *os_entitlements,
    const char *entitlement_name, void **entitlement_object)
{
	void *obj = sweet_entitlements_copy_object(os_entitlements, entitlement_name);
	if (entitlement_object) {
		*entitlement_object = obj;
	} else if (obj) {
		osobject_release(obj);
	}
	return obj ? KERN_SUCCESS : KERN_NOT_FOUND;
}

static kern_return_t
sweet_amfi_copy_object_with_proc(const proc_t proc,
    const char *entitlement_name, void **entitlement_object)
{
	return sweet_amfi_copy_object(sweet_proc_entitlements(proc), entitlement_name,
	           entitlement_object);
}

static const amfi_t sweet_amfi = {
	.OSEntitlements_invalidate = sweet_amfi_entitlements_invalidate,
	.OSEntitlements_asdict = sweet_amfi_entitlements_as_dict,
	.OSEntitlements_query = sweet_amfi_entitlements_query,
	.OSEntitlements_get_transmuted = sweet_amfi_entitlements_get_transmuted,
	.OSEntitlements_get_xml = sweet_amfi_entitlements_get_xml,
	/* CoreEntitlements is only used by the PMAP_CS code signing monitor. */
	.get_legacy_profile_exemptions = sweet_amfi_get_legacy_profile_exemptions,
	.get_udid = sweet_amfi_get_udid,
	.query_context_to_object = sweet_amfi_query_context_to_object,
	/* .TrustCache stays version 0: trust caches are unavailable without Image4. */
	.OSEntitlements = {
		.version = OSENTITLEMENTS_INTERFACE_VERSION,
		.adjustContextWithMonitor = sweet_amfi_adjust_with_monitor,
		.adjustContextWithoutMonitor = sweet_amfi_adjust_without_monitor,
		.queryEntitlementBoolean = sweet_amfi_query_boolean,
		.queryEntitlementBooleanWithProc = sweet_amfi_query_boolean_with_proc,
		.queryEntitlementString = sweet_amfi_query_string,
		.queryEntitlementStringWithProc = sweet_amfi_query_string_with_proc,
		.copyEntitlementAsOSObject = sweet_amfi_copy_object,
		.copyEntitlementAsOSObjectWithProc = sweet_amfi_copy_object_with_proc,
	},
};

__startup_func
static void
sweet_amfi_register(void)
{
	/*
	 * HAKIOS-AMFI-ENABLE: the kernel already has a stand-in interface.  miniamfi
	 * (libkern/amfi/miniamfi.c) registers at STARTUP_RANK_FIRST, and
	 * amfi_interface_register() panics ("AppleMobileFileIntegrity" interface already
	 * set) on a second registration -- that panic is what log12 showed.  Keep the
	 * interface that is already there; what this file must add is the MAC policy
	 * below (platform binaries on the root filesystem, entitlements attached).
	 */
	if (amfi != NULL) {
		printf("SWEET AMFI: interface already registered (miniamfi); built-in table not registered\n");
		return;
	}
	amfi_interface_register(&sweet_amfi);
	printf("SWEET AMFI: built-in interface registered (XML entitlements)\n");
}
STARTUP(EARLY_BOOT, STARTUP_RANK_MIDDLE, sweet_amfi_register);

/*
 * The signature reached this hook validated, so mark it CS_SIGNED like AMFI
 * does: exec copies the flag to the process, and csproc_get_blob() (csops
 * status, cdhash, platform and entitlement queries by process) ignores
 * processes without it. Every signed binary on the root filesystem is a
 * platform binary. New signatures (ubc_cs_blob_add passes its writable copy;
 * revalidation passes the read-only blob itself) get their entitlements here.
 */
static int
sweet_amfi_vnode_check_signature(struct vnode *vp, __unused struct label *label,
    __unused cpu_type_t cpu_type, struct cs_blob *cs_blob,
    unsigned int *cs_flags, __unused unsigned int *signer_type,
    __unused int flags, __unused unsigned int platform,
    __unused char **fatal_failure_desc, __unused size_t *fatal_failure_desc_len)
{
	mount_t mp = vnode_mount(vp);
	*cs_flags |= CS_SIGNED;
	if (mp != NULL && (vfs_flags(mp) & MNT_ROOTFS)) {
		*cs_flags |= CS_PLATFORM_BINARY;
	}
	if (cs_blob != cs_blob->csb_ro_addr && cs_blob->csb_entitlements == NULL) {
		sweet_amfi_attach_entitlements(cs_blob);
	}
	return 0;
}

/*
 * HAKIOS-SANDBOX (upstream 0050 + 0329): libsystem_sandbox calls __mac_syscall("Sandbox", op, arg).
 * Without a policy of that name every call fails with ENOPOLICY and launchd reports mach lookups as
 * "error = 159: Sandbox restriction" (backboardd cannot reach mobilegestalt or iohideventsystem;
 * tccd: "profile not found"). SWEET runs without a sandbox: operations succeed (checks allow,
 * profile init is accepted), and the operations that must return data -- container paths (op 4) and
 * extension issue/consume (ops 5/6) -- are answered here (upstream 0329), because tccd/plugins
 * otherwise die with "Failed to issue sandbox extension" / "plugin has invalid sandbox or container:
 * error 2 path ?". Boot-arg sweet_sb_ext=0 keeps the earlier ENOENT answers. The first 24 answers of
 * each kind are logged.
 */
static uint64_t sweet_sandbox_seen;

struct sweet_sb_issue {
	user_addr_t class_name;
	uint64_t type;                  /* 3 = generic */
	user_addr_t name;               /* a path or a service name, or 0 */
	uint64_t flags;
	user_addr_t token;              /* SWEET_SB_TOKEN bytes */
	int64_t pid;
	uint64_t extra;
};
struct sweet_sb_consume {
	user_addr_t token;
	uint64_t length;                /* with the NUL */
	user_addr_t handle;             /* int64_t */
};
struct sweet_sb_container {
	int64_t pid;
	uint64_t pidversion;
	user_addr_t path;
	uint64_t capacity;
	uint64_t by_token;              /* 1: the pid version must match */
};
#define SWEET_SB_TOKEN          0x800
static uint64_t sweet_sb_serial;
static uint32_t sweet_sb_logged;
static int sweet_sb_on = -1;

static bool
sweet_sb_ext(void)
{
	if (sweet_sb_on < 0) {
		int on = 1;
		(void)PE_parse_boot_argn("sweet_sb_ext", &on, sizeof(on));
		sweet_sb_on = on != 0;
	}
	return sweet_sb_on;
}

static void
sweet_sb_log(struct proc *p, const char *what, const char *detail, int error)
{
	if (sweet_sb_logged >= 24) {
		return;
	}
	sweet_sb_logged++;
	char name[32];
	proc_name(proc_pid(p), name, sizeof(name));
	printf("SWEET Sandbox: %s %s %s -> %d\n", name, what, detail, error);
}

static int
sweet_sandbox_issue(struct proc *p, user_addr_t arg)
{
	struct sweet_sb_issue a;
	char cls[128];
	size_t len = 0;
	int error = copyin(arg, &a, sizeof(a));
	if (!error) {
		error = copyinstr(a.class_name, cls, sizeof(cls), &len);
	}
	if (error) {
		sweet_sb_log(p, "issue", "(unreadable)", error);
		return error;
	}
	char *name = kalloc_data(MAXPATHLEN, Z_WAITOK | Z_ZERO);
	char *token = kalloc_data(SWEET_SB_TOKEN, Z_WAITOK | Z_ZERO);
	if (name == NULL || token == NULL) {
		error = ENOMEM;
	} else if (a.name && copyinstr(a.name, name, MAXPATHLEN, &len) != 0) {
		name[0] = 0;
	}
	if (!error) {
		const uint64_t serial = __atomic_add_fetch(&sweet_sb_serial, 1, __ATOMIC_RELAXED);
		uint64_t h = serial * 0x9e3779b97f4a7c15ull ^ (uint64_t)strlen(cls) << 48;
		uint64_t w[4];
		for (unsigned i = 0; i < 4; i++) {
			h ^= h >> 31;
			h *= 0xbf58476d1ce4e5b9ull;
			w[i] = h ^ (h >> 29);
		}
		int n = snprintf(token, SWEET_SB_TOKEN,
		    "%016llx%016llx%016llx%016llx;00;00000000;00000000;00000000;%016llx;%s;01;%08llx;%016llx;%s",
		    w[0], w[1], w[2], w[3], (unsigned long long)strlen(cls), cls, (unsigned long long)a.type,
		    (unsigned long long)serial, name);
		error = n <= 0 || n >= SWEET_SB_TOKEN ? ENAMETOOLONG : copyout(token, a.token, (size_t)n + 1);
	}
	sweet_sb_log(p, "issues", cls, error);
	if (name != NULL) {
		kfree_data(name, MAXPATHLEN);
	}
	if (token != NULL) {
		kfree_data(token, SWEET_SB_TOKEN);
	}
	return error;
}

static int
sweet_sandbox_consume(struct proc *p, user_addr_t arg)
{
	struct sweet_sb_consume a;
	int error = copyin(arg, &a, sizeof(a));
	if (!error) {
		const int64_t handle = (int64_t)__atomic_add_fetch(&sweet_sb_serial, 1, __ATOMIC_RELAXED);
		error = copyout(&handle, a.handle, sizeof(handle));
	}
	sweet_sb_log(p, "consumes", "a token", error);
	return error;
}

/* The value of CFFIXED_USER_HOME among the environment strings of exec's area (path, argv, environment). */
static int
sweet_sb_home(const char *s, size_t size, int argc, user_addr_t path, uint64_t capacity, char *found, size_t found_size)
{
	static const char key[] = "CFFIXED_USER_HOME=";
	size_t at = 0;
	if (argc < 0) {
		return ENOENT;
	}
	for (int i = 0; i <= argc; i++) {             /* the executable path, then argv */
		size_t len = at < size ? strnlen(s + at, size - at) : size;
		if (at + len >= size) {
			return ENOENT;
		}
		at += len + 1;
		while (i == 0 && at < size && s[at] == 0) {   /* the path is padded */
			at++;
		}
	}
	while (at < size) {
		size_t len = strnlen(s + at, size - at);
		if (at + len >= size) {
			break;
		}
		if (len > sizeof(key) - 1 && memcmp(s + at, key, sizeof(key) - 1) == 0) {
			const char *home = s + at + sizeof(key) - 1;
			const size_t bytes = len - (sizeof(key) - 1) + 1;
			if (home[0] != '/' || bytes > MAXPATHLEN) {
				return ENOENT;
			}
			strlcpy(found, home, found_size);
			return bytes > capacity ? ENAMETOOLONG : copyout(home, path, bytes);
		}
		at += len + 1;
	}
	return ENOENT;
}

static int
sweet_sandbox_container(struct proc *p, user_addr_t arg)
{
	struct sweet_sb_container a;
	char found[96] = "";
	int error = copyin(arg, &a, sizeof(a));
	if (error) {
		return error;
	}
	if (a.pid <= 0 || a.pid > INT_MAX) {
		return ESRCH;
	}
	proc_t target = proc_find((pid_t)a.pid);
	if (target == PROC_NULL) {
		return ESRCH;
	}
	if (a.by_token && (uint64_t)proc_pidversion(target) != a.pidversion) {
		proc_rele(target);
		return ESRCH;
	}
	char tname[32];
	proc_name((int)a.pid, tname, sizeof(tname));
	const user_addr_t top = target->user_stack;
	const size_t length = target->p_argslen;
	const int argc = target->p_argc;
	task_t task = proc_task(target);
	if (!top || !length || length > NCARGS + PAGE_SIZE || task == TASK_NULL) {
		proc_rele(target);
		sweet_sb_log(p, "container of", tname, ENOENT);
		return ENOENT;
	}
	task_reference(task);
	proc_rele(target);
	vm_map_t map = get_task_map_reference(task);
	task_deallocate(task);
	if (map == VM_MAP_NULL) {
		return ENOENT;
	}
	const vm_size_t span = vm_map_round_page(length, vm_map_page_mask(map));
	vm_offset_t buffer = 0;
	vm_map_copy_t copy = VM_MAP_COPY_NULL;
	if (top < span) {
		error = EIO;
	} else if (kmem_alloc(kernel_map, &buffer, span, KMA_DATA | KMA_ZERO, VM_KERN_MEMORY_BSD) != KERN_SUCCESS) {
		buffer = 0;
		error = ENOMEM;
	} else if (vm_map_copyin(map, top - span, span, FALSE, &copy) != KERN_SUCCESS) {
		error = EIO;
	} else if (vm_map_copy_overwrite(kernel_map, buffer, copy, span, FALSE) != KERN_SUCCESS) {
		error = EIO;
	} else {
		copy = VM_MAP_COPY_NULL;        /* the overwrite took it */
		error = sweet_sb_home((const char *)(buffer + span - length), length, argc, a.path, a.capacity, found,
		    sizeof(found));
	}
	if (copy != VM_MAP_COPY_NULL) {
		vm_map_copy_discard(copy);
	}
	if (buffer) {
		kmem_free(kernel_map, buffer, span);
	}
	vm_map_deallocate(map);
	char detail[140];
	snprintf(detail, sizeof(detail), "%s: %s", tname, found[0] ? found : "none");
	sweet_sb_log(p, "container of", detail, error);
	return error;
}

static int
sweet_sandbox_syscall(struct proc *p, int call, user_addr_t arg)
{
	if (call >= 0 && call < 64 && !(sweet_sandbox_seen & (1ULL << call))) {
		sweet_sandbox_seen |= 1ULL << call;
		char name[32];
		proc_name(proc_pid(p), name, sizeof(name));
		printf("SWEET Sandbox: %s op %d\n", name, call);
	}
	if ((call == 4 || call == 5 || call == 6) && sweet_sb_ext()) {
		/* upstream 0329 */
		return call == 4 ? sweet_sandbox_container(p, arg) : call == 5 ? sweet_sandbox_issue(p, arg) :
		       sweet_sandbox_consume(p, arg);
	}
	switch (call) {
	case 4:         /* container path (audit token / pid) */
	case 5:         /* extension issue */
	case 6:         /* extension consume */
	case 0x43:      /* container expected */
		return ENOENT;
	default:
		return 0;
	}
}

static const struct mac_policy_ops sweet_sandbox_mac_ops = {
	.mpo_policy_syscall = sweet_sandbox_syscall,
};

static struct mac_policy_conf sweet_sandbox_mac_conf = {
	.mpc_name = "Sandbox",
	.mpc_fullname = "SWEET permissive sandbox stand-in",
	.mpc_ops = &sweet_sandbox_mac_ops,
};

static mac_policy_handle_t sweet_sandbox_mac_handle;

static const struct mac_policy_ops sweet_amfi_mac_ops = {
	.mpo_vnode_check_signature = sweet_amfi_vnode_check_signature,
};

static struct mac_policy_conf sweet_amfi_mac_conf = {
	.mpc_name = "SWEET AMFI",
	.mpc_fullname = "SWEET built-in Mobile File Integrity",
	.mpc_ops = &sweet_amfi_mac_ops,
};

static mac_policy_handle_t sweet_amfi_mac_handle;

/* Called from bsd_init once MAC policies can register, before any exec. */
void sweet_amfi_policy_register(void);

void
sweet_amfi_policy_register(void)
{
	int error = mac_policy_register(&sweet_amfi_mac_conf, &sweet_amfi_mac_handle, NULL);
	printf("SWEET AMFI: platform binary policy %s (%d)\n",
	    error ? "NOT registered" : "registered", error);
	error = mac_policy_register(&sweet_sandbox_mac_conf, &sweet_sandbox_mac_handle, NULL);
	printf("SWEET Sandbox: permissive policy %s (%d)\n",
	    error ? "NOT registered" : "registered", error);
}
#endif /* ARM64_BOARD_CONFIG_SWEET */
'''

SWEET_ENTITLEMENTS = r'''/*
 * Entitlements for the SWEET built-in AMFI interface (bsd/kern/sweet_amfi.c).
 *
 * Apple's AMFI keeps a CoreEntitlements context per code signature; that
 * library is closed. Here each signature with an XML entitlements blob gets
 * a SweetEntitlements object: the blob parsed into an OSDictionary (the
 * representation IOKit and the kernel KPIs hand out) plus the original XML,
 * which csops(CS_OPS_ENTITLEMENTS_BLOB) returns. The blob was already
 * checked against the code directory by csblob_get_entitlements().
 */
#include <pexpert/arm64/board_config.h>

#if 1 /* HAKIOS-AMFI-ENABLE: build the provider on this board too */
#include <IOKit/IOLib.h>
#include <libkern/c++/OSArray.h>
#include <libkern/c++/OSBoolean.h>
#include <libkern/c++/OSDictionary.h>
#include <libkern/c++/OSString.h>
#include <libkern/c++/OSUnserialize.h>
#include <kern/cs_blobs.h>

class SweetEntitlements : public OSObject {
	OSDeclareDefaultStructors(SweetEntitlements);

public:
	OSDictionary *dict;
	CS_GenericBlob *xml;            /* the signature's blob, header included */
	size_t xml_len;

	bool init(void) APPLE_KEXT_OVERRIDE;
	void free(void) APPLE_KEXT_OVERRIDE;
};

OSDefineMetaClassAndStructors(SweetEntitlements, OSObject);

bool
SweetEntitlements::init(void)
{
	return OSObject::init();
}

void
SweetEntitlements::free(void)
{
	OSSafeReleaseNULL(dict);
	if (xml) {
		kfree_data(xml, xml_len);
		xml = NULL;
	}
	OSObject::free();
}

static SweetEntitlements *
sweet_ent(const void *obj)
{
	return OSDynamicCast(SweetEntitlements, (OSObject *)(uintptr_t)obj);
}

extern "C" {
/* Parsed entitlements for one XML blob (header included), or NULL. Retained. */
void *
sweet_entitlements_create(const CS_GenericBlob *blob, size_t blob_len)
{
	if (blob == NULL || blob_len <= sizeof(CS_GenericBlob) ||
	    ntohl(blob->magic) != CSMAGIC_EMBEDDED_ENTITLEMENTS ||
	    ntohl(blob->length) != blob_len) {
		return NULL;
	}

	/* OSUnserializeXML needs a terminating NUL inside the buffer. */
	size_t text_len = blob_len - sizeof(CS_GenericBlob);
	char *text = (char *)kalloc_data(text_len + 1, Z_WAITOK);
	if (text == NULL) {
		return NULL;
	}
	memcpy(text, blob->data, text_len);
	text[text_len] = '\0';
	OSObject *parsed = OSUnserializeXML(text, text_len + 1);
	kfree_data(text, text_len + 1);

	OSDictionary *dict = OSDynamicCast(OSDictionary, parsed);
	if (dict == NULL) {
		OSSafeReleaseNULL(parsed);
		return NULL;
	}

	SweetEntitlements *ent = OSTypeAlloc(SweetEntitlements);
	CS_GenericBlob *xml = (CS_GenericBlob *)kalloc_data(blob_len, Z_WAITOK);
	if (ent == NULL || !ent->init() || xml == NULL) {
		OSSafeReleaseNULL(ent);
		if (xml) {
			kfree_data(xml, blob_len);
		}
		dict->release();
		return NULL;
	}
	memcpy(xml, blob, blob_len);
	ent->dict = dict;
	ent->xml = xml;
	ent->xml_len = blob_len;
	return ent;
}

/* The entitlements as an OSDictionary. Retained. */
void *
sweet_entitlements_copy_dict(const void *obj)
{
	SweetEntitlements *ent = sweet_ent(obj);
	if (ent == NULL) {
		return NULL;
	}
	ent->dict->retain();
	return ent->dict;
}

/* A kalloc_data copy of the XML blob; the caller frees it (blob length). */
bool
sweet_entitlements_copy_xml(const void *obj, CS_GenericBlob **out)
{
	SweetEntitlements *ent = sweet_ent(obj);
	if (ent == NULL) {
		return false;
	}
	CS_GenericBlob *copy = (CS_GenericBlob *)kalloc_data(ent->xml_len, Z_WAITOK);
	if (copy == NULL) {
		return false;
	}
	memcpy(copy, ent->xml, ent->xml_len);
	*out = copy;
	return true;
}

/* name is true (a boolean entitlement). */
bool
sweet_entitlements_bool(const void *obj, const char *name)
{
	SweetEntitlements *ent = sweet_ent(obj);
	return ent != NULL && ent->dict->getObject(name) == kOSBooleanTrue;
}

/* name is the string value, or an array containing it. */
bool
sweet_entitlements_string(const void *obj, const char *name, const char *value)
{
	SweetEntitlements *ent = sweet_ent(obj);
	if (ent == NULL || value == NULL) {
		return false;
	}
	OSObject *v = ent->dict->getObject(name);
	OSString *s = OSDynamicCast(OSString, v);
	if (s != NULL) {
		return s->isEqualTo(value);
	}
	OSArray *a = OSDynamicCast(OSArray, v);
	for (unsigned int i = 0; a != NULL && i < a->getCount(); i++) {
		s = OSDynamicCast(OSString, a->getObject(i));
		if (s != NULL && s->isEqualTo(value)) {
			return true;
		}
	}
	return false;
}

/* Number of entitlements. */
unsigned int
sweet_entitlements_count(const void *obj)
{
	SweetEntitlements *ent = sweet_ent(obj);
	return ent != NULL ? ent->dict->getCount() : 0;
}

/* The value of name, or NULL. Retained. */
void *
sweet_entitlements_copy_object(const void *obj, const char *name)
{
	SweetEntitlements *ent = sweet_ent(obj);
	OSObject *v = ent != NULL ? ent->dict->getObject(name) : NULL;
	if (v != NULL) {
		v->retain();
	}
	return v;
}
}
#endif /* SWEET */
'''


VFSINIT_ANCHOR = '\tbsd_init_kprintf("calling vfsinit\\n");\n\tvfsinit();\n'

VFSINIT_CALL = (
    "\n\t/*\n"
    "\t * HAKIOS-AMFI-ENABLE: register the built-in AMFI MAC policy here, after vfsinit() and\n"
    "\t * before any exec.  The reference port does this from a board_config guard; this board\n"
    "\t * (BCM2837/HAKIOS) does not define it, so the call is unconditional and the guard block\n"
    "\t * 0035 inserted (which fuzz landed inside a comment) is removed above.\n"
    "\t */\n"
    "\textern void sweet_amfi_policy_register(void);\n"
    "\tsweet_amfi_policy_register();\n")

# the block 0035 inserts into bsd_init.c, as patch(1) writes it (fuzz only changes where it
# lands; the added lines themselves are verbatim)
BAD_BSDINIT_BLOCK = (
    "#if defined(ARM64_BOARD_CONFIG_SWEET)\n"
    "\t/* AMFI's MAC policy is built in on SWEET (bsd/kern/sweet_amfi.c). */\n"
    "\textern void sweet_amfi_policy_register(void);\n"
    "\tsweet_amfi_policy_register();\n"
    "#endif\n")


def preproc_balance(text):
    opens = closes = 0
    for line in text.splitlines():
        s = line.lstrip()
        if s.startswith(("#if", "#ifdef", "#ifndef")):
            opens += 1
        elif s.startswith("#endif"):
            closes += 1
    return opens, closes


def main(root):
    root = pathlib.Path(root)
    problems = []

    for needed in ("bsd/kern/bsd_init.c", "bsd/kern/kern_exec.c", "bsd/conf/files",
                   "iokit/conf/files.arm64"):
        if not (root / needed).exists():
            problems.append("missing source file: " + needed)
    if problems:
        for p in problems:
            print("patch-amfi-enable: MISS " + p)
        return 1
    (root / "iokit/Kernel/arm").mkdir(parents=True, exist_ok=True)

    # ---- 1) the two sources, exactly as the reference has them, guard removed -------------
    (root / "bsd/kern/sweet_amfi.c").write_text(SWEET_AMFI)
    (root / "iokit/Kernel/arm/SweetEntitlements.cpp").write_text(SWEET_ENTITLEMENTS)

    # ---- 2) bsd_init.c: undo the misplaced guard block, insert the call after vfsinit ------
    init = root / "bsd/kern/bsd_init.c"
    if not init.exists():
        print("patch-amfi-enable: MISS bsd/kern/bsd_init.c")
        return 1
    text = init.read_text(errors="surrogateescape")
    removed = text.count(BAD_BSDINIT_BLOCK)
    if removed:
        text = text.replace(BAD_BSDINIT_BLOCK, "", removed)
    if text.count(VFSINIT_CALL) == 1:
        print("patch-amfi-enable: bsd_init.c: call already inserted, not adding it again")
    else:
        leftover = text.count("sweet_amfi_policy_register")
        if leftover:
            problems.append("bsd_init.c: %d unexpected sweet_amfi_policy_register occurrence(s) left"
                            % leftover)
        if text.count(VFSINIT_ANCHOR) != 1:
            problems.append("bsd_init.c: vfsinit anchor found %d times"
                            % text.count(VFSINIT_ANCHOR))
        else:
            text = text.replace(VFSINIT_ANCHOR, VFSINIT_ANCHOR + VFSINIT_CALL, 1)
    opens, closes = preproc_balance(text)
    if opens != closes:
        problems.append("bsd_init.c: preprocessor balance %d open / %d close" % (opens, closes))
    init.write_text(text, errors="surrogateescape")
    print("patch-amfi-enable: bsd_init.c: removed %d misplaced guard block(s), balance %d/%d, "
          "call inserted after vfsinit()" % (removed, opens, closes))

    # ---- 3) both source lists -----------------------------------------------------------------
    conf = root / "bsd/conf/files"
    ct = conf.read_text(errors="surrogateescape")
    if "bsd/kern/sweet_amfi.c" not in ct:
        anchor = "bsd/kern/kern_cs.c\t\tstandard\n"
        if ct.count(anchor) == 1:
            ct = ct.replace(anchor, anchor + "bsd/kern/sweet_amfi.c\t\tstandard\n", 1)
        else:
            # the conf lists are unordered; appending is the safe fallback
            if not ct.endswith("\n"):
                ct += "\n"
            ct += "bsd/kern/sweet_amfi.c\t\tstandard\n"
            print("patch-amfi-enable: bsd/conf/files: appended the sweet_amfi.c line")
        conf.write_text(ct, errors="surrogateescape")
    conf_ok = "bsd/kern/sweet_amfi.c" in conf.read_text(errors="surrogateescape")

    iokit = root / "iokit/conf/files.arm64"
    it = iokit.read_text(errors="surrogateescape")
    if "SweetEntitlements.cpp" not in it:
        if not it.endswith("\n"):
            it += "\n"
        it += "iokit/Kernel/arm/SweetEntitlements.cpp                           optional iokitcpp\n"
        iokit.write_text(it, errors="surrogateescape")
    iokit_ok = "SweetEntitlements.cpp" in iokit.read_text(errors="surrogateescape")

    if not conf_ok:
        problems.append("bsd/conf/files: bsd/kern/sweet_amfi.c not listed")
    if not iokit_ok:
        problems.append("iokit/conf/files.arm64: SweetEntitlements.cpp not listed")

    # ---- 4) verify the AMFI source itself -----------------------------------------------------
    amfi_text = (root / "bsd/kern/sweet_amfi.c").read_text(errors="surrogateescape")
    ent_text = (root / "iokit/Kernel/arm/SweetEntitlements.cpp").read_text(errors="surrogateescape")
    checks = [
        ("sweet_amfi.c: no SWEET board guard",
         "#if defined(ARM64_BOARD_CONFIG_SWEET)" not in amfi_text),
        ("sweet_amfi.c: policy provider", "sweet_amfi_policy_register" in amfi_text),
        ("sweet_amfi.c: platform binary marking", "CS_PLATFORM_BINARY" in amfi_text),
        ("sweet_amfi.c: signed marking", "CS_SIGNED" in amfi_text),
        ("sweet_amfi.c: MAC policy registration", "mac_policy_register" in amfi_text),
        ("sweet_amfi.c: no duplicate interface registration",
         "if (amfi != NULL)" in amfi_text
         and "interface already registered (miniamfi)" in amfi_text),
        ("SweetEntitlements.cpp: no SWEET guard", "#if defined(SWEET)" not in ent_text),
        ("SweetEntitlements.cpp: provider",
         "sweet_entitlements_create" in ent_text),
    ]
    for label, ok in checks:
        if not ok:
            problems.append("check failed: " + label)

    if problems:
        for p in problems:
            print("patch-amfi-enable: MISS " + p)
        print("patch-amfi-enable: %d problem(s); kernel source left as patched" % len(problems))
        return 1

    init_text = init.read_text(errors="surrogateescape")
    print("patch-amfi-enable: sweet_amfi.c %d bytes, SweetEntitlements.cpp %d bytes, "
          "bsd_init.c call=%d, conf entry=%s, iokit entry=%s"
          % (len(amfi_text), len(ent_text), init_text.count("sweet_amfi_policy_register();"),
             conf_ok, iokit_ok))
    print("patch-amfi-enable: built-in AMFI (platform binaries on the root filesystem) enabled")
    return 0


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        raise SystemExit(2)
    raise SystemExit(main(sys.argv[1]))
