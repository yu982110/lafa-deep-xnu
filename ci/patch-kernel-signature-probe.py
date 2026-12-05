#!/usr/bin/env python3
"""HAKIOS-LAFA: 回答"我们到底验不验共享缓存签名"。

先给静态结论（本仓 bsd/kern/kern_minimac.c，不用上机就能读出来）：

  miniamfi_vnode_check_signature() 是内核里唯一一个"准不准这段签名"的问答点
  （mpo_vnode_check_signature）。它现在写的是：

      if (cs_blob == NULL) return 0;          /* 连 blob 都没有：也放行 */
      *cs_flags |= CS_SIGNED;
      if (*cs_flags & CS_ADHOC) *cs_flags |= CS_PLATFORM_BINARY;
      return 0;

  也就是说：**内核会问、但一律答应，不比对任何哈希、不查 trust cache、不看证书链。**
  能卡住的只有"Mach-O 里的签名 blob 解不解得开"，不是"签名对不对"。
  所以 dyld 共享缓存（以及任何我们塞进去的 plist.sig / 签名）在这里不会因为内容被改而失败。

  这一个结论值得用一行日志确认，因为静态读法和实际编译进去的分支可能不同（编译开关、
  另一份 miniamfi、或者树里还有第二份 MAC 策略）。本脚本就做这件事：插打印，不改逻辑。

三个插点（能插几个插几个，插不到的会明说，不假装）：

  1. bsd/kern/kern_exec.c —— load_machfile 成功之后：每次 exec 一行，带 csflags
     （锚点和 ci/patch-kernel-proctrace.py 用的是同一个，已验证存在）
  2. bsd/kern/kern_minimac.c —— miniamfi_vnode_check_signature 入口：每次"问签名"一行，
     打印"accepted, nothing verified"，这是直接回答"验不验"
  3. bsd/kern/kern_sharedregion.c（若存在）—— 共享缓存映射入口一行，只报"开始映射"，
     不下结论；它前后有没有第 2 类的行，才是结论。

日志怎么读：

  * 只看到 `sigprobe: shared_region mapping begins`，没有 `sigprobe: signature check`
      → 共享缓存根本不走签名检查（这条最可能，也是我们想要的）
  * 两者都出现，而且 check 行写着 accepted
      → 问了，但我们的策略一律接受：等于不验
  * check 行里 blob 后面是 no 却仍然 accepted
      → 连解不开的签名都放行，比上面更宽
  * exec 行里 signed/platform 一直是 0
      → 连 CS_SIGNED 都没设上，AMFI 那条路径没跑到（那就要看 libkern/amfi 的 miniamfi）

用法：
    python3 patch-kernel-signature-probe.py <xnu 源码树> [--check]

幂等：插过的树再跑是 no-op（按标记判断）。找不到锚点只报错，不猜位置。
"""
import re
import sys
from pathlib import Path

MARK = "HAKIOS-LAFA-SIGPROBE"

EXEC_ANCHOR = "lret = load_machfile(imgp, mach_header, thread, &map, &load_result);"
EXEC_INSERT = """
	/* {mark}: every exec that got past load_machfile, with the code signing flags it carries.
	 * No claim about what was verified -- that is what the miniamfi probe below answers. */
	{{
		static uint64_t lafa_sig_probe_execs;
		const char *lafa_probe_path = (imgp->ip_ndp != NULL) ? imgp->ip_ndp->ni_cnd.cn_nameptr : "?";
		uint32_t lafa_probe_cs = p->p_csflags;

		lafa_sig_probe_execs++;
		if (lafa_sig_probe_execs <= 24 || (lafa_sig_probe_execs % 64) == 0) {{
			printf("sigprobe: exec #%llu %s[%d] %s csflags 0x%x (signed %d, platform %d)\\n",
			    (unsigned long long)lafa_sig_probe_execs, p->p_comm, proc_getpid(p), lafa_probe_path,
			    lafa_probe_cs, (lafa_probe_cs & 0x1) != 0, (lafa_probe_cs & 0x8) != 0);
		}}
	}}
"""

SIG_FUNC = "miniamfi_vnode_check_signature"
SIG_INSERT = """
	/* {mark}: the kernel is asking whether this signature is acceptable. The answer below is
	 * always yes; printing it is how we learn whether the question is asked at all. */
	{{
		static uint64_t lafa_sig_checks;
		lafa_sig_checks++;
		if (lafa_sig_checks <= 16 || (lafa_sig_checks % 512) == 0) {{
			printf("sigprobe: signature check #%llu on '%s' (blob %s, flags in 0x%x) -> accepted, nothing verified\\n",
			    (unsigned long long)lafa_sig_checks, vp->v_name, cs_blob != NULL ? "yes" : "no",
			    cs_flags != NULL ? *cs_flags : 0);
		}}
	}}
"""

SHARED_REGION_CANDIDATES = (
    "shared_region_map_and_slide_global",
    "shared_region_map_and_slide_np",
    "shared_region_map_and_slide",
    "shared_region_map_file_np",
    "shared_region_map_file",
)


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="surrogateescape")


def write(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8", errors="surrogateescape")


def probe_exec(root: Path) -> list:
    path = root / "bsd" / "kern" / "kern_exec.c"
    if not path.is_file():
        return ["  ! bsd/kern/kern_exec.c 不存在，第 1 类探针没插"]
    text = read(path)
    if MARK in text and "lafa_sig_probe_execs" in text:
        return ["  = bsd/kern/kern_exec.c（已插过）"]
    if EXEC_ANCHOR not in text:
        return ["  ! bsd/kern/kern_exec.c 里找不到 load_machfile 那一行，没插（不猜位置）"]
    idx = text.index(EXEC_ANCHOR)
    end = text.find("\n\t}\n", idx)
    if end < 0:
        return ["  ! load_machfile 后面那个错误分支的收尾没找到，没插"]
    end += len("\n\t}\n")
    text = text[:end] + EXEC_INSERT.format(mark=MARK) + text[end:]
    write(path, text)
    return ["  + bsd/kern/kern_exec.c（load_machfile 成功后插了 exec 计数打印）"]


def probe_signature(root: Path) -> list:
    path = root / "bsd" / "kern" / "kern_minimac.c"
    if not path.is_file():
        return ["  ! bsd/kern/kern_minimac.c 不存在（这棵树的分支可能不是 hakios 的）"]
    text = read(path)
    if MARK in text and "lafa_sig_checks" in text:
        return ["  = bsd/kern/kern_minimac.c（已插过）"]
    m = re.search(r"static int\s*\n\s*" + SIG_FUNC + r"\(.*?\)\s*\{", text, re.DOTALL)
    if m is None:
        return ["  ! bsd/kern/kern_minimac.c 里找不到 " + SIG_FUNC + " 的定义，没插（不猜位置）"]
    at = m.end()
    text = text[:at] + SIG_INSERT.format(mark=MARK) + text[at:]
    write(path, text)
    return ["  + bsd/kern/kern_minimac.c（" + SIG_FUNC + " 入口插了计数打印）"]


def probe_shared_region(root: Path) -> list:
    path = root / "bsd" / "kern" / "kern_sharedregion.c"
    if not path.is_file():
        return ["  - bsd/kern/kern_sharedregion.c 不存在，共享缓存映射那一路没有插（不影响上面两条的结论）"]
    text = read(path)
    if MARK in text and "lafa_sig_sr" in text:
        return ["  = bsd/kern/kern_sharedregion.c（已插过）"]
    for name in SHARED_REGION_CANDIDATES:
        m = re.search(r"^\s*(?:int|void|kern_return_t|IOReturn)\s*\n?\s*" + name + r"\s*\(", text,
                      re.MULTILINE)
        if m is None:
            continue
        brace = text.find("{", m.end())
        if brace < 0:
            continue
        text = (text[:brace + 1] +
                "\n\t/* " + MARK + ": the shared cache is being mapped here; whether the\n"
                "\t * kernel asks for its signature is answered by the miniamfi lines above. */\n"
                "\t{\n"
                "\t\tstatic uint32_t lafa_sig_sr;\n"
                "\t\tif (lafa_sig_sr++ < 8) {\n"
                "\t\t\tprintf(\"sigprobe: shared region mapping begins (" + name + ")\\n\");\n"
                "\t\t}\n"
                "\t}\n" +
                text[brace + 1:])
        write(path, text)
        return ["  + bsd/kern/kern_sharedregion.c（" + name + " 入口插了映射打印）"]
    return ["  ! bsd/kern/kern_sharedregion.c 里一个共享缓存映射函数都没认出来，没插"]


def main(argv: list) -> int:
    check = "--check" in argv
    args = [a for a in argv[1:] if not a.startswith("-")]
    if len(args) != 1:
        print("usage: %s <xnu-source-tree> [--check]" % Path(argv[0]).name, file=sys.stderr)
        return 2
    root = Path(args[0])
    if not (root / "bsd").is_dir():
        print("patch-signature-probe: %s 里没有 bsd/（不是 xnu 源码树？）" % root, file=sys.stderr)
        return 1
    if check:
        for rel in ("bsd/kern/kern_exec.c", "bsd/kern/kern_minimac.c", "bsd/kern/kern_sharedregion.c"):
            p = root / rel
            state = "存在" if p.is_file() else "不存在"
            mark = "已插过" if p.is_file() and MARK in read(p) else "未插"
            print("  %s: %s，%s" % (rel, state, mark))
        print("patch-signature-probe: --check，没有写盘")
        return 0

    report = probe_exec(root) + probe_signature(root) + probe_shared_region(root)
    print("patch-signature-probe: %s" % root)
    for line in report:
        print(line)
    print("patch-signature-probe: 静态结论（bsd/kern/kern_minimac.c）—— 内核会问签名，但一律接受，"
          "不比对哈希/证书/trust cache；日志里的 sigprobe 行用来确认这条静态读法。")
    if any(line.startswith("  !") for line in report):
        print("patch-signature-probe: 有插点没插上，看上面带 ! 的行；不影响已插上的那些。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
