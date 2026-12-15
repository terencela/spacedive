#!/bin/sh
# Signs an app bundle inside-out, the way Apple asks (no --deep): every loose Mach-O first, then nested bundles
# (deepest first), then the app itself with its entitlements.
#
#   sign-app.sh <path/Name.app> --identity <SHA-1 | "Developer ID Application: …" | -> [options]
#     --hardened             hardened runtime (--options runtime) on every piece; implied by a Developer ID
#     --entitlements FILE    entitlements for the app's main executable only (helpers get none)
#     --keychain FILE        look for the identity in this keychain (it must be on the search list)
#
# A Developer ID identity also gets a secure timestamp (--timestamp); notarization needs both.
# Overrides (tests): CODESIGN, FILE_CMD.
set -eu
APP="${1:?usage: sign-app.sh <path/Name.app> --identity <id> [--hardened] [--entitlements FILE] [--keychain FILE]}"
shift
ID=""; HARDENED=0; ENT=""; KC=""
while [ $# -gt 0 ]; do
  case "$1" in
    --identity) ID="${2:?}"; shift 2 ;;
    --hardened) HARDENED=1; shift ;;
    --entitlements) ENT="${2:?}"; shift 2 ;;
    --keychain) KC="${2:?}"; shift 2 ;;
    *) echo "sign-app.sh: unknown option $1" >&2; exit 2 ;;
  esac
done
[ -n "$ID" ] || { echo "sign-app.sh: --identity is required (- for ad-hoc)" >&2; exit 2; }
[ -d "$APP/Contents" ] || { echo "sign-app.sh: $APP is not an app bundle" >&2; exit 2; }
[ -z "$ENT" ] || /usr/bin/plutil -lint -s "$ENT" || { echo "sign-app.sh: bad entitlements file $ENT" >&2; exit 2; }
CODESIGN="${CODESIGN:-codesign}"
FILE_CMD="${FILE_CMD:-file}"

TS="--timestamp=none"
case "$ID" in "Developer ID Application:"*) TS="--timestamp"; HARDENED=1 ;; esac
[ "${SPACEDIVE_SIGN_TIMESTAMP:-}" = 1 ] && TS="--timestamp"   # a Developer ID given by its SHA-1

BUNDLE_ID="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$APP/Contents/Info.plist")"
MAIN="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleExecutable' "$APP/Contents/Info.plist")"

sign() {  # sign <path> [extra codesign options]
  p="$1"; shift
  set -- --force --sign "$ID" "$TS" "$@"
  [ "$HARDENED" = 1 ] && set -- "$@" --options runtime
  [ -n "$KC" ] && set -- "$@" --keychain "$KC"
  "$CODESIGN" "$@" "$p"
}

LIST="$(mktemp)"; trap 'rm -f "$LIST" "$LIST.b"' EXIT

# 1. loose Mach-O files (executables, .so, .dylib) anywhere in the bundle except the app's own main executable,
#    deepest path first. Identifier: <bundle id>.<file name>, so each piece has a stable, unique name.
find "$APP/Contents" -type f ! -path "$APP/Contents/MacOS/$MAIN" ! -path "*/_CodeSignature/*" -print \
  | while IFS= read -r f; do
      case "$("$FILE_CMD" -b --mime-type "$f" 2>/dev/null)" in
        application/x-mach-binary*) printf '%s\t%s\n' "$(printf '%s' "$f" | tr -cd / | wc -c | tr -d ' ')" "$f" ;;
      esac
    done | sort -t "$(printf '\t')" -k1,1nr -k2 | cut -f2- > "$LIST"
while IFS= read -r f; do
  [ -n "$f" ] || continue
  sign "$f" --identifier "$BUNDLE_ID.$(basename "$f" | sed 's/\.[^.]*$//; s/[^A-Za-z0-9.-]/-/g')"
done < "$LIST"

# 2. nested bundles (frameworks, helper apps, XPC services, plug-ins), deepest first. Sparkle.framework lands here.
find "$APP/Contents" -mindepth 1 -type d \( -name '*.framework' -o -name '*.app' -o -name '*.xpc' -o -name '*.bundle' -o -name '*.appex' \) -print \
  | awk '{ n = gsub("/", "/"); print n "\t" $0 }' | sort -t "$(printf '\t')" -k1,1nr -k2 | cut -f2- > "$LIST.b"
while IFS= read -r b; do
  [ -n "$b" ] || continue
  sign "$b"
done < "$LIST.b"

# 3. the app itself; only here do entitlements go on.
if [ -n "$ENT" ]; then sign "$APP" --entitlements "$ENT"; else sign "$APP"; fi
"$CODESIGN" --verify --strict --deep "$APP"
