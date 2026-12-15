#!/bin/zsh
# Renders the companion offscreen, one PNG per state (idle … done, plus circle-select), for review.
# Never shows a window. Usage: apps/mac/scripts/snap-companion.sh [out dir, default docs/companion]
set -euo pipefail
ROOT="${0:A:h:h:h:h}"
OUT="${1:-$ROOT/docs/companion}"
mkdir -p "$ROOT/bin" "$OUT"
SRC=()
for f in "$ROOT"/apps/mac/buddy/*.swift; do
  [[ "${f:t}" == "main.swift" ]] || SRC+=("$f")
done
swiftc -O -swift-version 5 -o "$ROOT/bin/jev-companion-snap" "${SRC[@]}" "$ROOT/apps/mac/companion-snap/main.swift"
"$ROOT/bin/jev-companion-snap" "$OUT"
