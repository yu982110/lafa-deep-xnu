#!/usr/bin/env python3
"""HAKIOS-CRASHSTOP: stop a program that has crashed N times this boot from being restarted.

Port of data-a-live patch 0274 ("sweetcrashstop", default 3, 0 off).  Upstream added it because
daemons that crash on their hardware (no Bluetooth, no FairPlay, no baseband) were respawned by
launchd forever; the same is happening here with tccd / lockdownd / MobileGestaltHelper, which
die within milliseconds on every spawn (rv 133) and flood the boot.  A program that reaches the
limit is not started again until the next boot; launchd's spawn then fails with EACCES like any
other refused exec, and its own retry limiter takes it out of the rotation.

Never stopped (upstream's list): the programs without which the phone is not usable.

Implementation is upstream's: a small name/count table in bsd/kern/kern_exec.c, a check early in
exec_activate_image(), and the counting in bsd/kern/kern_exit.c where Crash Reporter is told a
process died by a crashing signal.

    python3 ci/patch-kernel-crashstop.py <xnu tree>
"""
import pathlib
import sys

MARK = "HAKIOS-CRASHSTOP"

FUNCS = r'''/* @MARK@: port of data-a-live 0274 (sweetcrashstop) */
extern void loader_log_line(const char *line);
#define HAKIOS_CRASH_SLOTS 48
static LCK_MTX_DECLARE(hakios_crash_lock, &proc_lck_grp);
static struct {
	char name[MAXCOMLEN + 1];
	uint32_t n;
	bool stopped;
} hakios_crashes[HAKIOS_CRASH_SLOTS];
static int hakios_crash_limit = -1;
static const char *const hakios_crash_keep[] = {"launchd", "SpringBoard", "backboardd", "runningboardd",
	"logd", "notifyd", "configd", "securityd", "keybagd", "ReportCrash", "mediaserverd", "audiomxd",
	"lsd", "installd", "UserEventAgent", "cfprefsd", "containermanager"};

static int
hakios_crash_limit_get(void)
{
	if (hakios_crash_limit < 0) {
		int n = 3;
		(void)PE_parse_boot_argn("sweetcrashstop", &n, sizeof(n));
		hakios_crash_limit = n < 0 ? 0 : n;
	}
	return hakios_crash_limit;
}

void
hakios_crash_count(const char *name)
{
	const int limit = hakios_crash_limit_get();
	if (!limit || name == NULL || !name[0]) {
		return;
	}
	for (unsigned k = 0; k < sizeof(hakios_crash_keep) / sizeof(hakios_crash_keep[0]); k++) {
		if (strncmp(name, hakios_crash_keep[k], MAXCOMLEN) == 0) {
			return;
		}
	}
	lck_mtx_lock(&hakios_crash_lock);
	unsigned i = 0;
	for (; i < HAKIOS_CRASH_SLOTS && hakios_crashes[i].name[0]; i++) {
		if (strncmp(hakios_crashes[i].name, name, MAXCOMLEN) == 0) {
			break;
		}
	}
	if (i < HAKIOS_CRASH_SLOTS) {
		if (!hakios_crashes[i].name[0]) {
			strlcpy(hakios_crashes[i].name, name, sizeof(hakios_crashes[i].name));
		}
		if (++hakios_crashes[i].n == (uint32_t)limit) {
			hakios_crashes[i].stopped = true;
			{
		char crashline[120];
		snprintf(crashline, sizeof(crashline),
		    "CRASH %s: %u crashes this boot, not started again (sweetcrashstop)\n",
		    hakios_crashes[i].name, hakios_crashes[i].n);
		loader_log_line(crashline);
	}
		}
	}
	lck_mtx_unlock(&hakios_crash_lock);
}

/* basename without allocation */
static const char *
hakios_exec_name(const char *path)
{
	const char *slash = path ? strrchr(path, '/') : NULL;
	return slash ? slash + 1 : path;
}

/* HAKIOS-CRASHSTOP-SINK (port of data-a-live 0330): a program this patch stopped is run as the
 * sink instead of being refused: /usr/libexec/pandora_sink checks in the launchd job's Mach
 * services and answers every request at once, so the clients get an error instead of waiting.
 * sweetsink=0 turns the substitution off (refusal only); absent/1 is on. */
#define IMGPF_HAKIOS_SINK	0x00010000	/* unused image_params flag on this tree */
#define HAKIOS_SINK_PATH	"/usr/libexec/pandora_sink"
static int hakios_sink_mode = -1;
static unsigned hakios_sink_logged;

static int
hakios_sink_mode_get(void)
{
	if (hakios_sink_mode < 0) {
		int mode = 1;
		(void)PE_parse_boot_argn("sweetsink", &mode, sizeof(mode));
		hakios_sink_mode = mode;
	}
	return hakios_sink_mode;
}

static bool
hakios_sink_usable(void)
{
	vnode_t vp = NULLVP;
	if (hakios_sink_mode_get() <= 0) {
		return false;
	}
	if (vnode_lookup(HAKIOS_SINK_PATH, 0, &vp, vfs_context_current()) != 0) {
		return false;
	}
	vnode_put(vp);
	return true;
}

static void
hakios_sink_note(const char *name, int pid)
{
	if (hakios_sink_logged < 16) {
		hakios_sink_logged++;
		loader_log_line("HAKIOS-SINK: a crash-stopped program runs as pandora_sink\n");
		(void)name;
		(void)pid;
	}
}

static bool
hakios_crash_stopped(const char *name)
{
	bool stopped = false;
	if (!name || !hakios_crash_limit_get()) {
		return false;
	}
	lck_mtx_lock(&hakios_crash_lock);
	for (unsigned i = 0; i < HAKIOS_CRASH_SLOTS && hakios_crashes[i].name[0]; i++) {
		if (hakios_crashes[i].stopped && strncmp(hakios_crashes[i].name, name, MAXCOMLEN) == 0) {
			stopped = true;
			break;
		}
	}
	lck_mtx_unlock(&hakios_crash_lock);
	return stopped;
}

'''.replace("@MARK@", MARK)

EXEC_HOOK = (
    "\t/* " + MARK + ": a program that crashed too often this boot runs the sink in its place */\n"
    "\tif (hakios_crash_stopped(hakios_exec_name(excpath)) &&\n"
    "\t    strncmp(hakios_exec_name(excpath), \"pandora_sink\", sizeof(\"pandora_sink\")) != 0) {\n"
    "\t\tloader_log_line(\"HAKIOS-SINK: stopped program re-exec\\n\");\n"
    "\t\tif (hakios_sink_usable()) {\n"
    "\t\t\tconst char *sink = HAKIOS_SINK_PATH;\n"
    "\t\t\thakios_sink_note(excpath, proc_getpid(p));\n"
    "\t\t\timgp->ip_flags |= IMGPF_HAKIOS_SINK;\n"
    "\t\t\texec_reset_save_path(imgp);\n"
    "\t\t\terror = exec_save_path(imgp, CAST_USER_ADDR_T(sink), UIO_SYSSPACE, &excpath);\n"
    "\t\t\tif (error) {\n"
    "\t\t\t\tgoto bad_notrans;\n"
    "\t\t\t}\n"
    "\t\t} else {\n"
    "\t\t\tloader_log_line(\"HAKIOS-SINK: file missing, refusing\\n\");\n"
    "\t\t\tprintf(\"exec %s refused: crash-stopped this boot\\n\", excpath);\n"
    "\t\t\terror = EACCES;\n"
    "\t\t\tgoto bad_notrans;\n"
    "\t\t}\n"
    "\t}\n\n"
)

EXEC_ANCHOR = "\t/* Use excpath, which contains the copyin-ed exec path */\n"

EXIT_ANCHOR = "proc_prepareexit(proc_t p, int rv, boolean_t perf_notify)\n{\n"
EXIT_HOOK = (
    "\t/* " + MARK + ": count any crash-signal death, whatever path reports it */\n"
    "\t{\n"
    "\t\textern void hakios_crash_count(const char *);\n"
    "\t\tif (WIFSIGNALED(rv) && _proc_is_crashing_signal(WTERMSIG(rv))) {\n"
    "\t\t\thakios_crash_count(p->p_comm);\n"
    "\t\t}\n"
    "\t}\n"
)


def find(root: pathlib.Path, rel: str) -> pathlib.Path | None:
    p = root / rel
    if p.exists():
        return p
    hits = list(root.rglob(rel))
    return hits[0] if hits else None


def main() -> int:
    root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "xnu")
    ok = True

    f = find(root, "bsd/kern/kern_exec.c")
    if f is None:
        print("patch-crashstop: MISS bsd/kern/kern_exec.c")
        return 1
    t = f.read_text(encoding="utf-8", errors="replace")
    if MARK in t:
        print("patch-crashstop: already applied")
    else:
        anchor = "static int exec_activate_image(struct image_params *imgp);\n"
        if anchor not in t:
            print("patch-crashstop: MISS forward-declaration anchor")
            ok = False
        else:
            t = t.replace(anchor, FUNCS + anchor, 1)
            if EXEC_ANCHOR not in t:
                print("patch-crashstop: MISS exec hook anchor")
                ok = False
            else:
                t = t.replace(EXEC_ANCHOR, EXEC_HOOK + EXEC_ANCHOR, 1)
            f.write_text(t, encoding="utf-8")
            print("patch-crashstop: crash-stop table + exec refusal added")

    g = find(root, "bsd/kern/kern_exit.c")
    if g is None:
        print("patch-crashstop: MISS bsd/kern/kern_exit.c")
        return 1
    t2 = g.read_text(encoding="utf-8", errors="replace")
    if MARK in t2:
        print("patch-crashstop: exit counting already applied")
    else:
        if EXIT_ANCHOR not in t2:
            print("patch-crashstop: MISS EXC_CRASH notify anchor")
            ok = False
        else:
            t2 = t2.replace(EXIT_ANCHOR, EXIT_ANCHOR + EXIT_HOOK, 1)
            g.write_text(t2, encoding="utf-8")
            print("patch-crashstop: unsigned-crash counting at proc_prepareexit entry + ring logging")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
