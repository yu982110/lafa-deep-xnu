# Prelink (vendored from data-a-live-myron)

`mkprelink.py` + `native_prelink/` are copied from
https://github.com/xl8757/data-a-live-myron (`tools/`), MIT-style upstream license in
`UPSTREAM-LICENSE`. They prelink Apple's original kexts (AMFI, AppleImage4, corecrypto)
from an **iPhone X kernelcache** into our kernel, binding every pointer into our kernel by
symbol name. The kernelcache itself is Apple's code and is not stored here: the CI fetches
only that member out of the IPSW with HTTP range requests (`ci/fetch-kernelcache.py`).
