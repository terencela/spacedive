#!/bin/sh
# Builds Spacedive.app on this Mac from apps/mac/app/launcher.c (needs Xcode Command Line Tools: clang).
#   install-app.sh <app path, e.g. ~/Applications/Spacedive.app>
#
# Why build here instead of downloading: an app built on this Mac never carries the download quarantine flag, so
# macOS shows no "unidentified developer" warning. The app holds only the small launcher and Info.plist; the Python
# code stays outside (runtime/src), so code updates never change the app and macOS keeps its permissions.
# The app is rebuilt only when the launcher or Info.plist changes (a rebuilt ad-hoc app counts as a new app to macOS,
# which then asks for Accessibility and Input Monitoring again).
set -eu
APP="${1:?usage: install-app.sh <path/Name.app>}"
HERE="$(cd "$(dirname "$0")" && pwd)"
NAME="$(basename "$APP" .app)"
BUNDLE_ID="${SPACEDIVE_BUNDLE_ID:-app.spacedive}"
# Stable signing (sign-stable.sh): a fixed local identity, so a rebuilt app keeps its permissions. On by default for
# this local install; SPACEDIVE_STABLE_SIGN=0 signs ad-hoc as before. Falls back to ad-hoc when no identity can be made.
STABLE="${SPACEDIVE_STABLE_SIGN:-1}"
# The app's version is the package's (pyproject.toml [project] version); SPACEDIVE_VERSION overrides.
VERSION="${SPACEDIVE_VERSION:-$(sed -n 's/^version *= *"\([^"]*\)".*/\1/p' "$HERE/../../../pyproject.toml" 2>/dev/null | head -n 1)}"
VERSION="${VERSION:-0.0.0}"
BUILD="$(printf '%s' "$VERSION" | tr -cd '0-9.')"

PLIST="<?xml version=\"1.0\" encoding=\"UTF-8\"?>
<!DOCTYPE plist PUBLIC \"-//Apple//DTD PLIST 1.0//EN\" \"http://www.apple.com/DTDs/PropertyList-1.0.dtd\">
<plist version=\"1.0\"><dict>
<key>CFBundleDevelopmentRegion</key><string>en</string>
<key>CFBundleExecutable</key><string>$NAME</string>
<key>CFBundleIdentifier</key><string>$BUNDLE_ID</string>
<key>CFBundleName</key><string>$NAME</string>
<key>CFBundleDisplayName</key><string>$NAME</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>CFBundleIconFile</key><string>Spacedive</string>
<key>CFBundleShortVersionString</key><string>$VERSION</string>
<key>CFBundleVersion</key><string>${BUILD:-1}</string>
<key>LSMinimumSystemVersion</key><string>13.0</string>
<key>LSUIElement</key><true/>
<key>NSMicrophoneUsageDescription</key><string>$NAME listens while you hold the talk key.</string>
<key>NSCameraUsageDescription</key><string>$NAME looks through the camera only when you ask it to read something you hold up, like a recipe or a receipt.</string>
<key>NSSpeechRecognitionUsageDescription</key><string>$NAME turns what you say into text on your Mac while you hold the talk key.</string>
<key>NSAppleEventsUsageDescription</key><string>$NAME uses Notes, Reminders and Calendar when you ask it to, and shows approval questions.</string>
</dict></plist>"

BUILD_ID="$( { cat "$HERE/launcher.c"; printf '%s' "$PLIST"; [ "$STABLE" = 1 ] && printf 'stable'; } | shasum -a 256 | cut -c1-16)"
if [ -f "$APP/Contents/Resources/build-id" ] && [ "$(cat "$APP/Contents/Resources/build-id")" = "$BUILD_ID" ] \
   && [ -x "$APP/Contents/MacOS/$NAME" ]; then
  echo "unchanged"
  exit 0
fi

command -v clang >/dev/null 2>&1 || { echo "clang not found (install Xcode Command Line Tools: xcode-select --install)" >&2; exit 2; }
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
NEW="$TMP/$NAME.app"
mkdir -p "$NEW/Contents/MacOS" "$NEW/Contents/Resources"
ARCH="$(uname -m)"
clang -O2 -Wall -arch "$ARCH" -mmacosx-version-min=13.0 -o "$NEW/Contents/MacOS/$NAME" "$HERE/launcher.c"
printf '%s\n' "$PLIST" > "$NEW/Contents/Info.plist"
printf 'APPL????' > "$NEW/Contents/PkgInfo"
echo "local" > "$NEW/Contents/Resources/VERSION"
cp "$HERE/bootstrap.sh" "$NEW/Contents/Resources/bootstrap.sh"
cp "$HERE/icon/Spacedive.icns" "$NEW/Contents/Resources/Spacedive.icns" 2>/dev/null || true
echo "$BUILD_ID" > "$NEW/Contents/Resources/build-id"
# The "signed-with" note goes in before signing: anything written into the bundle afterwards breaks its seal.
SIGNED="adhoc"
if [ "$STABLE" = 1 ]; then
  IDENT="$("$HERE/local-identity.sh" 2>/dev/null || echo ?)"
  echo "stable:$IDENT" > "$NEW/Contents/Resources/signed-with"
  "$HERE/sign-stable.sh" "$NEW" >/dev/null && SIGNED="stable:$IDENT"
fi
if [ "$SIGNED" = adhoc ]; then
  echo adhoc > "$NEW/Contents/Resources/signed-with"
  codesign --force --sign - "$NEW" >/dev/null 2>&1
fi
OLD_SIGNED="$(cat "$APP/Contents/Resources/signed-with" 2>/dev/null || echo adhoc)"

REBUILT=0
[ -d "$APP" ] && REBUILT=1
mkdir -p "$(dirname "$APP")"
rm -rf "$APP"
mv "$NEW" "$APP"
if [ "$REBUILT" = 1 ] && [ "$SIGNED" != adhoc ] && [ "$SIGNED" = "$OLD_SIGNED" ]; then
  echo "rebuilt (same stable signature: permissions kept)"
elif [ "$REBUILT" = 1 ]; then
  # Old grants point at the old build and would look "on" without working. Clear them so the list is honest.
  [ "${SPACEDIVE_NO_TCCUTIL:-0}" = 1 ] || /usr/bin/tccutil reset All "$BUNDLE_ID" >/dev/null 2>&1 || true
  echo "rebuilt"
else
  echo "built"
fi
