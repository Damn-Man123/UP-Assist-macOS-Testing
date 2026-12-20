#!/bin/bash
# Update this testing checkout while preserving the existing .venv.
set -euo pipefail
cd "$(dirname "$0")"
if [ -d .git ] && git remote get-url origin >/dev/null 2>&1; then
  echo "Pulling latest source; existing .venv is preserved."
  git pull --ff-only
else
  echo "No private Git remote found. Extract the new testing ZIP over the source files (keep .venv) and run Setup.command."
  echo "Re-running setup against the current source tree..."
fi
exec bash ./Setup.command
