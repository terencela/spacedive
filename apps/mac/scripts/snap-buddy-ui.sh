#!/bin/zsh
# Renders the buddy UI offscreen to PNGs (bubble, working bar, caption, Settings; light and dark) for review.
# Never shows a window. Usage: apps/mac/scripts/snap-buddy-ui.sh [out dir, default docs/round3/ui]
set -euo pipefail
ROOT="${0:A:h:h:h:h}"
OUT="${1:-$ROOT/docs/round3/ui}"
mkdir -p "$ROOT/bin" "$OUT"
SRC=()
for f in "$ROOT"/apps/mac/buddy/*.swift; do
  [[ "${f:t}" == "main.swift" ]] || SRC+=("$f")
done
swiftc -O -swift-version 5 -o "$ROOT/bin/spacedive-buddy-snap" "${SRC[@]}" "$ROOT/apps/mac/buddy-snap/main.swift"
"$ROOT/bin/spacedive-buddy-snap" "$OUT"
