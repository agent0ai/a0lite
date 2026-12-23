#!/bin/sh
# A0 Lite installer and updater: copy A0 Lite into ~/.a0lite/app -> uv -> Python and venv -> `a0lite` command where the shell finds it, and `a0` when that name is free.
# The copy comes from the folder this script sits in when that is A0 Lite, otherwise from the latest release on GitHub, or the one A0LITE_VERSION names.
# An installation that is there is replaced; its virtual environment stays and is brought up to date.
set -eu

A0LITE_HOME="${A0LITE_HOME:-$HOME/.a0lite}"
BIN="${A0LITE_BIN:-$HOME/.local/bin}"
onpath() { case ":$PATH:" in *":$1:"*) ;; *) false ;; esac; }
[ -n "${A0LITE_BIN:-}" ] || onpath "$BIN" || ! onpath /usr/local/bin || [ ! -w /usr/local/bin ] || BIN=/usr/local/bin  # where the shell finds the command at once
REPO="${A0LITE_REPO:-https://github.com/agent0ai/a0lite}"
APP="$A0LITE_HOME/app"

SOURCE="$(cd "$(dirname "$0")" && pwd)"
NEW="$APP.new"  # the copy is made beside the installation and takes its place when it is whole
rm -rf "$NEW" && mkdir -p "$NEW"
if [ "${0##*/}" = install.sh ] && [ -f "$SOURCE/a0lite/core/kernel.py" ]; then
    tar -C "$SOURCE" --exclude=./.git --exclude=./.venv --exclude=./.env --exclude=./tmp --exclude=./build --exclude=./dist --exclude=__pycache__ -cf - . | tar -C "$NEW" -xf -
else
    [ -n "${A0LITE_VERSION:-}" ] || A0LITE_VERSION="$(curl -LsSf "$REPO/releases/latest/download/release.json" | sed -n 's/.*"version": *"\([^"]*\)".*/\1/p')"
    curl -LsSf "$REPO/archive/refs/tags/v$A0LITE_VERSION.tar.gz" | tar -xzf - --strip-components=1 -C "$NEW" || { echo "Could not download A0 Lite from $REPO" >&2; exit 1; }
fi
[ -f "$NEW/a0lite/core/kernel.py" ] || { echo "Could not get A0 Lite from $REPO" >&2; exit 1; }
rm -rf "$NEW/.github" "$NEW/tests"
[ ! -d "$APP/.venv" ] || mv "$APP/.venv" "$NEW/.venv"  # the virtual environment stays, uv brings it up to date
rm -rf "$APP" && mv "$NEW" "$APP"

CONFIG="$A0LITE_HOME/config/.a0lite"  # the user's own config, which lay beside the installation before
if [ ! -d "$CONFIG" ]; then
    mkdir -p "$CONFIG"
    for name in config.json .env AGENTS.md extensions plugins skills prompts; do
        [ ! -e "$A0LITE_HOME/$name" ] || mv "$A0LITE_HOME/$name" "$CONFIG/"
    done
fi

if ! command -v uv >/dev/null; then
    [ -x "$A0LITE_HOME/bin/uv" ] || curl -LsSf https://astral.sh/uv/install.sh | UV_UNMANAGED_INSTALL="$A0LITE_HOME/bin" sh
    PATH="$A0LITE_HOME/bin:$PATH"
fi

echo "Installing Python environment..."
OUT="$(UV_PYTHON_INSTALL_DIR="$A0LITE_HOME/python" UV_PYTHON_PREFERENCE=managed uv sync --project "$APP" --frozen --no-dev --no-install-project 2>&1)" || { echo "$OUT" >&2; exit 1; }  # what uv says matters when it fails

mkdir -p "$BIN"
printf '#!/bin/sh\nexec "%s/.venv/bin/python" "%s/a0lite/__main__.py" "$@"\n' "$APP" "$APP" > "$BIN/a0lite"
chmod +x "$BIN/a0lite"
[ -e "$BIN/a0" ] || command -v a0 >/dev/null || ln -s a0lite "$BIN/a0"  # the short name goes to whoever installs first

echo "A0 Lite installed in $A0LITE_HOME"
[ "$(readlink "$BIN/a0" 2>/dev/null)" = a0lite ] && NAME=a0 || NAME=a0lite  # the short name, when it is ours
onpath "$BIN" || { echo "Add '$BIN' to your PATH to run it as '$NAME'."; NAME="$BIN/$NAME"; }  # until then the full path works
echo "Run with command: $NAME"
