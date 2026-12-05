#!/usr/bin/env python3
"""patch-kernel-applog-filter.py -- make applog_name also filter the stderr redirection.

hakios's bring-up argument applog=1 redirects every program's standard output/error from
/dev/null to /dev/console (kern_exec.c, exec_applog_path), which drowns the kernel log and
slows userland down by ~50% -- and applog_name= only adds OS_ACTIVITY_DT_MODE to the named
programs (exec_applog_oslog), it does not limit the redirection.  To read one process's fatal
error (lsd, SpringBoard) without the flood, the name list must gate the redirection too.

This adds exec_applog_named() (the list match moved out of exec_applog_oslog), makes
exec_applog_path() take the image_params and redirect only when applog=2, or no list is set, or
the program's file name begins with a listed name.  With `applog=1 applog_name=lsd,SpringBoard`
the boot keeps its normal speed and those programs' stderr still reaches the console.

    python3 ci/patch-kernel-applog-filter.py <xnu source dir>

Exit: 0 applied (or already applied), 1 MISS, 2 usage.
"""
import pathlib
import sys

MARK = "HAKIOS-APPLOG-FILTER"

OLD_FN = """static bool
exec_applog_oslog(struct image_params *imgp)
{
	const char *name, *p = exec_applog_name;

	if (exec_applog >= 2) {
		return true;
	}
	if (exec_applog == 0 || *p == 0 || imgp->ip_ndp == NULL) {
		return false;
	}
	name = imgp->ip_ndp->ni_cnd.cn_nameptr;
	while (*p != 0) {
		const char *word = p;

		while (*p != 0 && *p != ',') {
			p++;
		}
		if (p != word && (size_t)(p - word) <= imgp->ip_ndp->ni_cnd.cn_namelen && strncmp(word, name, (size_t)(p - word)) == 0) {
			return true;
		}
		if (*p == ',') {
			p++;
		}
	}
	return false;
}

static const char *
exec_applog_path(int fd, const char *path)
{
	if (exec_applog && (fd == 1 || fd == 2) && strcmp(path, "/dev/null") == 0) {
		return "/dev/console";
	}
	return path;
}
"""

NEW_FN = """/* HAKIOS-APPLOG-FILTER: the applog_name list, as a predicate both the os_log environment and the
 * stderr redirection use: only the programs it names get either, so a targeted applog=1 does not
 * slow the boot by putting every daemon's stderr on the console. */
static bool
exec_applog_named(struct image_params *imgp)
{
	const char *name, *p = exec_applog_name;

	if (*p == 0 || imgp->ip_ndp == NULL) {
		return false;
	}
	name = imgp->ip_ndp->ni_cnd.cn_nameptr;
	while (*p != 0) {
		const char *word = p;

		while (*p != 0 && *p != ',') {
			p++;
		}
		if (p != word && (size_t)(p - word) <= imgp->ip_ndp->ni_cnd.cn_namelen && strncmp(word, name, (size_t)(p - word)) == 0) {
			return true;
		}
		if (*p == ',') {
			p++;
		}
	}
	return false;
}

static bool
exec_applog_oslog(struct image_params *imgp)
{
	if (exec_applog >= 2) {
		return true;
	}
	if (exec_applog == 0) {
		return false;
	}
	return exec_applog_named(imgp);
}

static const char *
exec_applog_path(struct image_params *imgp, int fd, const char *path)
{
	if (exec_applog && (fd == 1 || fd == 2) && strcmp(path, "/dev/null") == 0) {
		if (exec_applog < 2 && *exec_applog_name != 0 && !exec_applog_named(imgp)) {
			return path;
		}
		return "/dev/console";
	}
	return path;
}
"""

OLD_CALL = "CAST_USER_ADDR_T(exec_applog_path(psfa->psfaa_filedes, psfa->psfaa_openargs.psfao_path)),"
NEW_CALL = "CAST_USER_ADDR_T(exec_applog_path(imgp, psfa->psfaa_filedes, psfa->psfaa_openargs.psfao_path)),"


def main() -> int:
    root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else ".")
    src = next(iter(root.rglob("kern_exec.c")), None)
    if src is None:
        print("patch-kernel-applog-filter: no kern_exec.c under %s" % root)
        return 1
    text = src.read_text(encoding="utf-8", errors="surrogateescape")
    if MARK in text:
        print("patch-kernel-applog-filter: already applied")
        return 0
    if text.count(OLD_FN) != 1:
        print("patch-kernel-applog-filter: MISS functions (%d)" % text.count(OLD_FN))
        return 1
    if text.count(OLD_CALL) != 1:
        print("patch-kernel-applog-filter: MISS call site (%d)" % text.count(OLD_CALL))
        return 1
    text = text.replace(OLD_FN, NEW_FN, 1)
    text = text.replace(OLD_CALL, NEW_CALL, 1)
    src.write_text(text, encoding="utf-8", errors="surrogateescape")
    print("patch-kernel-applog-filter: applog_name gates the stderr redirection too")
    return 0


if __name__ == "__main__":
    sys.exit(main())
