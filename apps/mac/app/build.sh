#!/bin/zsh
# Builds dist/$NAME.app (universal launcher + buddy, source and bootstrap inside), dist/$NAME.dmg and dist/$NAME-app.zip
# (the zip is what install.sh downloads on Macs without Xcode Command Line Tools). NAME=Spacedive by default.
# Signing is inside-out (sign-app.sh, never --deep). Release steps and why: docs/APPLE-RELEASE.md.
#   (default)  ad-hoc: users right-click → Open once; a rebuild drops macOS permissions.
#   --stable   a self-signed identity kept in its own keychain on this Mac (local-identity.sh), so a rebuilt app keeps
#              its macOS permissions. For builds you run here; switching from ad-hoc needs one last grant.
#   --hardened hardened runtime + Spacedive.entitlements with the ad-hoc/stable identity: the release layout, testable
#              without a certificate.
#   --developer-id "Developer ID Application: Name (TEAMID)"   release signing: hardened runtime, entitlements,
#              secure timestamp on every piece (or SPACEDIVE_DEVELOPER_ID).
#   --notarize PROFILE   with --developer-id: notarize the app, staple it, build the DMG from the stapled app, sign,
#              notarize and staple the DMG, zip the stapled app. PROFILE = a notarytool keychain profile, or "env"
#              for an App Store Connect API key in NOTARY_KEY_PATH / NOTARY_KEY_ID / NOTARY_ISSUER (CI).
# Usage: apps/mac/app/build.sh [--stable | --developer-id ID [--notarize PROFILE]] [--hardened] [version]
set -euo pipefail
ROOT="${0:A:h:h:h:h}"
STABLE="${SPACEDIVE_STABLE_SIGN:-0}"
DEVID="${SPACEDIVE_DEVELOPER_ID:-}"
NOTARY="${SPACEDIVE_NOTARY_PROFILE:-}"
HARDENED=0
VERSION=""
while (( $# )); do
  case "$1" in
    --stable) STABLE=1 ;;
    --hardened) HARDENED=1 ;;
    --developer-id) DEVID="${2:?--developer-id needs \"Developer ID Application: …\"}"; shift ;;
    --notarize) NOTARY="${2:?--notarize needs a keychain profile name (or env)}"; shift ;;
    -*) echo "unknown option: $1" >&2; exit 2 ;;
    *) VERSION="$1" ;;
  esac
  shift
done
[[ -z "$NOTARY" || -n "$DEVID" ]] || { echo "--notarize needs --developer-id (Apple notarizes Developer ID signed code only)" >&2; exit 2; }
[[ -z "$DEVID" ]] || { HARDENED=1; STABLE=0; }
HERE="$ROOT/apps/mac/app"
ENT="$HERE/Spacedive.entitlements"
# The app's version is the package's (pyproject.toml [project] version), like install-app.sh; an argument overrides.
VERSION="${VERSION:-$(sed -n 's/^version *= *"\([^"]*\)".*/\1/p' "$ROOT/pyproject.toml" 2>/dev/null | head -n 1)}"
VERSION="${VERSION:-0.0.0}"
NAME="${APP_NAME:-Spacedive}"
BUNDLE_ID="${APP_BUNDLE_ID:-app.$(echo "$NAME" | tr "[:upper:]" "[:lower:]")}"
DIST="$ROOT/dist"
APP="$DIST/$NAME.app"
rm -rf "$DIST"; mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources/src/bin"

clang -O2 -Wall -arch arm64 -arch x86_64 -mmacosx-version-min=13.0 -o "$APP/Contents/MacOS/$NAME" "$ROOT/apps/mac/app/launcher.c"

# buddy cursor: both architectures when the SDK allows, else this machine's. The binary lives in Contents/MacOS (code
# in Contents/Resources confuses code signing); src/bin/spacedive-buddy is a relative symlink, so Python finds it as before.
B="$APP/Contents/MacOS/spacedive-buddy"
source "$ROOT/apps/mac/scripts/swift-sdk.sh" && spacedive_pick_sdk
if swiftc -O -swift-version 5 -target arm64-apple-macos14 -o "$DIST/buddy-arm64" "$ROOT"/apps/mac/buddy/*.swift 2>/dev/null \
   && swiftc -O -swift-version 5 -target x86_64-apple-macos14 -o "$DIST/buddy-x86" "$ROOT"/apps/mac/buddy/*.swift 2>/dev/null; then
  lipo -create "$DIST/buddy-arm64" "$DIST/buddy-x86" -output "$B"
else
  swiftc -O -swift-version 5 -o "$B" "$ROOT"/apps/mac/buddy/*.swift
fi
rm -f "$DIST"/buddy-*
ln -s ../../../MacOS/spacedive-buddy "$APP/Contents/Resources/src/bin/spacedive-buddy"

R="$APP/Contents/Resources"
mkdir -p "$R" && cp "$ROOT/apps/mac/app/icon/Spacedive.icns" "$R/Spacedive.icns"
cp "$ROOT/apps/mac/app/bootstrap.sh" "$R/bootstrap.sh"; chmod +x "$R/bootstrap.sh"
echo "$VERSION" > "$R/VERSION"
# LICENSE exists only in the public build (tools/make_public.py adds it): take what is there.
SRC_ITEMS=()
for f in spacedive packs vendor pyproject.toml uv.lock LICENSE THIRD-PARTY-NOTICES.md README.md; do
  [[ -e "$ROOT/$f" ]] && SRC_ITEMS+=("$ROOT/$f")
done
rsync -a --exclude '__pycache__' --exclude '.venv' --exclude 'dist' --exclude '.git' --exclude 'tests' --exclude 'runs' \
  "${SRC_ITEMS[@]}" "$R/src/"
mkdir -p "$R/src/apps/mac"; rsync -a --exclude '__pycache__' "$ROOT/apps/mac/scripts" "$ROOT/apps/mac/buddy" "$R/src/apps/mac/"

"$HERE/info-plist.sh" "$NAME" "$BUNDLE_ID" "$VERSION" "${SPACEDIVE_BUILD_NUMBER:-$VERSION}" > "$APP/Contents/Info.plist"
echo -n 'APPL????' > "$APP/Contents/PkgInfo"
xattr -cr "$APP" 2>/dev/null || true   # Finder info / resource forks make codesign fail ("detritus not allowed")

SIGN_OPTS=()
(( HARDENED )) && SIGN_OPTS=(--hardened --entitlements "$ENT")
if [[ -n "$DEVID" ]]; then
  "$HERE/sign-app.sh" "$APP" --identity "$DEVID" "${SIGN_OPTS[@]}"
  echo "signed with $DEVID (hardened runtime, timestamp)"
elif [[ "$STABLE" == 1 ]] && STABLE_ID="$("$HERE/local-identity.sh")" && [[ -n "$STABLE_ID" ]]; then
  # codesign finds identities only on the keychain search list: add the signing keychain while signing.
  KC="${SPACEDIVE_SIGN_KEYCHAIN:-$HOME/Library/Keychains/spacedive-signing.keychain-db}"
  OLD_KCS=("${(@f)$(security list-keychains -d user | sed 's/^ *"//; s/"$//')}")
  trap 'security list-keychains -d user -s "${OLD_KCS[@]}"' EXIT
  security list-keychains -d user -s "${OLD_KCS[@]}" "$KC"
  "$HERE/sign-app.sh" "$APP" --identity "$STABLE_ID" --keychain "$KC" "${SIGN_OPTS[@]}"
  security list-keychains -d user -s "${OLD_KCS[@]}"; trap - EXIT
  echo "signed with the stable local identity ($STABLE_ID): permissions survive rebuilds"
else
  "$HERE/sign-app.sh" "$APP" --identity - "${SIGN_OPTS[@]}"
  [[ "$STABLE" == 1 ]] || echo "ad-hoc signed: rebuilding drops macOS permissions; build with --stable to keep them"
fi
VERIFY_OPTS=()
(( HARDENED )) && VERIFY_OPTS=(--hardened --entitlements "$ENT")
"$HERE/verify.sh" "$APP" "${VERIFY_OPTS[@]}"

if [[ -n "$NOTARY" ]]; then
  NOTARY_OPTS=(); [[ "$NOTARY" == env ]] || NOTARY_OPTS=(--profile "$NOTARY")
  "$HERE/notarize.sh" "$APP" "${NOTARY_OPTS[@]}"      # ticket stapled to the app: works offline, also inside the zip
fi

mkdir -p "$DIST/dmg"; ditto "$APP" "$DIST/dmg/$NAME.app"; ln -s /Applications "$DIST/dmg/Applications"
hdiutil create -quiet -volname "$NAME" -srcfolder "$DIST/dmg" -ov -format UDZO "$DIST/$NAME.dmg"
rm -rf "$DIST/dmg"
if [[ -n "$DEVID" ]]; then
  codesign --force --sign "$DEVID" --timestamp "$DIST/$NAME.dmg"
  [[ -z "$NOTARY" ]] || "$HERE/notarize.sh" "$DIST/$NAME.dmg" "${NOTARY_OPTS[@]}"
fi
ditto -c -k --sequesterRsrc --keepParent "$APP" "$DIST/$NAME-app.zip"
if [[ -n "$NOTARY" ]]; then
  "$HERE/verify.sh" "$APP" --dmg "$DIST/$NAME.dmg" --developer-id --entitlements "$ENT"
fi
echo "built $APP, $DIST/$NAME.dmg ($(du -h "$DIST/$NAME.dmg" | cut -f1)) and $DIST/$NAME-app.zip"
