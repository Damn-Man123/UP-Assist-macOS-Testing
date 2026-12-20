#!/bin/bash
# Launch UP Assist from this source tree with safe terminal diagnostics.
set -euo pipefail
cd "$(dirname "$0")"
PY=".venv/bin/python"
[ -x "$PY" ] || { echo "Run 'bash Setup.command' first." >&2; exit 1; }
export UP_ASSIST_LOG="${UP_ASSIST_LOG:-1}"
echo "Starting UP Assist source test (UP_ASSIST_LOG=$UP_ASSIST_LOG)."
exec "$PY" main.py "$@"
