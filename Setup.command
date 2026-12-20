#!/bin/bash
# UP Assist v1.4.0 macOS source-testing setup.
# Reuses a compatible .venv so updates keep the Python 3.12 environment.
set -euo pipefail
cd "$(dirname "$0")"

fail() { echo "Setup failed: $*" >&2; exit 1; }

[ "$(uname -s)" = "Darwin" ] || fail "Run this on macOS."
ARCH=$(uname -m)
case "$ARCH" in
  arm64|x86_64) ;;
  *) fail "Unsupported architecture: $ARCH (ARM64 or Intel required)." ;;
esac
if [ "$(sysctl -in sysctl.proc_translated 2>/dev/null || true)" = "1" ]; then
  fail "Use a native Terminal, not Rosetta."
fi
OSVER=$(sw_vers -productVersion)
command -v python3.12 >/dev/null 2>&1 || fail "Python 3.12 is required (for example: brew install python@3.12)."
PYBIN=$(command -v python3.12)
"$PYBIN" - "$ARCH" "$OSVER" <<'PY'
import platform, sys
arch, osver = sys.argv[1], sys.argv[2]
if sys.version_info[:2] != (3, 12):
    sys.exit("Python 3.12 is required, found " + platform.python_version())
if platform.machine() != arch:
    sys.exit("python3.12 architecture %s does not match this Mac (%s)" % (platform.machine(), arch))
if tuple(int(p) for p in osver.split(".")[:2]) < (14, 4):
    sys.exit("macOS 14.4 or later is required, found " + osver)
PY

VENV=".venv"
PY="$VENV/bin/python"
if [ -x "$PY" ]; then
  if "$PY" - "$ARCH" <<'PY' 2>/dev/null
import platform, sys
if sys.version_info[:2] != (3, 12) or platform.machine() != sys.argv[1]:
    sys.exit(1)
PY
  then
    echo "Keeping existing Python 3.12 environment (.venv)."
  else
    echo "Existing .venv is incompatible; creating a Python 3.12 environment."
    rm -rf "$VENV"
    "$PYBIN" -m venv "$VENV"
  fi
else
  [ ! -e "$VENV" ] || rm -rf "$VENV"
  echo "Creating Python 3.12 environment (.venv)."
  "$PYBIN" -m venv "$VENV"
fi

echo "Installing pinned dependencies from requirements.txt..."
"$PY" -m pip install --disable-pip-version-check -r requirements.txt
"$PY" -m pip check
"$PY" main.py --diagnose
echo "Running the complete offline regression suite..."
"$PY" -m unittest discover -s tests -v
echo "Setup complete. Start with: bash Launch.command"
