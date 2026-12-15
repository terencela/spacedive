#!/bin/zsh
# Renders the menu-bar panel and the onboarding window offscreen (light and dark) and runs their logic checks.
# Never shows a window, never asks for a permission. Usage: apps/mac/scripts/snap-ui.sh [out dir, default docs/ui-v2]
set -euo pipefail
ROOT="${0:A:h:h:h:h}"
OUT="${1:-$ROOT/docs/ui-v2}"
mkdir -p "$ROOT/bin" "$OUT"
SRC=()
for f in "$ROOT"/apps/mac/buddy/*.swift; do
  [[ "${f:t}" == "main.swift" ]] || SRC+=("$f")
done
swiftc -O -swift-version 5 -o "$ROOT/bin/jev-ui-snap" "${SRC[@]}" "$ROOT/apps/mac/ui-snap/main.swift"
"$ROOT/bin/jev-ui-snap" "$OUT"
