"""Verify the final installer on its native runner before staging exactly four files."""
import argparse
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import unittest

from . import verify


WINDOWS_ONLY = {
    "test_acceptance.CaptureChecks.test_registered_hotkey_to_full_region_and_toggle": "Windows only",
    "test_desktop.Local.test_real_credential_manager": "Requires Windows",
    "test_desktop.Local.test_windows_hotkeys": "Native Windows",
    "test_matrix.Matrix.test_native_vault_across_processes": "Windows only",
    "test_shortcuts.ShortcutSettings.test_focused_existing_hotkey_never_executes": "Windows native registrations",
    "test_shortcuts.ShortcutSettings.test_busy_chord_at_startup_leaves_other_actions_available": "Windows native registrations",
    "test_shortcuts.ShortcutSettings.test_real_conflict_keeps_old_shortcuts_and_releases_new": "Windows native registrations",
}


def run_tests():
    suite = unittest.defaultTestLoader.discover("tests")
    outcome = unittest.TextTestRunner(verbosity=2).run(suite)
    if (not outcome.wasSuccessful() or outcome.testsRun < 232 or
            len(outcome.skipped) > len(WINDOWS_ONLY) or
            any(WINDOWS_ONLY.get(test.id()) != reason for test, reason in outcome.skipped)):
        raise SystemExit("Incomplete regression suite, test failure or unexpected skip")
    count = outcome.testsRun
    skipped = len(outcome.skipped)
    Path(".work/test-summary.txt").write_text(
        f"Offline tests: {count} discovered, {count-skipped} passed, {skipped} Windows-only skips.",
        encoding="utf-8")


def stage(output, dmg, instructions, report):
    output.mkdir()
    shutil.copyfile(dmg, output / dmg.name)
    shutil.copyfile(instructions, output / "MACOS-INSTALLATION.md")
    (output / "MACOS-BUILD-REPORT.txt").write_text(report, encoding="utf-8")
    if verify.digest(output / dmg.name) != verify.digest(dmg):
        raise ValueError("Staged DMG differs from verified DMG")
    files = sorted(output.iterdir())
    if len(files) != 3 or any(not p.stat().st_size or p.is_symlink() for p in files):
        raise ValueError("Missing or unexpected package contents")
    (output / "SHA256SUMS.txt").write_text(
        "".join(f"{verify.digest(p)}  {p.name}\n" for p in files), encoding="ascii", newline="\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("arch", choices=("arm64", "x86_64"))
    parser.add_argument("signed", choices=("true", "false"))
    args = parser.parse_args()
    arch, signed = args.arch, args.signed == "true"
    if (sys.platform != "darwin" or platform.machine() != arch or
            sys.version_info[:2] != (3, 12) or os.environ.get("GITHUB_ACTIONS") != "true"):
        parser.error("Expected a native macOS Actions job with CPython 3.12")
    version = verify.VERSION
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        parser.error("Expected a numeric application version")
    label = f"macOS-{arch}"
    out = Path(f"dist/v{version}-macos-{arch}").resolve()
    bundle = out / "UP Assist.app"
    dmg = out / f"UP-Assist-v{version}-{label}.dmg"
    summary = Path(".work/test-summary.txt").read_text(encoding="utf-8")
    if not list((bundle / "Contents").rglob("libqcocoa.dylib")):
        raise ValueError("Missing native Qt Cocoa platform plugin")
    if signed:
        subprocess.run(["codesign", "--verify", "--strict", dmg], check=True)
        subprocess.run(["xcrun", "stapler", "validate", dmg], check=True)
        subprocess.run(["spctl", "--assess", "--type", "open",
                        "--context", "context:primary-signature", dmg], check=True)
    count = verify.check_image(dmg, bundle, arch, hosted=True, signed=signed)
    signing = ("Developer ID, Apple notarization, stapling and runner assessments passed."
               if signed else "Ad-hoc app signature only. No Developer ID, notarization or Gatekeeper approval.")
    packages = subprocess.check_output([sys.executable, "-m", "pip", "list", "--format=freeze"], text=True)
    report = f"""UP Assist v{version} | PRIVATE TEST | HOLD
Commit {os.environ['GITHUB_SHA']} | Run {os.environ['GITHUB_RUN_ID']} attempt {os.environ['GITHUB_RUN_ATTEMPT']}
Runner {os.environ['RUNNER_ARCH']} | macOS {platform.mac_ver()[0]} | {arch} | Python {platform.python_version()}
Target macOS 14.4 or later. Minimum-version device testing pending.
{dmg.name}
SHA-256 {verify.digest(dmg)}
{summary}
pip check and installed SDK contracts passed with mocked transport.
DMG verified, mounted read-only, Applications link inspected, app copied and image ejected.
Checked {count} Mach-O files in the copy for architecture, deployment floor and external dependencies.
Bundle signature, frozen provider modules, 20 registry entries and temporary Keychain round trips passed on the runner.
{signing}
No physical installation, visible launch, permission, screen, shortcut, performance or live provider acceptance.
See MACOS-INSTALLATION.md for owner checks.

Resolved build environment
{packages}"""
    stage(Path("package"), dmg, Path("MACOS-INSTALLATION.md"), report)
    with Path(os.environ["GITHUB_ENV"]).open("a", encoding="utf-8") as stream:
        stream.write(f"APP_VERSION={version}\nPACKAGE_LABEL={label}\n")


if __name__ == "__main__":
    main()
