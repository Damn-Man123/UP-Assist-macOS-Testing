# UP Assist v1.4.0 | Private macOS build source | HOLD

This folder is source for GitHub Actions. An approved successful run produces a DMG containing UP Assist.app. The source ZIP cannot install UP Assist. Keep the repository, logs and downloads private. No release, deployment, provider traffic or publication is part of this workflow.

## Window controls in v1.4.0

With the pinned dependencies installed under Python 3.12, run `python main.py` from this directory. Desktop opens first. Select the inset-window icon to open Overlay. Drag its title strip to move it and its lower-right grip to resize it. The monitor returns to Desktop. Select **Collapse to Mini Mode** beside the X to show the draggable logo. Click the logo to reopen Overlay or right-click it for the menu.

Desktop shows the taskbar or Dock entry and the Windows tray or macOS status icon. Overlay and Mini hide both. Click-through temporarily restores the tray or status icon. Closing with X hides the window and keeps the icon, session and active requests available. Use the icon to restore a mode or choose Quit. If the tray is unavailable, Hide minimizes Desktop. Right-click the Desktop overlay button for the same menu. A second launch also activates the existing process.

In **Settings → Window & Overlay**, choose a startup mode, preview opacity in Overlay or reset window positions. Login startup is opt-in for an installed build. Click-through requires a working Show shortcut and tray or status menu. Use Show or Open UP Assist to recover input. It starts off on each launch. In **Shortcuts**, Overlay and Desktop are unassigned until you choose combinations.

## 1. Upload from Windows after approval

1. Use an owner-controlled GitHub account. Check private Actions usage, included minutes, spending controls and storage first. Standard hosted Mac minutes may incur charges. Obtain approval for uploading source, using the service and any charges before proceeding. Each selected architecture uses one standard runner for up to 40 minutes. Start with ARM64 only.
2. In GitHub choose **New repository**, select the correct owner, name it `up-assist-macos-private`, choose **Private**, and leave README, license and gitignore initialization off. Create the empty repository. Verify the Private badge. Restrict write access to trusted maintainers.
3. Use Git for Windows with an approved commit identity and credential manager. If starting from the ZIP, verify its SHA-256 against the supplied sidecar, then extract it into a new empty folder. Open PowerShell **inside the extracted source root** containing `main.py` and `.github`. Never initialize or push the parent project or the ZIP itself. Do not put passwords, access tokens, API keys or signing files in this directory or in the remote URL.
4. Run this first block only in that fresh source folder.

```powershell
if (-not (Test-Path -LiteralPath '.github\workflows\build-macos.yml')) { throw 'Wrong directory' }
if (Test-Path -LiteralPath '.git') { throw 'Use a fresh directory' }
git init -b main
git add -- .
git diff --cached --name-only
git diff --cached --check
```

5. Review the staged list against the explicit file allowlist in `.gitignore`. Include the hidden `.github/workflows/build-macos.yml` and `.gitattributes`. Stop if you see any unrelated or sensitive file. For this kit expect 52 files. Use the actual GitHub owner in place of `OWNER` below. Review the remote before running the push line. Authenticate through the normal Git credential prompt. A token, if required by policy, needs permission to write repository contents and workflow files. Never paste it into shell commands.

```powershell
git commit -m "Prepare private UP Assist v1.4.0 macOS testing builds"
git remote add origin https://github.com/OWNER/up-assist-macos-private.git
git remote -v
git push --set-upstream origin main
```

Confirm the repository is still private, `main` is the default branch, and the workflow file appears at the repository root under `.github/workflows/`. No push starts this workflow.

## 2. Enable Actions

In **Settings > Actions > General**, enable Actions and allow GitHub-authored actions under the applicable organization policy. Only `actions/checkout`, `actions/setup-python` and `actions/upload-artifact` are used, pinned to full commits. Allow read access to contents and at least seven days of artifact retention. No personal access token, provider key or Apple secret is needed for the default testing build. Ask the administrator if an organization policy prevents a required action.

## 3. Run Apple Silicon first

Open **Actions > Build macOS testing packages > Run workflow**. Select the default branch, set architecture to `arm64`, leave signing unchecked, and confirm **Run workflow** once. Check the run's commit. Only `workflow_dispatch` is enabled. The job skips a public repository or any other ref. The workflow never schedules automatic retries. A new dispatch or re-run consumes additional runner time.

| Selection | Standard macOS runner | Python 3.12 | DMG |
| --- | --- | --- | --- |
| `arm64` | `macos-15` | arm64 | `UP-Assist-v1.4.0-macOS-arm64.dmg` |
| `x86_64` | `macos-15-intel` | x64 | `UP-Assist-v1.4.0-macOS-x86_64.dmg` |
| `both` | One job on each | Native per job | Two separate artifacts |

The workflow rejects mismatched or translated processes. Apple Silicon support is architecture based. Check the [standard runner table](https://docs.github.com/en/actions/reference/runners/github-hosted-runners) and current account availability before dispatch. No larger runners or self-hosted setup are required.

## 4. Download and verify

Open the successful run's **Summary > Artifacts** within seven days. Download the matching `UP-Assist-v1.4.0-macOS-arm64-attempt-N` or `UP-Assist-v1.4.0-macOS-x86_64-attempt-N` ZIP. Extract each into its own directory so the reports remain separate. A successful architecture can produce an artifact even if its sibling fails. Verify the intended job, attempt and source commit.

Open PowerShell in the extracted artifact directory and run the following check. Stop on any mismatch.

```powershell
$lines = @(Get-Content -LiteralPath .\SHA256SUMS.txt)
if ($lines.Count -ne 3) { throw 'Incomplete checksum file' }
foreach ($line in $lines) {
    if ($line -notmatch '^([0-9a-f]{64})  ([a-z0-9._-]+)$') { throw 'Bad checksum entry' }
    $expected = $Matches[1]
    $name = $Matches[2]
    $actual = (Get-FileHash -LiteralPath $name -Algorithm SHA256 -ErrorAction Stop).Hash
    if ($actual -ne $expected) { throw "Mismatch for $name" }
    Write-Output "OK $name"
}
```

Read `MACOS-BUILD-REPORT.txt` and follow [the installation guide](MACOS-INSTALLATION.md) on the matching Mac. The application bundle travels inside the DMG to preserve its native structure. The report and checksums apply only to that run. A successful hosted job does not establish physical acceptance.

## 5. Diagnose a failed run

Open **Actions > run > failed job**, expand the first red step and check the first error. Keep logs private. Record only the step, commit, architecture, attempt and sanitized failure. Never share secrets, conversation text or images.

- **Workflow missing, skipped or queued** — confirm the default branch, private visibility, Actions policy, write permission, runner label availability, budget and job queue. A skipped job produces no package.
- **Setup or wheels** — compare runner architecture, Python version, index accessibility and wheel availability for the pinned versions. Dependencies download from PyPI into a fresh runner directory. Installation uses that directory offline, with binary wheels only. Fix compatibility before retrying. The report records resolved versions because transitive dependencies and the Python patch release can change.
- **Tests or build** — check `pip check`, the first failing test, PyInstaller messages and Keychain availability. The suite runs offscreen with simulated providers and currently contains 239 tests; `hosted.py` rejects fewer than 232 tests. Only Windows-specific skips are accepted. The real temporary Keychain smoke check must succeed on the runner. A PyInstaller warning about `/System/Library/Frameworks/Carbon.framework/Carbon` is expected: Carbon is an OS framework loaded at runtime, not a bundled library.
- **Signing** — inspect secret names, certificate validity, identity, team key permissions and Apple's private notary history. A failed signed run does not fall back to an unsigned artifact.
- **Verification or upload** — inspect the first failing architecture, deployment floor, external dependency, signature, DMG mount, Applications link, copied app, frozen import, Keychain or checksum check. A deployment failure reports the bundle-relative binary path, architecture, detected `LC_BUILD_VERSION`/`LC_VERSION_MIN_MACOSX` targets and permitted `<= 14.4.0`. Dependency failures name the binary, architecture, dependency and reason. macOS pins Qt/Shiboken 6.9.3 (12.0 slice floor) because 6.12.x macOS slices require 26.0; Windows keeps 6.12.0. The verifier resolves bundled `@rpath` through `LC_RPATH`, plus `@loader_path`/`@executable_path` and in-bundle symlinks, and rejects unresolved or external references. Do not bypass a failing gate. For upload errors verify Actions storage and retention policy. No failed job should be treated as a verified build.
- Review and push only an approved correction. Dispatch manually for the required architecture. Use **Re-run failed jobs** only when the same commit is appropriate and another run is authorized.

## 6. Intel and future versions

For Intel later, repeat step 3 using `x86_64`. Choose `both` only when both jobs are authorized. Repeat step 4 per artifact.

For a future approved version, start with a clean branch of this private repository. Refresh only reviewed source, tests, build scripts and pinned requirements. Update `VERSION` in `upassist/__init__.py`, version-specific assertions, the minimum expected test count, docs and the allowlist for any new paths. Recheck runner support and official action pins. Review the complete diff, run offline tests and merge the reviewed change to the default branch. Manually dispatch the new version. Installer names and report versions derive from `VERSION`. Preserve older artifacts separately in approved private storage before expiration.

## Optional Developer ID and notarization

Default builds use ad-hoc code signing without Developer ID or Apple submission. macOS can block them. Never change Gatekeeper, remove quarantine or bypass a security restriction.

Only a trusted owner should enable signing. Protect the default branch, restrict repository writers and review all workflow, build and dependency changes before adding secrets. After separate authorization to store signing materials with GitHub and submit the app and DMG to Apple, open **Settings > Secrets and variables > Actions > New repository secret**. Use values from the authorized Apple developer team.

| Secret | Value |
| --- | --- |
| `MACOS_CERTIFICATE_P12_BASE64` | Single-line Base64 of an encrypted Developer ID Application P12 with its private key |
| `MACOS_CERTIFICATE_PASSWORD` | Password for that P12 |
| `MACOS_SIGN_IDENTITY` | Exact full Developer ID Application identity including team ID |
| `MACOS_NOTARY_KEY_P8_BASE64` | Single-line Base64 of the team App Store Connect API private key file |
| `MACOS_NOTARY_KEY_ID` | ID of that team key |
| `MACOS_NOTARY_ISSUER_ID` | Team issuer UUID |

Use an approved local secrets tool for encoding. Never use online converters. Select the signing checkbox only for an approved run. Only that step receives these secrets. It imports the identity into a temporary keychain, signs native code with hardened runtime, submits and staples the app, rebuilds the DMG with that app, signs and submits the image and staples it. The final step validates signatures, tickets and runner assessments. Keep target-device Gatekeeper checks pending until physically performed.

GitHub documents [manual runs](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/manually-run-a-workflow) and [artifact downloads](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/download-workflow-artifacts).
