# UP Assist for macOS | Private testing | HOLD

Use only packages from an authorized private Actions run. Do not redistribute. Read `MACOS-BUILD-REPORT.txt` for the version, commit, architecture and signing status. The deployment target is macOS 14.4 or later; macOS builds use Qt/Shiboken 6.9.3 (12.0 slice floor) rather than 6.12.x (which requires 26.0). The hosted verifier checks each Mach-O slice's architecture and deployment target and resolves bundled `@rpath`, `@loader_path` and `@executable_path` dependencies, rejecting unresolved or external references. Physical compatibility, visible launch, shortcuts and Keychain behavior on your machine still need verification.

## Select and verify the installer

1. In Apple menu > About This Mac, check the macOS version and processor. Choose `-macOS-arm64.dmg` for Apple Silicon and `-macOS-x86_64.dmg` for Intel. No specific chip generation is required. The ARM64 package must run natively.
2. Extract the downloaded artifact ZIP. Keep the four files together. In Terminal type `cd `, drag the extracted folder into Terminal, press Return, then run `shasum -a 256 -c SHA256SUMS.txt`. All three entries must say `OK`. Stop on any mismatch. These checks detect file changes. Verify the private run and commit separately to establish provenance.
3. A testing app without a Developer ID and notarization may be blocked by Gatekeeper. If the Mac blocks an app or offers a security warning, stop and request a correctly signed, notarized build or consult the administrator. Keep all security protections enabled.
4. Open the DMG and drag **UP Assist.app** onto **Applications**. Stop if Finder asks to replace an existing installation that must be preserved. Eject the image. Launch UP Assist from Applications, then quit normally and relaunch. Python, Homebrew, Rosetta and development tools are unnecessary.

## Record physical acceptance separately

Use a clean test account, synthetic content and no live API calls. Record the exact build, CPU architecture, OS, display configuration, signing status and pass, fail or untested for each item. Never include private screen contents or keys in reports.

- Check installation, Gatekeeper, startup, shutdown, duplicate launch, menu behavior, responsiveness and memory use. Confirm a second launch activates the same instance.
- For an optional offline Keychain smoke test after an authorized installation, run `"/Applications/UP Assist.app/Contents/MacOS/UP Assist" --check-credentials` in Terminal, followed immediately by `echo $?`. A zero exit indicates temporary random credential round trips and removal succeeded. No provider key is required.
- Test shortcut registration and conflicts, focus restoration, assistant toggle, draft preservation, and full and region capture on a blank test desktop with a nonblack test window. Check Retina and additional displays where available. Respect Screen Recording and Input Monitoring prompts for screenshots and the shortcut fallback, plus any Accessibility prompts, and any managed restrictions. Record any denial. Never submit the test capture.
- Verify Settings resizing, scrolling, Save and Cancel, compact and maximized layouts, both themes, rendering and copying of synthetic Markdown, equations and code. Check opt-in local history and Private Chat with test content where available. Leave anything requiring live access pending until separately authorized.
- Hosted offscreen tests and simulated provider responses do not establish browser focus, physical permissions, on-device Keychain behavior, visible rendering, live model access or sustained reliability. Keep release status HOLD.
