#!/bin/sh
# Native builds from a local wheel directory. Hosted packaging finishes in the workflow.
set -eu
cd "$(dirname "$0")"
[ "$(uname -s)" = Darwin ] || { echo "Build on a native Mac"; exit 1; }
ARCH=$(uname -m)
case "$ARCH" in
  arm64) LABEL=macOS-arm64 ;;
  x86_64) LABEL=macOS-x86_64 ;;
  *) echo "Unsupported architecture"; exit 1 ;;
esac
if [ "$(sysctl -in sysctl.proc_translated 2>/dev/null || true)" = 1 ]; then
  echo "Use a native shell, not Rosetta"; exit 1
fi
if [ "$#" -gt 0 ]; then
  [ "$#" = 2 ] && [ "$1" = --arch ] && [ "$2" = "$ARCH" ] || {
    echo "Use sh build-macos.sh --arch $ARCH on this host"; exit 1; }
fi
# Require private local wheels. This script never contacts a package index.
: "${UP_ASSIST_WHEELS:?Set UP_ASSIST_WHEELS to the approved absolute wheel directory}"
case "$UP_ASSIST_WHEELS" in /*) ;; *) echo "Use an absolute local path"; exit 1 ;; esac
[ -d "$UP_ASSIST_WHEELS" ] || { echo "Missing wheel directory"; exit 1; }
export PIP_CONFIG_FILE=/dev/null PIP_NO_INDEX=1 PIP_DISABLE_PIP_VERSION_CHECK=1
unset PYTHONPATH PYTHONHOME PIP_FIND_LINKS
mkdir -p .work
export TMPDIR="$PWD/.work" PIP_CACHE_DIR="$PWD/.work/cache" PYINSTALLER_CONFIG_DIR="$PWD/.work"
export MACOSX_DEPLOYMENT_TARGET=14.4
VENV=".venv-mac-$ARCH"
[ ! -e "$VENV" ] || { echo "Use a clean extraction for each native build"; exit 1; }
python3.12 -m venv "$VENV"
PY="$VENV/bin/python"
"$PY" - "$ARCH" <<'PY'
import platform, sys
if sys.version_info[:2] != (3, 12) or platform.machine() != sys.argv[1]:
    sys.exit("Use native CPython 3.12")
if tuple(map(int, platform.mac_ver()[0].split(".")[:2])) < (14,4):
    sys.exit("Requires macOS 14.4 or later")
PY
VERSION=$("$PY" -c 'import upassist; print(upassist.VERSION)')
OUT="dist/v$VERSION-macos-$ARCH"
BUNDLE="$OUT/UP Assist.app"
DMG="$OUT/UP-Assist-v$VERSION-$LABEL.dmg"
[ ! -e "$OUT" ] || { echo "Preserve $OUT and use a clean build workspace"; exit 1; }
"$PY" -m pip install --no-index --find-links "$UP_ASSIST_WHEELS" --only-binary=:all: -r requirements-build.txt
"$PY" -m pip check
if [ "${UP_ASSIST_HOSTED:-0}" = 1 ]; then
  "$PY" -c 'from scripts.macos.hosted import run_tests; run_tests()'
else
  "$PY" -m unittest discover -s tests
fi
"$PY" build_app.py --arch "$ARCH"
"$PY" scripts/macos/verify.py "$BUNDLE" "$ARCH"
sh scripts/macos/make-dmg.sh "$BUNDLE" "$DMG"
# Hosted jobs use a separate, secret-scoped signing step and mandatory final verification.
if [ "${UP_ASSIST_HOSTED:-0}" = 1 ]; then
  exit 0
fi
if [ "${SIGN_AND_NOTARIZE:-0}" = 1 ]; then
  [ "${OWNER_APPROVED_APPLE_UPLOAD:-0}" = 1 ] || { echo "Notarization requires owner approval"; exit 1; }
  bash scripts/macos/sign-and-notarize.sh "$BUNDLE" "$DMG"
  spctl --assess --type execute "$BUNDLE"
fi
"$PY" scripts/macos/verify.py "$BUNDLE" "$ARCH" --dmg "$DMG"
"$PY" -m pip list --format=freeze > "$OUT/resolved-$LABEL.txt"
(
  cd "$OUT"
  shasum -a 256 "UP-Assist-v$VERSION-$LABEL.dmg" "UP Assist.app/Contents/MacOS/UP Assist" > SHA256SUMS
  {
    echo "UP Assist $VERSION · HOLD · $LABEL"
    sw_vers
    echo "Native slices, offline tests, signatures and DMG integrity passed."
    echo "Temporary DMG copy after eject passed dependency imports, GUI startup, shutdown and test Keychain round trips."
    echo "Apple signing and notarization option ${SIGN_AND_NOTARIZE:-0}"
    echo "Finder installation, Gatekeeper on the target Mac and functional acceptance remain pending. See MACOS-INSTALLATION.md."
    cat SHA256SUMS
  } > "verification-$LABEL.txt"
)
