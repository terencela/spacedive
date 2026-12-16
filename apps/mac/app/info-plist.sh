#!/bin/sh
# Prints Spacedive.app's Info.plist.   info-plist.sh <Name> <bundle id> <version> [build number]
#
# The bundle id is the app's identity for macOS permissions: with a Developer ID the designated requirement is
# "this bundle id + this Team ID", so grants survive every update as long as neither changes. Never change it.
# Usage descriptions: without NSMicrophoneUsageDescription / NSCameraUsageDescription / NSSpeechRecognitionUsageDescription
# / NSAppleEventsUsageDescription macOS kills the process (or refuses) instead of asking. Accessibility, Input
# Monitoring and Screen Recording have no usage key; their prompt shows the app name only.
# A key here asks nothing by itself. First launch asks only Microphone (plus Accessibility and Input Monitoring, which
# have no key). Speech Recognition is optional live text, used only when already allowed; Camera and Automation are
# asked the first time you use them. So the texts stay generic: no app names, nothing that reads as needed up front.
# Sparkle (later): set SPARKLE_FEED_URL and SPARKLE_PUBLIC_ED_KEY to add SUFeedURL / SUPublicEDKey.
set -eu
NAME="${1:?usage: info-plist.sh <Name> <bundle id> <version> [build]}"
BUNDLE_ID="${2:?}"
VERSION="${3:?}"
BUILD="${4:-$VERSION}"
MIN_OS="${SPACEDIVE_MIN_MACOS:-14.0}"
esc() { printf '%s' "$1" | sed 's/&/\&amp;/g; s/</\&lt;/g; s/>/\&gt;/g'; }
N="$(esc "$NAME")"
cat <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleDevelopmentRegion</key><string>en</string>
<key>CFBundleExecutable</key><string>$N</string>
<key>CFBundleIdentifier</key><string>$(esc "$BUNDLE_ID")</string>
<key>CFBundleInfoDictionaryVersion</key><string>6.0</string>
<key>CFBundleName</key><string>$N</string>
<key>CFBundleDisplayName</key><string>$N</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>CFBundleIconFile</key><string>Spacedive</string>
<key>CFBundleShortVersionString</key><string>$(esc "$VERSION")</string>
<key>CFBundleVersion</key><string>$(esc "$BUILD")</string>
<key>LSMinimumSystemVersion</key><string>$MIN_OS</string>
<key>LSApplicationCategoryType</key><string>public.app-category.productivity</string>
<key>LSUIElement</key><true/>
<key>NSMicrophoneUsageDescription</key><string>$N listens while you hold the talk key.</string>
<key>NSCameraUsageDescription</key><string>$N looks through the camera only when you ask it to read something you hold up, like a recipe or a receipt.</string>
<key>NSSpeechRecognitionUsageDescription</key><string>$N can show your words live while you hold the talk key.</string>
<key>NSAppleEventsUsageDescription</key><string>$N shows approval questions and works with your apps when you ask it to.</string>
PLIST
[ -n "${SPARKLE_FEED_URL:-}" ] && printf '<key>SUFeedURL</key><string>%s</string>\n' "$(esc "$SPARKLE_FEED_URL")"
[ -n "${SPARKLE_PUBLIC_ED_KEY:-}" ] && printf '<key>SUPublicEDKey</key><string>%s</string>\n' "$(esc "$SPARKLE_PUBLIC_ED_KEY")"
echo "</dict></plist>"
