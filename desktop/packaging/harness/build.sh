#!/usr/bin/env bash
# Builds the harness shim that ships inside the app (macOS, Linux).
#
#   desktop/packaging/harness/build.sh [--out DIR]
#
# Output: <DIR>/harness-shim (default: desktop/packaging/harness/dist).
# A single executable that needs no Python on the user's machine (PyInstaller,
# one file). The sources are the vendored copy in ./src (synced from
# felix/harness).
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
out="$here/dist"
while [ $# -gt 0 ]; do
  case "$1" in
    --out) out="$2"; shift 2 ;;
    -h|--help) sed -n '2,9p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done
python="${PYTHON:-python3}"
build="$here/.build"
rm -rf "$build"
mkdir -p "$build" "$out"
if "$python" -m venv "$build/venv" >/dev/null 2>&1; then
  "$build/venv/bin/python" -m pip install --quiet --disable-pip-version-check pyinstaller
elif command -v uv >/dev/null 2>&1; then
  # A Debian without python3-venv: uv makes the venv and installs.
  uv venv --clear --quiet "$build/venv"
  uv pip install --quiet --python "$build/venv/bin/python" pyinstaller
else
  echo "python3 -m venv failed and uv is not installed" >&2
  exit 1
fi
"$build/venv/bin/python" -m PyInstaller --onefile --noconfirm --clean \
  --name harness-shim --distpath "$out" --workpath "$build/work" --specpath "$build" \
  --paths "$here/src" "$here/src/shim_main.py" >"$build/pyinstaller.log" 2>&1 || {
    tail -40 "$build/pyinstaller.log" >&2; exit 1; }
echo "built $out/harness-shim"
