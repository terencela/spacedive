#!/bin/sh
# First start / update of the downloaded app: install Python and the libraries under $SPACEDIVE_HOME. Needs internet once.
# Developer test: SPACEDIVE_BOOTSTRAP_OFFLINE=1 uses uv's cache and the Python already on the machine.
set -eu
# AUTODO_* names still work.
SPACEDIVE_HOME="${AUTODO_HOME:-${SPACEDIVE_HOME:-}}"; SPACEDIVE_RESOURCES="${AUTODO_RESOURCES:-${SPACEDIVE_RESOURCES:-}}"
SPACEDIVE_BOOTSTRAP_OFFLINE="${AUTODO_BOOTSTRAP_OFFLINE:-${SPACEDIVE_BOOTSTRAP_OFFLINE:-0}}"
: "${SPACEDIVE_HOME:?}" "${SPACEDIVE_RESOURCES:?}"
SRC="$SPACEDIVE_RESOURCES/src"
mkdir -p "$SPACEDIVE_HOME/runtime" "$SPACEDIVE_HOME/bin"
note() { /usr/bin/osascript -e "display notification \"$1\" with title \"Spacedive\"" >/dev/null 2>&1 || true; }
case "$(defaults read -g AppleLanguages 2>/dev/null | sed -n 2p)" in
  *de*) note "Spacedive richtet sich einmalig ein (ca. 300 MB, braucht Internet). Das dauert einige Minuten." ;;
  *) note "Spacedive is setting itself up once (about 300 MB, needs internet). This takes a few minutes." ;;
esac

UV="$(command -v uv || true)"
[ -x "$SPACEDIVE_HOME/bin/uv" ] && UV="$SPACEDIVE_HOME/bin/uv"
OFFLINE=""
if [ "${SPACEDIVE_BOOTSTRAP_OFFLINE:-0}" = "1" ]; then
  OFFLINE="--offline"
elif [ -z "$UV" ]; then
  curl -LsSf https://astral.sh/uv/install.sh | UV_INSTALL_DIR="$SPACEDIVE_HOME/bin" UV_NO_MODIFY_PATH=1 sh >/dev/null
  UV="$SPACEDIVE_HOME/bin/uv"
fi
[ -n "$UV" ] || { echo "uv not found" >&2; exit 1; }

if [ -z "$OFFLINE" ]; then
  export UV_PYTHON_INSTALL_DIR="$SPACEDIVE_HOME/python"
  "$UV" python install 3.12
fi
export UV_PROJECT_ENVIRONMENT="$SPACEDIVE_HOME/venv"
"$UV" sync --project "$SRC" --frozen --no-dev --python 3.12 $OFFLINE
PY="$SPACEDIVE_HOME/venv/bin/python"
PYHOME="$("$PY" -c 'import sys; print(sys.base_prefix)')"
SITE="$("$PY" -c 'import site; print(site.getsitepackages()[0])')"
printf '%s\n%s\n' "$PYHOME" "$SITE" > "$SPACEDIVE_HOME/runtime/paths"
cp "$SPACEDIVE_RESOURCES/VERSION" "$SPACEDIVE_HOME/runtime/version"
note "Spacedive: set up. Starting."
