#!/bin/bash
# Make the kernel build use Apple's real iig instead of the committed fake one.
set -euo pipefail
REAL=$(xcrun --find iig)
echo "real iig: $REAL"
[ -x "$REAL" ]
HB=hakios/xnu-deps/host/bin
mkdir -p "$HB"
cat > "$HB/iig" <<EOF
#!/bin/bash
# HAKIOS-REAL-IIG: delegate to Xcode's own iig (the kernel build reaches this through host/bin/xcrun -find iig)
exec "$REAL" "\$@"
EOF
chmod +x "$HB/iig"
rm -rf hakios/xnu-deps/iig-impl/*.iig.cpp 2>/dev/null || true
echo "real iig installed as $HB/iig; fake impls removed"