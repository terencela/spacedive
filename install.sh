#!/bin/sh
# Spacedive installer for macOS 14+ (Apple Silicon or Intel). No sudo. Safe to run again (it updates).
#
#   curl -fsSL https://raw.githubusercontent.com/terencela/spacedive/main/install.sh | sh
#
# What it does:
#   1. installs uv (Astral's official installer) if it is missing
#   2. puts the code in ~/.spacedive (git clone, or a tarball when git is not available) and runs `uv sync`
#   3. builds ~/Applications/Spacedive.app on this Mac (needs Xcode Command Line Tools; without them it downloads
#      the prebuilt app). Built or fetched by curl, the app has no quarantine flag, so no Gatekeeper warning.
#   4. builds the buddy cursor if Xcode Command Line Tools are there (skipped otherwise)
#   5. links `spacedive` into ~/.local/bin
#   6. checks your OpenRouter key with OpenRouter, then stores it in the macOS Keychain (service "spacedive");
#      0600 .env file as fallback
#
# Settings (environment): OPENROUTER_API_KEY, SPACEDIVE_DIR, SPACEDIVE_APP, SPACEDIVE_HOME, SPACEDIVE_BIN,
# SPACEDIVE_BRANCH, SPACEDIVE_SOURCE (install from a local folder), SPACEDIVE_OFFLINE=1 (uv from its cache only),
# SPACEDIVE_NO_PROMPT=1 (never ask for the key), SPACEDIVE_NO_KEYCHAIN=1 / SPACEDIVE_KEYCHAIN=<file> (key store).
set -eu

OWNER="${SPACEDIVE_OWNER:-terencela}"
REPO="${SPACEDIVE_REPO:-spacedive}"
BRANCH="${SPACEDIVE_BRANCH:-main}"
DIR="${SPACEDIVE_DIR:-$HOME/.spacedive}"
APP="${SPACEDIVE_APP:-$HOME/Applications/Spacedive.app}"
DATA="${SPACEDIVE_HOME:-$HOME/Library/Application Support/Spacedive}"
BIN="${SPACEDIVE_BIN:-$HOME/.local/bin}"
GIT_URL="https://github.com/$OWNER/$REPO.git"
TARBALL_URL="https://github.com/$OWNER/$REPO/archive/refs/heads/$BRANCH.tar.gz"
APP_ZIP_URL="https://github.com/$OWNER/$REPO/releases/latest/download/Spacedive-app.zip"
MARKER=".spacedive-install"

say() { printf '%s\n' "$*"; }
step() { printf '\n==> %s\n' "$*"; }
die() { printf '\nSpacedive install stopped: %s\n' "$*" >&2; exit 1; }

# ------------------------------------------------------------------ 0. this Mac
step "Checking this Mac"
[ "$(uname -s)" = "Darwin" ] || die "Spacedive runs on macOS only."
[ "$(id -u)" != "0" ] || die "do not run the installer with sudo; run it as yourself."
MACOS="$(sw_vers -productVersion)"
MAJOR="${MACOS%%.*}"
[ "$MAJOR" -ge 14 ] 2>/dev/null || die "macOS 14 (Sonoma) or newer is needed; found $MACOS."
ARCH="$(uname -m)"
case "$ARCH" in arm64|x86_64) ;; *) die "unknown processor $ARCH." ;; esac
HAVE_CLT=0
/usr/bin/xcode-select -p >/dev/null 2>&1 && HAVE_CLT=1
say "macOS $MACOS, $ARCH, Xcode Command Line Tools: $([ $HAVE_CLT = 1 ] && echo yes || echo no)"

# ------------------------------------------------------------------ 1. uv
step "uv (Python package manager)"
ORIG_PATH="$PATH"
export PATH="$BIN:$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
UV="$(command -v uv 2>/dev/null || true)"
if [ -z "$UV" ]; then
  [ "${SPACEDIVE_OFFLINE:-0}" = 1 ] && die "uv is missing and SPACEDIVE_OFFLINE=1."
  say "installing uv with Astral's installer (https://astral.sh/uv)"
  curl -LsSf https://astral.sh/uv/install.sh | env UV_NO_MODIFY_PATH=1 sh >/dev/null
  UV="$(command -v uv 2>/dev/null || echo "$HOME/.local/bin/uv")"
  [ -x "$UV" ] || die "uv did not install. Try: curl -LsSf https://astral.sh/uv/install.sh | sh"
fi
say "uv: $UV ($("$UV" --version 2>/dev/null | cut -d' ' -f2))"

# ------------------------------------------------------------------ 2. code
step "Code in $DIR"
if [ -e "$DIR" ] && [ ! -f "$DIR/$MARKER" ] && [ -n "$(ls -A "$DIR" 2>/dev/null)" ]; then
  die "$DIR exists and was not made by this installer. Move it away, or set SPACEDIVE_DIR to another folder."
fi
mkdir -p "$DIR"
if [ -n "${SPACEDIVE_SOURCE:-}" ]; then
  say "copying from $SPACEDIVE_SOURCE"
  rsync -a --delete --exclude .git --exclude .venv --exclude bin --exclude "$MARKER" --exclude runs --exclude '.env*' \
    --exclude __pycache__ --exclude .pytest_cache --exclude .ruff_cache --exclude .claude --exclude dist "$SPACEDIVE_SOURCE/" "$DIR/"
elif [ -d "$DIR/.git" ] && [ $HAVE_CLT = 1 ]; then
  say "updating (git pull)"
  git -C "$DIR" pull --ff-only --quiet || die "git pull failed in $DIR (local changes?). Fix it there, or remove $DIR and run again."
elif [ $HAVE_CLT = 1 ] && [ -z "$(ls -A "$DIR" | grep -v "^$MARKER\$" || true)" ]; then
  say "cloning $GIT_URL"
  git clone --quiet --depth 1 --branch "$BRANCH" "$GIT_URL" "$DIR.tmp" || die "git clone failed: $GIT_URL"
  cp -R "$DIR.tmp/." "$DIR/" && rm -rf "$DIR.tmp"
else
  say "downloading $TARBALL_URL"
  T="$(mktemp -d)"
  curl -fsSL "$TARBALL_URL" | tar -xz -C "$T" || die "download failed: $TARBALL_URL"
  SRC="$(find "$T" -mindepth 1 -maxdepth 1 -type d | head -1)"
  rsync -a --delete --exclude .venv --exclude bin --exclude "$MARKER" --exclude runs --exclude '.env*' "$SRC/" "$DIR/"
  rm -rf "$T"
fi
date -u +%Y-%m-%dT%H:%M:%SZ > "$DIR/$MARKER"

step "Python and libraries (uv sync, about 300 MB the first time)"
UV_FLAGS=""
[ "${SPACEDIVE_OFFLINE:-0}" = 1 ] && UV_FLAGS="--offline"
# The app loads libpython itself, so Python must be uv's own build (it ships lib/libpython3.12.dylib).
export UV_PYTHON_PREFERENCE=only-managed
[ -z "$UV_FLAGS" ] && "$UV" python install 3.12 >/dev/null 2>&1 || true
( cd "$DIR" && unset VIRTUAL_ENV UV_PROJECT_ENVIRONMENT && "$UV" sync --frozen --no-dev --python 3.12 --quiet $UV_FLAGS ) \
  || die "uv sync failed. Run it by hand to see why: cd \"$DIR\" && uv sync --frozen --no-dev --python 3.12"
PY="$DIR/.venv/bin/python"
"$PY" -c "import spacedive.main" || die "the Python code does not import; see the error above."
say "ok: $("$PY" -c 'import sys; print(sys.version.split()[0])')"

# ------------------------------------------------------------------ 3. buddy cursor (optional)
step "Buddy cursor"
if [ $HAVE_CLT = 1 ] && command -v swiftc >/dev/null 2>&1; then
  if [ ! -x "$DIR/bin/spacedive-buddy" ] || [ -n "$(find "$DIR/apps/mac/buddy" -newer "$DIR/bin/spacedive-buddy" -name '*.swift' 2>/dev/null)" ]; then
    if mkdir -p "$DIR/bin" && zsh -c 'source "$1/apps/mac/scripts/swift-sdk.sh" && spacedive_pick_sdk && swiftc -O -swift-version 5 -o "$1/bin/spacedive-buddy" "$1"/apps/mac/buddy/*.swift' _ "$DIR" >/dev/null 2>&1; then
      say "built"
    else
      say "skipped (swiftc failed); Spacedive uses a plain pointer instead"
    fi
  else
    say "up to date"
  fi
else
  say "skipped (no Xcode Command Line Tools); Spacedive uses a plain pointer instead"
fi

# ------------------------------------------------------------------ 4. the app (holds the macOS permissions)
step "Spacedive.app in $(dirname "$APP")"
APP_OK=0
if [ $HAVE_CLT = 1 ]; then
  R="$(sh "$DIR/apps/mac/app/install-app.sh" "$APP")" || die "building the app failed."
  case "$R" in
    unchanged) say "up to date (permissions you gave it stay valid)" ;;
    rebuilt) say "rebuilt (the launcher or signing changed): macOS will ask once more for its permissions; from now on rebuilds keep them" ;;
    "rebuilt (same stable signature"*) say "rebuilt with the same stable signature: the permissions you gave it stay valid" ;;
    *) say "built on this Mac (no Gatekeeper warning)" ;;
  esac
  APP_OK=1
elif [ -x "$APP/Contents/MacOS/Spacedive" ]; then
  say "already there"
  APP_OK=1
else
  say "no Xcode Command Line Tools: downloading the prebuilt app"
  T="$(mktemp -d)"
  if curl -fsSL "$APP_ZIP_URL" -o "$T/app.zip" && ditto -x -k "$T/app.zip" "$T/x" && [ -d "$T/x/Spacedive.app" ]; then
    mkdir -p "$(dirname "$APP")" && rm -rf "$APP" && mv "$T/x/Spacedive.app" "$APP"
    xattr -dr com.apple.quarantine "$APP" 2>/dev/null || true
    say "installed"
    APP_OK=1
  else
    say "could not download $APP_ZIP_URL"
    say "Install Xcode Command Line Tools (run: xcode-select --install), then run this installer again."
  fi
  rm -rf "$T"
fi
if [ $APP_OK = 1 ]; then
  # Tell the app's launcher where Python and the code are (it reads these three files on every start).
  mkdir -p "$DATA/runtime"
  "$PY" -c 'import sys, site; print(sys.base_prefix); print(site.getsitepackages()[0])' > "$DATA/runtime/paths"
  cp "$APP/Contents/Resources/VERSION" "$DATA/runtime/version"
  printf '%s\n' "$DIR" > "$DATA/runtime/src"
fi

# ------------------------------------------------------------------ 5. commands (before the key step, so `spacedive key set` exists if a key is refused)
step "Commands in $BIN"
mkdir -p "$BIN"
ln -sfn "$DIR/apps/mac/scripts/spacedive" "$BIN/spacedive"
say "spacedive -> $DIR/apps/mac/scripts/spacedive"
case ":$ORIG_PATH:" in *":$BIN:"*) ON_PATH=1 ;; *) ON_PATH=0 ;; esac

# ------------------------------------------------------------------ 6. OpenRouter key
step "OpenRouter key"
# spacedive/apikey.py does it all, the same code the app and `spacedive key` use: OPENROUTER_API_KEY if set, else the
# key already stored, else a hidden prompt on this terminal (3 tries). Each key is checked with OpenRouter (free
# request) before it is stored: Keychain (service "spacedive"), or a 0600 .env in $DATA when the Keychain refuses.
# The key never appears on a command line or in this script's output (only sk-or-v1-…last4).
KR=0
SPACEDIVE_HOME="$DATA" "$PY" -m spacedive.apikey install || KR=$?
[ "$KR" = 3 ] && die "OPENROUTER_API_KEY was refused (see above). Make a key at https://openrouter.ai/settings/keys,
  then run: $([ $ON_PATH = 1 ] && echo spacedive || echo "$BIN/spacedive") key set   (or this installer again with the new key)"
[ "$KR" = 0 ] || say "(key step did not finish; Spacedive asks for the key when you open it, or run: $([ $ON_PATH = 1 ] && echo spacedive || echo "$BIN/spacedive") key set)"

# ------------------------------------------------------------------ done
step "Done"
if [ $ON_PATH = 0 ]; then
  say "$BIN is not on your PATH yet. Add it once:"
  say "  echo 'export PATH=\"$BIN:\$PATH\"' >> ~/.zprofile && . ~/.zprofile"
fi
cat <<EOF

Start here:
  1. Double-click Spacedive in $(dirname "$APP")  (or run: spacedive)
       First time: it asks for anything missing (key, Accessibility, Input Monitoring, microphone),
       each with a button that opens the right page of System Settings.
  2. When it says "Ready": hold ⌃Space, say "open Safari", let go.

Check:           spacedive status     (5 lines: running, key, permissions, login, version)
Self test:       spacedive try        (30 s, touches nothing on screen)
Key:             spacedive key        (where it comes from, does it work)  ·  spacedive key set
Start at login:  spacedive login on
Stop:            menu-bar icon > Quit, or: spacedive stop
Update:          run this installer again
Uninstall:       spacedive uninstall          (keeps what Spacedive remembered about you)
                 spacedive uninstall --all    (removes that too)
By hand:         rm -rf "$APP" "$DIR" "$BIN/spacedive"; security delete-generic-password -s spacedive -a openrouter
                 (your memory stays in "$DATA")
EOF
