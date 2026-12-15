#!/bin/sh
# Signs an app with the stable local identity (local-identity.sh), so macOS keeps its permissions across rebuilds.
#   sign-stable.sh <path/Name.app> [codesign options …]
# Exit 0: signed with the stable identity. Exit 3: no identity could be made (the caller falls back to ad-hoc).
# codesign only finds identities on the keychain search list, so the signing keychain is added while this runs
# and the list is put back afterwards.
set -eu
APP="${1:?usage: sign-stable.sh <path/Name.app> [codesign options]}"
shift
HERE="$(cd "$(dirname "$0")" && pwd)"
SECURITY="${SECURITY:-security}"
CODESIGN="${CODESIGN:-codesign}"
KC="${SPACEDIVE_SIGN_KEYCHAIN:-$HOME/Library/Keychains/spacedive-signing.keychain-db}"

ID="$("$HERE/local-identity.sh")" || { echo "    stable signing unavailable; signing ad-hoc" >&2; exit 3; }
[ -n "$ID" ] || exit 3
OLD_KCS="$("$SECURITY" list-keychains -d user)"
trap 'eval "\"\$SECURITY\" list-keychains -d user -s $OLD_KCS"' EXIT
eval "\"\$SECURITY\" list-keychains -d user -s $OLD_KCS \"\$KC\""
"$CODESIGN" --force --keychain "$KC" --sign "$ID" "$@" "$APP"
echo "    signed $APP with the stable local identity ($ID): permissions survive rebuilds" >&2
