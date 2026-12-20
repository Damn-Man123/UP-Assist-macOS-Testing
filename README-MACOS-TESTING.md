# UP Assist macOS Testing v1.4.0 — PRIVATE / HOLD

Lightweight native macOS source-test package for the v1.4.0 hotfix. Do not redistribute.
Source revision: `v1.4.0-macos-testing-2026-12-20` (see `SOURCE-REVISION.txt`).

## Requirements
- macOS 14.4 or later, native Terminal (not Rosetta), ARM64 or Intel.
- `python3.12`. Network access is needed once for the pinned packages in `requirements.txt`.
- Keep `.venv` between updates. Never commit credentials or conversation data.

## Setup, launch, update
1. Unzip and open Terminal. Type `cd `, drag this folder into Terminal, press Return.
2. Run `bash Setup.command`: keeps or creates `.venv`, installs pinned requirements, runs
   `pip check`, prints safe diagnostics, then runs the complete offline regression suite.
3. Run `bash Launch.command`: starts UP Assist from source with `UP_ASSIST_LOG=1` diagnostics
   in Terminal. `bash Launch.command --diagnose` prints version, revision and permission status
   without opening the window.
4. Run `bash Update.command`: fast-forward pulls this private repo when a git remote is
   configured, then reruns Setup while keeping `.venv`.

If `./Setup.command` is blocked, run `bash Setup.command` (or `chmod +x *.command`).
If macOS blocks a downloaded file or prompts for privacy access, keep protections enabled and
review System Settings → Privacy & Security.

## Manual native checks (not covered by offline tests)
- Footer shows `UP Assist v1.4.0`; `--diagnose` shows the source revision and Qt/Python versions.
- Shortcuts: press each assigned shortcut while another app has focus. Allow UP Assist in
  System Settings → Privacy & Security → Input Monitoring if prompted or if shortcuts do not
  fire, then return to UP Assist and retest. Denial must leave the rest of the app usable.
- Overlay/Mini: switch to another ordinary app, use Cmd+Tab, minimize/unminimize. Overlay/Mini
  should stay above normal windows and remain visible after app deactivation. Desktop keeps
  standard window behavior.
- Full-screen/Spaces: test Safari/Chrome normal and native full-screen, entering/exiting
  full-screen, Ctrl+Left/Right Space switching, trackpad Space swipe, multiple displays and
  Stage Manager on/off. Record any protected-app or OS limitation; do not bypass security.
- Click-through recovery: requires Overlay, the status/tray icon and a registered Show shortcut.
  Verify the indicator, Show shortcut, Open UP Assist menu and recovery loss fallback.
- Check no unexpected focus switching, Space switching, Dock/menu-bar regression, or loss of
  history, drafts and stored credentials. Use synthetic data; live provider calls are not needed.

## Contents and exclusions
Contains only source, tests, pinned requirements, the three `.command` files and documentation.
Excludes API keys, credentials, conversation databases, virtual environments, Windows
executables, build outputs, caches and GitHub Actions. Setup tests are offline/simulated;
native macOS acceptance remains pending, so release status stays HOLD.
