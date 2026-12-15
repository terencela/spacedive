#!/bin/sh
# Sends a signed app, DMG or zip to Apple's notary service, waits, staples the ticket, and prints Apple's log when
# it is rejected.
#
#   notarize.sh <Name.app | Name.dmg | Name.zip> [--profile NAME]
#
# Credentials, one of:
#   --profile NAME   a notarytool keychain profile (xcrun notarytool store-credentials NAME …), or NOTARY_PROFILE
#   NOTARY_KEY_PATH + NOTARY_KEY_ID + NOTARY_ISSUER   an App Store Connect API key (.p8), for CI
#
# An .app is zipped with ditto (keeps the signature) for the upload; the ticket is stapled to the .app itself.
# A .dmg is uploaded as is and the ticket stapled to the .dmg. A .zip cannot hold a stapled ticket: Gatekeeper looks
# the ticket up online for it (staple the .app before zipping instead).
# Overrides (tests): XCRUN, DITTO.
set -eu
TARGET="${1:?usage: notarize.sh <Name.app|Name.dmg|Name.zip> [--profile NAME]}"
shift
PROFILE="${NOTARY_PROFILE:-}"
while [ $# -gt 0 ]; do
  case "$1" in
    --profile) PROFILE="${2:?}"; shift 2 ;;
    *) echo "notarize.sh: unknown option $1" >&2; exit 2 ;;
  esac
done
XCRUN="${XCRUN:-xcrun}"
DITTO="${DITTO:-ditto}"
[ -e "$TARGET" ] || { echo "notarize.sh: $TARGET not found" >&2; exit 2; }

if [ -n "$PROFILE" ]; then
  set -- --keychain-profile "$PROFILE"
elif [ -n "${NOTARY_KEY_PATH:-}" ] && [ -n "${NOTARY_KEY_ID:-}" ] && [ -n "${NOTARY_ISSUER:-}" ]; then
  set -- --key "$NOTARY_KEY_PATH" --key-id "$NOTARY_KEY_ID" --issuer "$NOTARY_ISSUER"
else
  echo "notarize.sh: no credentials. Pass --profile NAME (xcrun notarytool store-credentials NAME …)" >&2
  echo "             or set NOTARY_KEY_PATH, NOTARY_KEY_ID and NOTARY_ISSUER (App Store Connect API key)." >&2
  exit 2
fi

WORK="$(mktemp -d)"; trap 'rm -rf "$WORK"' EXIT
case "$TARGET" in
  *.app|*.app/) UPLOAD="$WORK/$(basename "${TARGET%/}" .app).zip"
                "$DITTO" -c -k --sequesterRsrc --keepParent "${TARGET%/}" "$UPLOAD" ;;
  *.dmg|*.zip|*.pkg) UPLOAD="$TARGET" ;;
  *) echo "notarize.sh: send an .app, .dmg, .zip or .pkg" >&2; exit 2 ;;
esac

echo "notarizing $(basename "$TARGET") (usually 1-15 minutes)…" >&2
"$XCRUN" notarytool submit "$UPLOAD" "$@" --wait --timeout 2h --output-format json > "$WORK/submit.json" || true
ID="$(/usr/bin/plutil -extract id raw -o - "$WORK/submit.json" 2>/dev/null || true)"
STATUS="$(/usr/bin/plutil -extract status raw -o - "$WORK/submit.json" 2>/dev/null || true)"
[ -n "$ID" ] || { echo "notarize.sh: the upload failed:" >&2; cat "$WORK/submit.json" >&2; exit 1; }
echo "submission $ID: $STATUS" >&2

if [ "$STATUS" != "Accepted" ]; then
  # The log names every file Apple refused and why (unsigned, no timestamp, no hardened runtime, get-task-allow …).
  "$XCRUN" notarytool log "$ID" "$@" "$WORK/log.json" >/dev/null 2>&1 || true
  if [ -s "$WORK/log.json" ]; then
    cp "$WORK/log.json" "${TARGET%/}.notary-log.json" 2>/dev/null || true
    echo "Apple's notary log (also in ${TARGET%/}.notary-log.json):" >&2
    cat "$WORK/log.json" >&2
  fi
  echo "notarize.sh: $STATUS. Fix the files named in the log, sign again, resend. docs/APPLE-RELEASE.md lists the usual causes." >&2
  exit 1
fi

# Accepted: the log can still carry warnings worth reading; keep it next to the target.
"$XCRUN" notarytool log "$ID" "$@" "${TARGET%/}.notary-log.json" >/dev/null 2>&1 || true
case "$TARGET" in
  *.zip) echo "accepted; a zip cannot be stapled (staple the .app inside before zipping)" >&2 ;;
  *) "$XCRUN" stapler staple "${TARGET%/}" >&2
     "$XCRUN" stapler validate "${TARGET%/}" >&2 ;;
esac
echo "notarized: $TARGET" >&2
