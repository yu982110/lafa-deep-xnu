#!/usr/bin/env python3
"""HAKIOS-KALLOC-KEXT-RELAX: let the prelinked iOS kexts register their kalloc types.

With the prelinked original kexts (AMFI, AppleImage4, ...) loaded, early boot panics in

    kalloc_type_validate_flags(): kalloc_type_view() from kext() hasn't been rebuilt with
    required xnu headers

because the flag bits the kernel demands (KT_CHANGED | KT_CHANGED2) differ between the iOS
16 kernel the kexts were built with and this xnu.  The prelinked kexts are Apple's own signed
code and the kalloc-type system is a hardening feature; this port already runs without code
signing, so the check is downgraded to a warning rather than a panic.

Idempotent.

    python3 ci/patch-kernel-kalloc-kext-relax.py <xnu tree>
"""
import pathlib
import sys

MARK = "HAKIOS-KALLOC-KEXT-RELAX"

OLD = '''	if (!(kt_flags & KT_CHANGED) || !(kt_flags & KT_CHANGED2)) {
		panic("kalloc_type_view(%s) from kext(%s) hasn't been rebuilt with "
		    "required xnu headers", kt_name, kext_uuid);
	}
'''

NEW = '''	if (!(kt_flags & KT_CHANGED) || !(kt_flags & KT_CHANGED2)) {
		/* @MARK@: the prelinked iOS kexts were built against an adjacent xnu whose
		 * kalloc-type flag bits differ; log instead of panicking (no code signing here). */
		printf("HAKIOS-KALLOC: kalloc_type_view(%s) from kext(%s) flags 0x%x: "
		    "accepted without the rebuilt-headers bits\\n",
		    kt_name, kext_uuid, (unsigned)kt_flags);
	}
'''.replace("@MARK@", MARK)


def relax_asserts(root: pathlib.Path) -> int:
    f = root / "osfmk" / "kern" / "kalloc.c"
    t = f.read_text(encoding="utf-8", errors="replace")
    changed = 0
    pairs = [
        ("\tassert(kt_flags & KT_CHANGED);\n",
         "\t/* HAKIOS-KALLOC-KEXT-RELAX: prelinked iOS kext types lack the newer flag bits */\n"
         "\tif (!(kt_flags & KT_CHANGED)) {\n\t\treturn false;\n\t}\n"),
        ("\tassert(kt_flags & KT_CHANGED2);\n",
         "\tif (!(kt_flags & KT_CHANGED2)) {\n\t\treturn false;\n\t}\n"),
    ]
    for old, new in pairs:
        count = t.count(old)
        if count:
            t = t.replace(old, new)
            changed += count
    if changed:
        f.write_text(t, encoding="utf-8")
    print("patch-kalloc-relax: %d kalloc-type asserts relaxed" % changed)
    return changed


def set_kext_flag_bits(root: pathlib.Path) -> int:
    """Prelinked iOS kext kalloc-type views were built with an adjacent xnu whose
    KT_CHANGED/KT_CHANGED2 bits differ; the slide step is where those views first become
    kernel-owned, so OR the current bits in there."""
    f = root / "osfmk" / "kern" / "kalloc.c"
    t = f.read_text(encoding="utf-8", errors="replace")
    changed = 0
    for old in ("\tktv->kt_flags |= KT_SLID;\n",
                "\tktv->kt_flags |= KT_SLID;\n"):
        pass
    old_fixed = ("\tktv->kt_flags |= KT_SLID;\n", 2)
    if "KT_CHANGED2 | KT_SLID" not in t:
        t = t.replace("\tktv->kt_flags |= KT_SLID;\n",
                      "\tktv->kt_flags |= KT_CHANGED | KT_CHANGED2 | KT_SLID;\n")
        n = t.count("KT_CHANGED | KT_CHANGED2 | KT_SLID")
        f.write_text(t, encoding="utf-8")
        changed = n
    print("patch-kalloc-relax: %d slide sites now set KT_CHANGED bits" % changed)
    return changed


def main() -> int:
    root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "xnu")
    f = root / "osfmk" / "kern" / "kalloc.c"
    if not f.exists():
        hits = list(root.rglob("osfmk/kern/kalloc.c"))
        if not hits:
            print("patch-kalloc-relax: MISS kalloc.c")
            return 1
        f = hits[0]
    t = f.read_text(encoding="utf-8", errors="replace")
    if MARK in t:
        print("patch-kalloc-relax: already applied")
        return 0
    if OLD not in t:
        print("patch-kalloc-relax: MISS validate-flags anchor")
        return 1
    t = t.replace(OLD, NEW, 1)
    f.write_text(t, encoding="utf-8")
    print("patch-kalloc-relax: kext kalloc-type flag mismatch is a warning now")
    relax_asserts(root)
    set_kext_flag_bits(root)
    return 0


if __name__ == "__main__":
    sys.exit(main())
