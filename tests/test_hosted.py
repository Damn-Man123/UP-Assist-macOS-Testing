"""Offline package gates. These tests never invoke native tools or connect to a provider."""
import hashlib
from pathlib import Path
from contextlib import contextmanager
from uuid import uuid4
import unittest
from unittest.mock import Mock, patch

from scripts.macos import hosted, verify


@contextmanager
def workspace(**kwargs):
    # Match the suite's workspace permissions on managed Windows desktops.
    root = Path(".work") / uuid4().hex
    root.mkdir(parents=True)
    try:
        yield root
    finally:
        for path in sorted(root.rglob("*"), reverse=True):
            if path.is_file():
                path.unlink()
            else:
                path.rmdir()
        root.rmdir()


class HostedBuild(unittest.TestCase):
    def test_package_contains_only_verified_files_and_correct_checksums(self):
        for label in ("macOS-arm64", "macOS-x86_64"):
            with self.subTest(label=label), workspace() as tmp:
                root = Path(tmp)
                dmg = root / f"UP-Assist-v{verify.VERSION}-{label}.dmg"
                dmg.write_bytes(b"fixture")
                docs = root / "MACOS-INSTALLATION.md"
                docs.write_text("Instructions", encoding="utf-8")
                package = root / "package"
                hosted.stage(package, dmg, docs, "Private testing report")
                self.assertEqual({p.name for p in package.iterdir()},
                                 {dmg.name, docs.name, "MACOS-BUILD-REPORT.txt", "SHA256SUMS.txt"})
                manifest = (package / "SHA256SUMS.txt").read_text().splitlines()
                self.assertEqual(len(manifest), 3)
                for line in manifest:
                    value, name = line.split("  ")
                    self.assertEqual(hashlib.sha256((package / name).read_bytes()).hexdigest(), value)
                with self.assertRaises(FileExistsError):
                    hosted.stage(package, dmg, docs, "Do not reuse stale output")

    def test_corrupt_copy_fails(self):
        with workspace() as tmp:
            root = Path(tmp)
            original = root / "test.dmg"
            original.write_bytes(b"fixture")
            instructions = root / "guide.md"
            instructions.write_bytes(b"fixture")
            with patch.object(verify, "digest", side_effect=["first", "different"]):
                with self.assertRaises(ValueError):
                    hosted.stage(root / "package", original, instructions, "report")

    def test_hosted_mounted_copy_requires_signature_imports_and_keychain(self):
        with patch("builtins.print"), patch.object(verify, "TemporaryDirectory", workspace), \
             patch.object(Path, "is_symlink", lambda p: p.name == "Applications"), \
             patch.object(Path, "is_dir", return_value=True), \
             patch.object(Path, "readlink", return_value=Path("/Applications")), \
             patch.object(verify.subprocess, "run") as run, \
             patch.object(verify, "digest", return_value="same"), \
             patch.object(verify, "inspect_bundle", return_value=12):
            self.assertEqual(verify.check_image(Path("test.dmg"), Path("test.app"), "arm64",
                                                hosted=True, signed=True), 12)
        cmds = [call.args[0] for call in run.call_args_list]
        self.assertEqual(cmds[3][:2], ["hdiutil", "detach"])
        self.assertEqual(cmds[4][:3], ["xcrun", "stapler", "validate"])
        self.assertEqual(cmds[5][0], "spctl")
        self.assertEqual([cmd[-1] for cmd in cmds[-2:]], ["--check-dependencies", "--check-credentials"])
        self.assertEqual(cmds[6][0], verify.executable(cmds[2][-1]))
        self.assertTrue(all(call.kwargs["check"] for call in run.call_args_list))

    def test_other_executable_architecture_is_rejected(self):
        with workspace() as root:
            (root / "Contents").mkdir()
            (root / "Contents/Info.plist").write_bytes(verify.plistlib.dumps({
                "CFBundleIdentifier": "app.upassist.desktop",
                "CFBundleShortVersionString": verify.VERSION,
                "LSMinimumSystemVersion": "14.4",
            }))
            with patch.object(verify.subprocess, "check_output", return_value="x86_64\n"):
                with self.assertRaisesRegex(ValueError, "Expected a native arm64"):
                    verify.inspect_bundle(root, "arm64")

    def test_incomplete_suite_fails_the_build(self):
        result = Mock(testsRun=231, skipped=[], wasSuccessful=Mock(return_value=True))
        with patch.object(unittest.defaultTestLoader, "discover"), \
             patch.object(unittest.TextTestRunner, "run", return_value=result):
            with self.assertRaises(SystemExit):
                hosted.run_tests()

    def test_unexpected_skips_fail_the_build(self):
        result = Mock(testsRun=232, skipped=[(Mock(), "SDK absent")])
        with patch.object(unittest.defaultTestLoader, "discover"), \
             patch.object(unittest.TextTestRunner, "run", return_value=result):
            with self.assertRaises(SystemExit):
                hosted.run_tests()
