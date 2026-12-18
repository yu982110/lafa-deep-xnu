#!/bin/bash
# Apply the lafa overlay patches to the K90 kernel tree (run from the repo root of k or pass K=...).
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="${K:-$(pwd)}"
cd "$ROOT"
for p in "$HERE"/patches/*.patch; do
  [ -f "$p" ] || continue
  echo "overlay: applying $(basename "$p")"
  git apply --whitespace=nowarn "$p" 2>/dev/null || patch -p1 --no-backup-if-mismatch < "$p"
done
echo "overlay: applied"
