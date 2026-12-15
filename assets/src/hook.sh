#!/bin/sh
# The README hook GIF, light and dark: hook.html rendered frame by frame at 2x with headless Chrome, scaled to
# 900 px and assembled with ffmpeg (one palette per GIF). Usage: sh assets/src/hook.sh
set -e
cd "$(dirname "$0")"
CHROME="${CHROME:-/Applications/Google Chrome.app/Contents/MacOS/Google Chrome}"
FPS=15
N=96  # 6.4 s
TMP="$(mktemp -d)"
frame() { # theme index
  t=$(awk "BEGIN { printf \"%.4f\", $2 / $FPS }")
  "$CHROME" --headless=new --disable-gpu --hide-scrollbars --force-device-scale-factor=2 --allow-file-access-from-files \
    --user-data-dir="$TMP/profile-$2" --window-size=900,560 --screenshot="$(printf '%s/%s/f%04d.png' "$TMP" "$1" "$2")" \
    "file://$PWD/hook.html?t=$t&$1" >/dev/null 2>&1
}
for theme in light dark; do
  mkdir -p "$TMP/$theme"
  i=0
  while [ "$i" -lt "$N" ]; do
    frame "$theme" "$i" &
    i=$((i + 1))
    [ $((i % 8)) -eq 0 ] && wait
  done
  wait
  ffmpeg -v error -y -framerate "$FPS" -i "$TMP/$theme/f%04d.png" \
    -vf "scale=900:-1:flags=lanczos,split[a][b];[a]palettegen=max_colors=256:stats_mode=diff[p];[b][p]paletteuse=dither=bayer:bayer_scale=4:diff_mode=rectangle" \
    -loop 0 "../spacedive-hook-$theme.gif"
  ls -la "../spacedive-hook-$theme.gif"
done
rm -rf "$TMP"
