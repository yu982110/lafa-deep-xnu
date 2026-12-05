#!/usr/bin/env python3
"""HAKIOS-IOS-DISPATCH: provide IOService::_Dispatch(IORPC*) for prelinked Apple kexts.

tools/mkprelink.py binds Apple's original kexts (AMFI, AppleImage4, corecrypto) from the
iPhone X kernelcache into our kernel by symbol name.  One of the symbols those kexts reference
is

    __ZN9IOService9_DispatchEPS_5IORPC      (IOService::_Dispatch(IORPC *))

which the iOS build of xnu gets from the iig-generated IOService code.  Our build (theos
iPhoneOS SDK, xnu-8796.121.2) does not generate it, so mkprelink reports

    Kernel target 0xfffffff007726c08 has 0 native address candidates:
      ['__ZN9IOService9_DispatchEPS_5IORPC']

The function is not virtual (kexts bind it by symbol), so a definition with the same mangled
name is enough: forward to the virtual Dispatch(const IORPC), which is exactly what the iOS
iig trampoline does.

Writes iokit/Kernel/hakios_iodispatch.cpp and adds it to iokit/conf/files.

Idempotent.

    python3 ci/patch-kernel-ios-dispatch.py <xnu tree>
"""
import pathlib
import sys

MARK = "HAKIOS-IOS-DISPATCH"

SOURCE = '''/*
 * @MARK@: IOService::_Dispatch(IORPC*), the trampoline Apple's original kexts (prelinked by
 * tools/mkprelink.py) call. The iOS iig output defines it; our build does not, and the
 * definition is name-matched (not virtual), so forward to Dispatch(const IORPC).
 */
#include <IOKit/IOService.h>
#include <IOKit/IORPC.h>

extern "C" kern_return_t
hakios_ioservice_dispatch(IOService * self, IORPC * rpc) __asm("__ZN9IOService9_DispatchEPS_5IORPC");

extern "C" kern_return_t
hakios_ioservice_dispatch(IOService * self, IORPC * rpc)
{
	if (self == nullptr || rpc == nullptr) {
		return kIOReturnBadArgument;
	}
	return self->Dispatch(*rpc);
}
'''.replace("@MARK@", MARK)

FILES_LINE = "iokit/Kernel/hakios_iodispatch.cpp\t\t\t\toptional iokitcpp\n"


def main() -> int:
    root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "xnu")
    conf = root / "iokit" / "conf" / "files"
    if not conf.exists():
        hits = list(root.rglob("iokit/conf/files"))
        if not hits:
            print("patch-ios-dispatch: MISS iokit/conf/files")
            return 1
        conf = hits[0]
    src = conf.parent.parent / "Kernel" / "hakios_iodispatch.cpp"
    if MARK not in src.read_text(encoding="utf-8", errors="replace") if src.exists() else True:
        src.write_text(SOURCE, encoding="utf-8")
        print("patch-ios-dispatch: wrote", src)
    else:
        print("patch-ios-dispatch: source already there")
    t = conf.read_text(encoding="utf-8", errors="replace")
    if "hakios_iodispatch.cpp" not in t:
        t = t + FILES_LINE
        conf.write_text(t, encoding="utf-8")
        print("patch-ios-dispatch: registered in iokit/conf/files")
    else:
        print("patch-ios-dispatch: already registered")
    return 0


if __name__ == "__main__":
    sys.exit(main())
