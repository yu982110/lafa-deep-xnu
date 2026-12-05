#!/usr/bin/env python3
"""HAKIOS-IIG-INVOKE: generate the iig *_Invoke trampolines the prelinked kexts call.

hakios replaces Apple's closed iig with gen-iig-stubs.py, which only generates stubs for
symbols the *kernel link* leaves undefined.  The iOS iig output also emits, for every
kernel-implemented DriverKit method, a trampoline

    Class::Method_Invoke(IORPC, OSMetaClassBase *target, int (*fn)(OSMetaClassBase *, IORPC *))

Nobody in our kernel references those, so they are not generated -- and tools/mkprelink.py
then fails on Apple's original kexts:

    Kernel target ... has 0 native address candidates:
      ['__ZN9IOService11Stop_InvokeE5IORPCP15OSMetaClassBasePFiS2_PS_E']

This script parses iokit/DriverKit/*.iig, and emits one source file with
  * hakios_iig_invoke(), the common implementation: call fn(target, &rpc) and return it;
  * a global symbol per <Class><Method>_Invoke tail-branching to it.
Extra symbols are harmless; missing ones are added by re-running the parser.

    python3 ci/patch-kernel-iig-invoke.py <xnu tree>
"""
import pathlib
import re
import sys

MARK = "HAKIOS-IIG-INVOKE"

# parameter list suffix shared by the kernel-implemented iig methods:
#   (IORPC, OSMetaClassBase *, int (*)(OSMetaClassBase *, IORPC *))
SUFFIX = "E5IORPCP15OSMetaClassBasePFiS2_PS_E"

BODY = '''/*
 * @MARK@: trampolines Apple's iig emits for kernel-implemented DriverKit methods, which the
 * prelinked original kexts (tools/mkprelink.py) bind by symbol name.
 */
#include <IOKit/IOService.h>
#include <IOKit/IORPC.h>

extern "C" kern_return_t
hakios_iig_invoke(IORPC rpc, OSMetaClassBase * target,
    int (*fn)(OSMetaClassBase *, IORPC *))
{
	if (fn == nullptr) {
		return kIOReturnBadArgument;
	}
	return (kern_return_t)fn(target, &rpc);
}

#define HAKIOS_INVOKE(sym) \\
	__asm__(".text\\n.globl " sym "\\n.p2align 2\\n" sym ":\\n\\tb _hakios_iig_invoke\\n")

@SYMS@
'''.replace("@MARK@", MARK)

CLASS_RE = re.compile(r"^\s*class\s+([A-Za-z_][A-Za-z0-9_]*)\s*[:{]")
METHOD_RE = re.compile(r"^\s{0,8}([A-Za-z_][A-Za-z0-9_]*)\s*\(")
# words that look like a call but are not iig method declarations
SKIP = {
    "if", "for", "while", "switch", "return", "sizeof", "typeof", "defined", "LOG",
}


def mangled_name(cls: str, method: str) -> str:
    name = method + "_Invoke"
    return "__ZN%d%s%d%s%s" % (len(cls), cls, len(name), name, SUFFIX)


def parse_iig(root: pathlib.Path):
    syms = set()
    # 1) hakios' own iig replacement was generated from the kernel link's undefined list; every
    # kernel-implemented DriverKit method appears there as __ZN<len><cls><len><method>E...
    for cand in [pathlib.Path(sys.argv[2]) if len(sys.argv) > 2 else None,
                 root.parent / "xnu-deps" / "iig-impl" / "undefined-all.txt",
                 root / "xnu-deps" / "iig-impl" / "undefined-all.txt"]:
        if cand is None or not cand.exists():
            continue
        for line in cand.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line.startswith("__ZN"):
                continue
            pos = 4
            m = re.match(r"(\d+)", line[pos:])
            if not m:
                continue
            n = int(m.group(1))
            pos += len(m.group(1))
            cls = line[pos:pos + n]
            pos += n
            m = re.match(r"(\d+)", line[pos:])
            if not m:
                continue
            k = int(m.group(1))
            pos += len(m.group(1))
            method = line[pos:pos + k]
            pos += k
            if not cls or not method or line[pos:pos + 1] != "E":
                continue
            if method.endswith("_Invoke") or method in ("metaClass", "superClass", "__OSFinalClass"):
                continue
            syms.add(mangled_name(cls, method))
        print("patch-iig-invoke: seeded from", cand)
    iig_dir = root / "iokit" / "DriverKit"
    files = sorted(iig_dir.glob("*.iig")) if iig_dir.is_dir() else []
    if not files:
        files = sorted(root.rglob("*.iig"))
    for f in files:
        cls = None
        for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
            m = CLASS_RE.match(line)
            if m:
                cls = m.group(1)
                continue
            if cls is None:
                continue
            m = METHOD_RE.match(line)
            if not m:
                continue
            method = m.group(1)
            if method in SKIP or method.startswith("OS") and method.endswith("Macros"):
                continue
            syms.add(mangled_name(cls, method))
    return sorted(syms)


def main() -> int:
    root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "xnu")
    syms = parse_iig(root)
    if not syms:
        print("patch-iig-invoke: no .iig methods parsed")
        return 1
    body = BODY.replace("@SYMS@", "\n".join('HAKIOS_INVOKE("%s");' % s for s in syms))
    src = root / "iokit" / "Kernel" / "hakios_iig_invoke.cpp"
    src.write_text(body, encoding="utf-8")
    print("patch-iig-invoke: wrote %s with %d trampolines" % (src, len(syms)))

    conf = root / "iokit" / "conf" / "files"
    t = conf.read_text(encoding="utf-8", errors="replace")
    if "hakios_iig_invoke.cpp" not in t:
        t += "iokit/Kernel/hakios_iig_invoke.cpp\t\t\toptional iokitcpp\n"
        conf.write_text(t, encoding="utf-8")
        print("patch-iig-invoke: registered in iokit/conf/files")
    return 0


if __name__ == "__main__":
    sys.exit(main())
