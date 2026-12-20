#!/bin/sh
# Build a drag-to-Applications DMG around a prepared UP Assist.app.
# Usage: sh scripts/macos/make-dmg.sh "/path/UP Assist.app" "/path/output.dmg"
set -eu
if [ "$#" -ne 2 ]; then
  echo "Usage: $0 \"/path/UP Assist.app\" \"/path/output.dmg\"" >&2
  exit 2
fi
APP=$1
DMG=$2
if [ ! -d "$APP" ]; then
  echo "Application bundle not found: $APP" >&2
  exit 1
fi
STAGE=$(mktemp -d "${TMPDIR:-/tmp}/upassist-dmg.XXXXXX")
trap 'rm -rf "$STAGE"' EXIT
ditto "$APP" "$STAGE/UP Assist.app"
ln -s /Applications "$STAGE/Applications"
rm -f "$DMG"
mkdir -p "$(dirname "$DMG")"
hdiutil create -volname "UP Assist" -srcfolder "$STAGE" -ov -format UDZO "$DMG"
hdiutil verify "$DMG"
echo "Created DMG: $DMG"
