#!/bin/sh
# Prints the SHA-1 of a stable, self-signed code signing identity for builds on this Mac, creating it on first use.
#
# Why: an ad-hoc signature changes with every build, and macOS ties Accessibility, Input Monitoring, Microphone,
# Speech Recognition and Screen Recording to it, so every rebuild quietly drops them (System Settings still shows
# the switch on, for the old build). Signed with one fixed certificate, the designated requirement becomes
# "bundle id + this certificate", and the permissions survive rebuilds.
#
# The identity lives in its own keychain (never the login keychain), can be used by codesign only, never leaves
# this Mac, and is not a Developer ID: builds signed with it run only here. The keychain is not left on your
# keychain search list (sign-stable.sh adds it only while signing). Remove everything with:
#   security delete-keychain ~/Library/Keychains/spacedive-signing.keychain-db
#   rm ~/Library/Application\ Support/Spacedive/signing-keychain.pass
#
# Overrides (tests): SPACEDIVE_SIGN_KEYCHAIN, SPACEDIVE_SIGN_DIR, SPACEDIVE_SIGN_NAME, SECURITY, OPENSSL.
set -eu

NAME="${SPACEDIVE_SIGN_NAME:-Spacedive Local Signing}"
KC="${SPACEDIVE_SIGN_KEYCHAIN:-$HOME/Library/Keychains/spacedive-signing.keychain-db}"
SUPPORT="${SPACEDIVE_SIGN_DIR:-$HOME/Library/Application Support/Spacedive}"
PASSFILE="$SUPPORT/signing-keychain.pass"
SECURITY="${SECURITY:-security}"
OPENSSL="${OPENSSL:-openssl}"

case "$(basename "$KC")" in
  login.keychain*|System.keychain*) echo "error: refusing to use $KC; the identity gets its own keychain" >&2; exit 1 ;;
esac

identity() { "$SECURITY" find-certificate -c "$NAME" -Z "$KC" 2>/dev/null | awk '/SHA-1/{print $3; exit}'; }

if [ -f "$KC" ] && [ -f "$PASSFILE" ]; then
  "$SECURITY" unlock-keychain -p "$(cat "$PASSFILE")" "$KC"
  id="$(identity)"
  if [ -n "$id" ]; then echo "$id"; exit 0; fi
fi
[ ! -f "$KC" ] || { echo "error: $KC exists but its password file or identity is missing; delete it to start over" >&2; exit 1; }

command -v "$OPENSSL" >/dev/null 2>&1 || { echo "error: openssl is needed to create the local signing identity" >&2; exit 1; }
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
cat > "$WORK/cs.cnf" <<EOF
[req]
distinguished_name=dn
x509_extensions=ext
prompt=no
[dn]
CN=$NAME
[ext]
basicConstraints=critical,CA:false
keyUsage=critical,digitalSignature
extendedKeyUsage=critical,codeSigning
EOF
"$OPENSSL" req -x509 -newkey rsa:2048 -nodes -days 3650 -config "$WORK/cs.cnf" \
  -keyout "$WORK/key.pem" -out "$WORK/cert.pem" 2>/dev/null
P12PASS="$("$OPENSSL" rand -hex 16)"
# OpenSSL 3 needs -legacy for a PKCS#12 that `security import` reads; LibreSSL (macOS) has no such flag.
"$OPENSSL" pkcs12 -export -legacy -inkey "$WORK/key.pem" -in "$WORK/cert.pem" -name "$NAME" \
    -out "$WORK/id.p12" -passout "pass:$P12PASS" 2>/dev/null \
  || "$OPENSSL" pkcs12 -export -inkey "$WORK/key.pem" -in "$WORK/cert.pem" -name "$NAME" \
    -out "$WORK/id.p12" -passout "pass:$P12PASS"

mkdir -p "$SUPPORT" "$(dirname "$KC")"
( umask 077; "$OPENSSL" rand -hex 24 > "$PASSFILE" )
KCPASS="$(cat "$PASSFILE")"
OLD_KCS="$("$SECURITY" list-keychains -d user)"
"$SECURITY" create-keychain -p "$KCPASS" "$KC"
# create-keychain puts the new keychain on the search list: put the list back as it was.
eval "\"\$SECURITY\" list-keychains -d user -s $OLD_KCS"
"$SECURITY" set-keychain-settings "$KC"  # no auto-lock timeout
"$SECURITY" unlock-keychain -p "$KCPASS" "$KC"
"$SECURITY" import "$WORK/id.p12" -k "$KC" -P "$P12PASS" -T /usr/bin/codesign >/dev/null
# codesign may use the key without a dialog.
"$SECURITY" set-key-partition-list -S apple-tool:,apple: -s -k "$KCPASS" "$KC" >/dev/null
echo "    created the local signing identity \"$NAME\" in $KC" >&2
identity
