#!/bin/zsh
# Builds bin/spacedive-buddy: the buddy cursor (apps/mac/buddy) for Spacedive. Needs Xcode command line tools.
set -euo pipefail
ROOT="${0:A:h:h:h:h}"
mkdir -p "$ROOT/bin"
source "$ROOT/apps/mac/scripts/swift-sdk.sh" && spacedive_pick_sdk
swiftc -O -swift-version 5 -o "$ROOT/bin/spacedive-buddy" "$ROOT"/apps/mac/buddy/*.swift
echo "built $ROOT/bin/spacedive-buddy"
