"""Create an unsigned local review build on the target OS, in a versioned folder."""
import argparse
import os
import platform
import subprocess
import sys
from pathlib import Path

import PyInstaller.__main__
from PIL import Image
from PySide6.QtWidgets import QApplication

from upassist import VERSION
from upassist.design import art
from upassist.providers import PROVIDERS, has_sdk

MACOS_ARCHES = ("arm64", "x86_64", "universal2")


def mac_arch():
    machine = platform.machine().lower()
    if machine in ("arm64", "aarch64"):
        return "arm64"
    if machine in ("x86_64", "amd64"):
        return "x86_64"
    return machine or "x86_64"


def main():
    root = Path(__file__).resolve().parent
    os.chdir(root)
    import upassist
    from upassist.system import FOOTER
    if (not Path(upassist.__file__).resolve().is_relative_to(root / "upassist")
            or f"UP Assist v{VERSION}" not in FOOTER):
        sys.exit("Source/version mismatch: build must import upassist from this source tree")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preview", action="store_true",
                        help="Permit missing provider SDKs for offline builds")
    parser.add_argument("--distpath", type=Path, default=None,
                        help="Override the versioned distribution folder")
    parser.add_argument("--arch", choices=MACOS_ARCHES, default=None,
                        help="macOS target architecture (default: this Mac's architecture)")
    args = parser.parse_args()
    is_mac = sys.platform == "darwin"
    arch = None
    if args.distpath is None:
        if is_mac:
            arch = args.arch or mac_arch()
            args.distpath = Path("dist") / f"v{VERSION}-macos-{arch}"
        else:
            if args.arch:
                parser.error("--arch is only supported for macOS builds")
            args.distpath = Path("dist") / f"v{VERSION}"
    elif is_mac:
        arch = args.arch or mac_arch()
    missing = [p for p in PROVIDERS if not has_sdk(p)]
    if missing and not args.preview:
        sys.exit("Install requirements-build.txt. Missing SDKs for " + ", ".join(missing))
    if missing:
        print("Local preview uses direct HTTPS for " + ", ".join(missing), flush=True)
    work = Path(".work") / f"v{VERSION}"
    work.mkdir(parents=True, exist_ok=True)
    app = QApplication([])
    icon = work / ("up.icns" if is_mac else "up.ico")
    png = work / "icon.png"
    art("logo", "", 512).save(str(png))
    with Image.open(png) as image:
        image.save(icon)
    options = ["--name", "UP Assist", "--windowed", "--onedir", "--noupx", "--noconfirm",
               "--log-level=WARN", "--distpath", str(args.distpath),
               "--workpath", str((work / "build").resolve()),
               "--specpath", str(work.resolve()), "--icon", str(icon.resolve()),
               "--exclude-module", "tkinter", "--exclude-module", "sqlite3",
               "--exclude-module", "PySide6.QtSql", "--exclude-module", "PySide6.QtTest"]
    if is_mac:
        if arch not in MACOS_ARCHES:
            sys.exit("Unsupported macOS architecture: " + str(arch))
        options += ["--osx-bundle-identifier", "app.upassist.desktop",
                    "--target-arch", arch, "--hidden-import", "keyring.backends.macOS",
                    "--hidden-import", "AppKit", "--hidden-import", "objc",
                    "--hidden-import", "Foundation"]
    else:
        # CredRead constructs a LastWritten datetime via a dynamic native import.
        options += ["--hidden-import", "win32cred", "--hidden-import", "win32timezone",
                    "--hidden-import", "win32api", "--hidden-import", "win32event"]
    entry = Path("main.py")
    if is_mac:
        entry = Path("scripts/macos/entry.py")
        options += ["--paths", str(Path.cwd()), "--hidden-import", "Quartz"]
    PyInstaller.__main__.run([*options, str(entry.resolve())])
    if is_mac:
        target = (args.distpath / "UP Assist.app").resolve()
        executable = target / "Contents" / "MacOS" / "UP Assist"
        import plistlib
        plist = target / "Contents" / "Info.plist"
        metadata = plistlib.loads(plist.read_bytes())
        metadata.update(LSMinimumSystemVersion="14.4", CFBundleShortVersionString=VERSION,
                        CFBundleVersion=VERSION, NSHighResolutionCapable=True)
        plist.write_bytes(plistlib.dumps(metadata))
        subprocess.run(["codesign", "--force", "--sign", "-", str(target)], check=True)
    else:
        target = (args.distpath / "UP Assist" / "UP Assist.exe").resolve()
        executable = target
    if not executable.is_file():
        sys.exit("Build output missing: " + str(executable))
    # A random temporary credential verifies OS secure storage and packaging
    # without touching saved user credentials or contacting a provider.
    subprocess.run([str(executable), "--check-credentials"], check=True, timeout=60)
    print("Packaged credential round trips passed for all providers.", flush=True)
    print("Built: " + str(target), flush=True)


if __name__ == "__main__":
    main()
