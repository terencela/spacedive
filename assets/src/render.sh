#!/bin/sh
# Renders the README images from the HTML next to this script, at 2x, with headless Chrome. Each picture comes
# in a light and a dark variant (page?light, page?dark) for GitHub's two themes.
#   sh assets/src/render.sh            all images
#   sh assets/src/render.sh modes      one image (both variants)
#   sh assets/src/hook.sh              the moving hook (GIF), frame by frame
set -e
cd "$(dirname "$0")"
CHROME="${CHROME:-/Applications/Google Chrome.app/Contents/MacOS/Google Chrome}"
OUT=..

one() { # out-name page width height scale query [transparent]
  bg=""
  [ -n "$7" ] && bg="--default-background-color=00000000"
  "$CHROME" --headless=new --disable-gpu --hide-scrollbars --force-device-scale-factor="$5" $bg \
    --allow-file-access-from-files --window-size="$3,$4" --screenshot="$OUT/$1.png" "file://$PWD/$2.html$6" >/dev/null 2>&1
  echo "$OUT/$1.png"
}

pair() { # page width height [transparent]
  [ -n "$ONLY" ] && [ "$ONLY" != "$1" ] && return 0
  one "$1-light" "$1" "$2" "$3" 2 "?light" "$4"
  one "$1-dark" "$1" "$2" "$3" 2 "?dark" "$4"
}

ONLY="$1"
pair spacedive-logo 680 170 t
pair hero 1280 640
pair how-it-works 1280 680
pair pill-states 1280 300
pair companion-states 1280 560
pair modes 1280 806
pair compare 1280 680
pair app 1280 420
pair confirm 1280 470
if [ -z "$ONLY" ] || [ "$ONLY" = social ]; then one social social 1200 630 1 ""; fi
if [ -f speed-cost.html ] && { [ -z "$ONLY" ] || [ "$ONLY" = speed-cost ]; }; then one speed-cost speed-cost 1280 560 2 ""; fi
