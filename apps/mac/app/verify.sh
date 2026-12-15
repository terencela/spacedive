#!/bin/sh
# Checks a built Spacedive.app (and its DMG) the way Gatekeeper and the notary service will.
#
#   verify.sh <Name.app> [--dmg Name.dmg] [--hardened] [--developer-id] [--entitlements FILE]
#     --hardened       every Mach-O must carry the hardened runtime flag
#     --developer-id   also: Developer ID authority + secure timestamp on every Mach-O, spctl accepts the app (and the
#                      DMG), stapled tickets validate. Needs the real certificate and notarization.
#     --entitlements   the app's entitlements must be exactly these keys (no get-task-allow)
# Exit 0 when every check passed; prints one line per failure otherwise.
# Overrides (tests): CODESIGN, SPCTL, XCRUN, FILE_CMD.
set -u
APP="${1:?usage: verify.sh <Name.app> [--dmg FILE] [--hardened] [--developer-id] [--entitlements FILE]}"
APP="${APP%/}"
shift
DMG=""; HARDENED=0; DEVID=0; ENT=""
while [ $# -gt 0 ]; do
  case "$1" in
    --dmg) DMG="${2:?}"; shift 2 ;;
    --hardened) HARDENED=1; shift ;;
    --developer-id) DEVID=1; HARDENED=1; shift ;;
    --entitlements) ENT="${2:?}"; shift 2 ;;
    *) echo "verify.sh: unknown option $1" >&2; exit 2 ;;
  esac
done
CODESIGN="${CODESIGN:-codesign}"; SPCTL="${SPCTL:-spctl}"; XCRUN="${XCRUN:-xcrun}"; FILE_CMD="${FILE_CMD:-file}"
FAILS=0
fail() { echo "FAIL: $*"; FAILS=$((FAILS + 1)); }
ok() { echo "ok:   $*"; }

# 1. the whole bundle: every nested signature and the resource seal (--deep is right for verifying, wrong for signing)
if OUT="$("$CODESIGN" --verify --strict --deep -vv "$APP" 2>&1)"; then ok "codesign --verify --strict --deep"
else fail "codesign --verify --strict --deep: $OUT"; fi

# 2. every Mach-O on its own
N=0
TMP="$(mktemp)"; trap 'rm -f "$TMP"' EXIT
find "$APP" -type f ! -path "*/_CodeSignature/*" > "$TMP"
while IFS= read -r f; do
  case "$("$FILE_CMD" -b --mime-type "$f" 2>/dev/null)" in application/x-mach-binary*) ;; *) continue ;; esac
  N=$((N + 1))
  rel="${f#"$APP"/}"
  INFO="$("$CODESIGN" -dvvv "$f" 2>&1)" || { fail "$rel is not signed"; continue; }
  "$CODESIGN" --verify --strict "$f" >/dev/null 2>&1 || fail "$rel: signature does not verify"
  if [ "$HARDENED" = 1 ]; then
    printf '%s\n' "$INFO" | grep -q '^CodeDirectory.*flags=.*runtime' || fail "$rel: no hardened runtime"
  fi
  if [ "$DEVID" = 1 ]; then
    printf '%s\n' "$INFO" | grep -q '^Authority=Developer ID Application:' || fail "$rel: not signed with a Developer ID"
    printf '%s\n' "$INFO" | grep -q '^Timestamp=' || fail "$rel: no secure timestamp"
  fi
done < "$TMP"
[ "$N" -gt 0 ] && ok "$N Mach-O files signed$([ "$HARDENED" = 1 ] && echo ', hardened runtime')"

# 3. entitlements of the app: never get-task-allow (notarization rejects it); exactly the expected keys when given
MAINENT="$("$CODESIGN" -d --entitlements - --xml "$APP" 2>/dev/null || true)"
case "$MAINENT" in *get-task-allow*) fail "entitlements contain com.apple.security.get-task-allow" ;; esac
if [ -n "$ENT" ]; then
  want="$(/usr/bin/plutil -p "$ENT" 2>/dev/null | grep '=>' | sort | tr -s ' ' | tr '\n' ' ')"
  have="$(printf '%s' "$MAINENT" | /usr/bin/plutil -p - 2>/dev/null | grep '=>' | sort | tr -s ' ' | tr '\n' ' ')"
  if [ "$want" = "$have" ]; then ok "entitlements match $(basename "$ENT")"
  else fail "entitlements differ: want $want, have $have"; fi
fi

# 4. designated requirement: what TCC stores for every permission. Must name the bundle id, and with a Developer ID
#    the Team ID; an ad-hoc DR is a cdhash and changes with every build.
DR="$("$CODESIGN" -d -r- "$APP" 2>&1 | sed -n 's/^# *designated => //p; s/^designated => //p')"
BID="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$APP/Contents/Info.plist" 2>/dev/null)"
echo "      designated requirement: ${DR:-none}"
if [ "$DEVID" = 1 ]; then
  case "$DR" in *"identifier \"$BID\""*"anchor apple generic"*"subject.OU"*) ok "DR = bundle id + Team ID (permissions survive updates)" ;;
    *) fail "designated requirement is not bundle id + Developer ID team: $DR" ;; esac
fi

# 5. Gatekeeper, the way a downloaded copy is judged; and the stapled tickets
if [ "$DEVID" = 1 ]; then
  if OUT="$("$SPCTL" -a -vv -t exec "$APP" 2>&1)"; then ok "spctl exec: $(printf '%s' "$OUT" | tr '\n' ' ')"
  else fail "spctl -a -vv -t exec: $OUT"; fi
  "$XCRUN" stapler validate "$APP" >/dev/null 2>&1 && ok "app ticket stapled" || fail "app has no stapled ticket"
  if [ -n "$DMG" ]; then
    "$CODESIGN" --verify --strict -vv "$DMG" >/dev/null 2>&1 && ok "DMG signed" || fail "DMG is not signed"
    if OUT="$("$SPCTL" -a -vv -t open --context context:primary-signature "$DMG" 2>&1)"; then ok "spctl open (DMG): $(printf '%s' "$OUT" | tr '\n' ' ')"
    else fail "spctl -a -t open --context context:primary-signature: $OUT"; fi
    "$XCRUN" stapler validate "$DMG" >/dev/null 2>&1 && ok "DMG ticket stapled" || fail "DMG has no stapled ticket"
  fi
fi

[ "$FAILS" = 0 ] && echo "all checks passed" || echo "$FAILS check(s) failed"
[ "$FAILS" = 0 ]
