# Sourced by every script that compiles the buddy (build-buddy.sh, apps/mac/app/build.sh, install.sh).
# A Mac with only the Command Line Tools (no Xcode) lacks the SwiftUI macro plugin that macOS 27 and newer SDKs need,
# so swiftc stops there. Then use the newest SDK older than 27 that those tools carry. An SDKROOT set by hand wins.
# Checked 20 Dec 2026: the buddy built with only the Command Line Tools (Swift 6.3.2, macOS 26.5 SDK) starts, answers
# hello and exits cleanly; it has no app-launch coroutine of the kind that crashed elsewhere.
spacedive_pick_sdk() {
  [ -n "${SDKROOT:-}" ] && return 0
  local dev major older sdk
  dev=$(xcode-select -p 2>/dev/null || true)
  [ "${dev:t}" = CommandLineTools ] || return 0  # Xcode is selected: its toolchain has the plugin
  [ -n "$(find "$dev" -name 'libSwiftUIMacros*' -print -quit 2>/dev/null)" ] && return 0
  major=$(xcrun --show-sdk-version 2>/dev/null | cut -d. -f1)
  [ -n "$major" ] && [ "$major" -ge 27 ] 2>/dev/null || return 0
  local best=-1 v maj min key
  for sdk in "$dev"/SDKs/MacOSX[0-9]*.sdk(N); do  # by number: 26.5 is newer than 26, and 27+ is skipped
    v=${${sdk:t}#MacOSX}; v=${v%.sdk}
    maj=${v%%.*}; min=0
    [ "$v" != "$maj" ] && min=${${v#*.}%%.*}
    [ "$maj" -lt 27 ] 2>/dev/null || continue
    key=$(( maj * 1000 + min ))
    if [ $key -gt $best ]; then best=$key; older=$sdk; fi
  done
  if [ -z "$older" ]; then
    echo "Only the Command Line Tools are here and their macOS $major SDK cannot build SwiftUI. Install Xcode, or set SDKROOT to a macOS 26 SDK." >&2
    return 1
  fi
  export SDKROOT="$older"
  echo "Building the buddy with $older (the Command Line Tools have no SwiftUI macro plugin for macOS $major)." >&2
}
