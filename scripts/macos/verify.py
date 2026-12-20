"""Native Mac bundle and mounted DMG verification. Never replace an installed app."""
import argparse
import hashlib
import os
from pathlib import Path
import plistlib
import posixpath
import re
import runpy
import subprocess
import sys
from tempfile import TemporaryDirectory

VERSION = runpy.run_path(str(Path(__file__).resolve().parents[2] / "upassist/__init__.py"))["VERSION"]
MIN_OS = (14, 4, 0)
MACH = {"cffaedfe", "cafebabe", "cafebabf", "feedfacf", "bebafeca", "bfbafeca"}
EXECUTABLE_REL = "Contents/MacOS/UP Assist"
DYLIB_LOAD_COMMANDS = {
    "LC_LOAD_DYLIB", "LC_LOAD_WEAK_DYLIB", "LC_REEXPORT_DYLIB",
    "LC_LOAD_UPWARD_DYLIB", "LC_LAZY_LOAD_DYLIB",
}
SYSTEM_DEPENDENCY_PREFIXES = ("/usr/lib/", "/System/Library/")


def format_version(version):
    return ".".join(str(part) for part in version)


def load_commands(commands):
    """Extract load commands and their name/path fields from `otool -l` output."""
    parsed = []
    current = None
    for line in commands.splitlines():
        match = re.match(r"^\s*cmd\s+([A-Z0-9_]+)\b", line)
        if match:
            current = {"cmd": match.group(1), "name": None, "path": None}
            parsed.append(current)
            continue
        if current is None:
            continue
        match = re.match(r"^\s*name\s+(.+?)\s+\(offset \d+\)\s*$", line)
        if match and current["name"] is None:
            current["name"] = match.group(1)
        match = re.match(r"^\s*path\s+(.+?)\s+\(offset \d+\)\s*$", line)
        if match and current["path"] is None:
            current["path"] = match.group(1)
    return parsed


def dependencies(commands):
    return [command["name"] for command in load_commands(commands)
            if command["cmd"] in DYLIB_LOAD_COMMANDS]


def _resolve_reference(bundle, binary, reference):
    if reference == "@loader_path":
        return binary.parent
    if reference.startswith("@loader_path/"):
        base = binary.parent
        rest = reference[len("@loader_path/"):]
    elif reference == "@executable_path":
        return executable(bundle).parent
    elif reference.startswith("@executable_path/"):
        base = executable(bundle).parent
        rest = reference[len("@executable_path/"):]
    else:
        return None
    return Path(posixpath.normpath(posixpath.join(base.as_posix(), rest)))


def _bundled_file(bundle, candidate):
    try:
        resolved = candidate.resolve(strict=True)
        resolved.relative_to(bundle.resolve())
        return resolved.is_file()
    except (OSError, RuntimeError, ValueError):
        return False


def dependency_failure(bundle, binary, commands, dependency):
    """Return why a non-system dependency does not resolve inside the bundle."""
    if (dependency.startswith(SYSTEM_DEPENDENCY_PREFIXES) and
            posixpath.normpath(dependency).startswith(SYSTEM_DEPENDENCY_PREFIXES)):
        return None
    if dependency.startswith("@rpath/"):
        suffix = dependency[len("@rpath/"):]
        rpaths = [command["path"] for command in load_commands(commands)
                  if command["cmd"] == "LC_RPATH" and command["path"]]
        bases = [base for base in
                 (_resolve_reference(bundle, binary, rpath) for rpath in rpaths)
                 if base is not None]
        if not bases:
            return "no usable LC_RPATH entry"
        for base in bases:
            candidate = Path(posixpath.normpath(
                posixpath.join(base.as_posix(), suffix)))
            if _bundled_file(bundle, candidate):
                return None
        return f"unresolved via LC_RPATH {', '.join(rpaths)}"
    candidate = _resolve_reference(bundle, binary, dependency)
    if candidate is None:
        return "external or relative dependency"
    if _bundled_file(bundle, candidate):
        return None
    return "does not resolve to a bundled file"


def deployment_targets(commands):
    """Return deployment targets from `otool -arch <arch> -l` output."""
    targets = []
    for match in re.finditer(r"(?mi)^[ \t]*minos[ \t]+(\d+)\.(\d+)(?:\.(\d+))?(?![\d.])",
                             commands):
        targets.append(("LC_BUILD_VERSION minos",
                        tuple(int(part or 0) for part in match.groups())))
    for match in re.finditer(
            r"(?ms)^[ \t]*(?:cmd[ \t]+)?LC_VERSION_MIN_MACOSX[ \t]*\r?\n"
            r"(?:(?![ \t]*(?:cmd[ \t]+)?LC_)[^\r\n]*\r?\n){0,6}?"
            r"[ \t]*version[ \t]+(\d+)\.(\d+)(?:\.(\d+))?(?![\d.])", commands):
        targets.append(("LC_VERSION_MIN_MACOSX version",
                        tuple(int(part or 0) for part in match.groups())))
    return targets


def deployment_ok(commands):
    targets = deployment_targets(commands)
    return bool(targets) and all(version <= MIN_OS for _, version in targets)


def deployment_failure(commands, arch):
    """Describe why `otool -l` output fails the deployment-floor check."""
    targets = deployment_targets(commands)
    if targets:
        detected = "detected " + ", ".join(
            f"{kind} {format_version(version)}" for kind, version in targets)
    else:
        detected = "no LC_BUILD_VERSION minos or LC_VERSION_MIN_MACOSX version detected"
    return f"architecture {arch}; {detected}; permitted <= {format_version(MIN_OS)}"


def executable(bundle):
    return bundle / "Contents/MacOS/UP Assist"


def inspect_bundle(bundle, arch):
    with (bundle / "Contents/Info.plist").open("rb") as stream:
        info = plistlib.load(stream)
    if (info.get("CFBundleIdentifier") != "app.upassist.desktop" or
            info.get("CFBundleShortVersionString") != VERSION or
            info.get("CFBundleVersion", info.get("CFBundleShortVersionString")) != VERSION or
            info.get("LSMinimumSystemVersion") != "14.4"):
        raise ValueError("Unexpected application identity, version or deployment floor")
    slices = subprocess.check_output(["lipo", "-archs", executable(bundle)], text=True).split()
    if slices != [arch]:
        raise ValueError(f"Expected a native {arch} application executable, found {slices}")
    checked = 0
    main_checked = False
    for path in bundle.rglob("*"):
        if path.is_symlink():
            if not path.resolve(strict=True).is_relative_to(bundle.resolve()):
                raise ValueError(f"Non-bundled link in {path.name}")
            continue
        if not path.is_file():
            continue
        with path.open("rb") as stream:
            if stream.read(4).hex() not in MACH:
                continue
        subprocess.run(["lipo", path, "-verify_arch", arch], check=True)
        commands = subprocess.check_output(["otool", "-arch", arch, "-l", path], text=True)
        if not deployment_ok(commands):
            name = path.relative_to(bundle).as_posix()
            raise ValueError(f"Unverified or higher deployment target in {name} "
                             f"({deployment_failure(commands, arch)})")
        for dep in dependencies(commands):
            name = path.relative_to(bundle).as_posix()
            if dep is None:
                raise ValueError(f"Unverified dependency in {name} ({arch}): "
                                 "missing dependency name")
            reason = dependency_failure(bundle, path, commands, dep)
            if reason:
                raise ValueError(f"Unverified dependency in {name} ({arch}): "
                                 f"{dep} ({reason})")
        checked += 1
        main_checked |= path == executable(bundle)
    if not main_checked:
        raise ValueError("No native UP Assist executable checked")
    subprocess.run(["codesign", "--verify", "--deep", "--strict", bundle], check=True)
    print(f"Verified {checked} native binaries for {arch}")
    return checked


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def check_image(dmg, original, arch, *, hosted=False, signed=False):
    """Simulate drag-copy, eject, then run the installed copy in a fresh directory."""
    subprocess.run(["hdiutil", "verify", dmg], check=True)
    with TemporaryDirectory(prefix="upassist-install-") as tmp:
        stage = Path(tmp)
        mount = stage / "image"
        mount.mkdir()
        dest = stage / "Applications" / "UP Assist.app"
        dest.parent.mkdir()
        subprocess.run(["hdiutil", "attach", "-readonly", "-nobrowse", "-mountpoint", mount, dmg],
                       check=True)
        try:
            link = mount / "Applications"
            if not link.is_symlink() or link.readlink() != Path("/Applications"):
                raise ValueError("Missing drag-to-Applications link")
            source = mount / "UP Assist.app"
            if source.is_symlink() or not source.is_dir():
                raise ValueError("Application missing from disk image")
            subprocess.run(["ditto", source, dest], check=True)
        finally:
            subprocess.run(["hdiutil", "detach", mount], check=True)
        if digest(executable(dest)) != digest(executable(original)):
            raise ValueError("Copied executable does not match the original")
        count = inspect_bundle(dest, arch)
        if signed:
            subprocess.run(["xcrun", "stapler", "validate", dest], check=True)
            subprocess.run(["spctl", "--assess", "--type", "execute", dest], check=True)
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("PYTHON", "VIRTUAL_ENV", "DYLD_", "QT_", "CONDA_"))}
        env["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin"
        startup = "--check-dependencies" if hosted else "--check-runtime"
        for mode in (startup, "--check-credentials"):
            print(f"Running installed copy {mode}", flush=True)
            subprocess.run([executable(dest), mode], cwd=stage, env=env, check=True, timeout=90)
        print("Mounted DMG, copy, eject, dependencies and Keychain checks passed.")
        return count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("arch", choices=("arm64", "x86_64"))
    parser.add_argument("--dmg", type=Path)
    args = parser.parse_args()
    if sys.platform != "darwin" or os.uname().machine != args.arch:
        parser.error("Run on the matching native Mac")
    if args.dmg:
        check_image(args.dmg.resolve(), args.bundle.resolve(), args.arch)
    else:
        inspect_bundle(args.bundle.resolve(), args.arch)


if __name__ == "__main__":
    main()
