#!/bin/bash
# Run only in the dedicated signing step of an approved private Actions job.
set -euo pipefail
umask 077
[[ ${GITHUB_ACTIONS:-} == true && ${OWNER_APPROVED_APPLE_UPLOAD:-} == 1 && $# == 2 ]] || {
  echo "An approved hosted signing step is required." >&2
  exit 1
}
app=$1
dmg=$2
[[ -d "$app" && -f "$dmg" ]]
: "${MACOS_CERTIFICATE_P12_BASE64:?Missing P12}"
: "${MACOS_CERTIFICATE_PASSWORD:?Missing certificate password}"
: "${MACOS_SIGN_IDENTITY:?Missing Developer ID Application identity}"
: "${MACOS_NOTARY_KEY_P8_BASE64:?Missing Apple team API key}"
: "${MACOS_NOTARY_KEY_ID:?Missing team key ID}"
: "${MACOS_NOTARY_ISSUER_ID:?Missing issuer ID}"
[[ "$MACOS_SIGN_IDENTITY" == "Developer ID Application: "* ]]

work=$(mktemp -d "${RUNNER_TEMP:?}/upassist-sign.XXXXXXXX")
chain="$work/build.keychain-db"
original=()
while IFS= read -r name; do
  [[ -z "$name" ]] || original+=("$name")
done < <(security list-keychains -d user | sed -E 's/^[[:space:]]*"//;s/"$//')
[[ ${#original[@]} -gt 0 ]]
cleanup() {
  security list-keychains -d user -s "${original[@]}" || true
  security delete-keychain "$chain" 2>/dev/null || true
  rm -f "$work/sign.p12" "$work/AuthKey.p8" "$work/submission.json" "$work/app.zip"
  rmdir "$work" || true
}
trap cleanup EXIT
printf '%s' "$MACOS_CERTIFICATE_P12_BASE64" | /usr/bin/base64 -D > "$work/sign.p12"
printf '%s' "$MACOS_NOTARY_KEY_P8_BASE64" | /usr/bin/base64 -D > "$work/AuthKey.p8"
unset MACOS_CERTIFICATE_P12_BASE64 MACOS_NOTARY_KEY_P8_BASE64
password=$(openssl rand -hex 32)
security create-keychain -p "$password" "$chain"
security set-keychain-settings -lut 2400 "$chain"
security unlock-keychain -p "$password" "$chain"
security import "$work/sign.p12" -k "$chain" -P "$MACOS_CERTIFICATE_PASSWORD" -T /usr/bin/codesign >/dev/null
unset MACOS_CERTIFICATE_PASSWORD
rm -f "$work/sign.p12"
security set-key-partition-list -S apple-tool:,apple:,codesign: -s -k "$password" "$chain" >/dev/null
unset password
security list-keychains -d user -s "$chain" "${original[@]}"

# Walk real Mach-O files and nested bundles from the inside out. Keep hardened runtime.
python3.12 - "$app" "$chain" <<'PY'
import os
from pathlib import Path
import subprocess
import sys
from scripts.macos.verify import MACH

app = Path(sys.argv[1])
def sign(path):
    subprocess.run(["codesign", "--force", "--timestamp", "--options", "runtime",
                    "--keychain", sys.argv[2], "--sign", os.environ["MACOS_SIGN_IDENTITY"], path],
                   check=True)

for folder, _, files in os.walk(app, topdown=False):
    root = Path(folder)
    for name in files:
        path = root / name
        if not path.is_symlink():
            with path.open("rb") as stream:
                native = stream.read(4).hex() in MACH
            if native:
                sign(path)
    if root.suffix in (".framework", ".app", ".xpc", ".appex"):
        sign(root)
PY
codesign --verify --deep --strict "$app"
notarize() {
  xcrun notarytool submit "$1" --key "$work/AuthKey.p8" --key-id "$MACOS_NOTARY_KEY_ID" \
    --issuer "$MACOS_NOTARY_ISSUER_ID" --wait --output-format json > "$work/submission.json"
  python3.12 - "$work/submission.json" <<'PY'
import json, sys
from pathlib import Path
result = json.loads(Path(sys.argv[1]).read_text())
if result.get("status") != "Accepted":
    raise SystemExit("Apple did not accept this submission. Review the private notary history.")
PY
}
ditto -c -k --keepParent "$app" "$work/app.zip"
notarize "$work/app.zip"
xcrun stapler staple "$app"
xcrun stapler validate "$app"
# Include the stapled app inside the final signed disk image.
sh scripts/macos/make-dmg.sh "$app" "$dmg"
codesign --force --timestamp --keychain "$chain" --sign "$MACOS_SIGN_IDENTITY" "$dmg"
codesign --verify --strict "$dmg"
notarize "$dmg"
xcrun stapler staple "$dmg"
xcrun stapler validate "$dmg"
