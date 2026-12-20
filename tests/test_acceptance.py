"""No browser launch, desktop pixel reads, provider calls or native Mac tools required."""
from contextlib import nullcontext
import ctypes
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch
from uuid import uuid4

from PySide6.QtCore import QRect, QSize, Qt
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

import check_capture as check
from scripts.macos import verify
from upassist.desktop import encode
from upassist.status import Problem
from upassist.system import Preferences
from upassist.window import Window

app = QApplication.instance() or QApplication([])


def pattern(scale):
    pix = QPixmap(round(480*scale), round(360*scale))
    pix.setDevicePixelRatio(scale)
    pix.fill(QColor(*check.COLORS[0]))
    painter = QPainter(pix)
    painter.fillRect(QRect(98, 98, 44, 44), QColor(*check.COLORS[2]))
    painter.end()
    return pix


def bundled_link(link, relative_target):
    """Create a real symlink, or emulate its resolution where Windows denies one."""
    try:
        link.symlink_to(relative_target)
    except OSError:
        if sys.platform != "win32":
            raise
        original = Path.resolve
        target = link.parent / relative_target

        def resolve(path, strict=False):
            return original(target if path == link else path, strict=strict)

        return patch.object(Path, "resolve", resolve)
    return nullcontext()


class CaptureChecks(unittest.TestCase):
    def test_scaled_full_and_off_center_region(self):
        for scale in (1, 1.25, 2):
            with self.subTest(scale=scale):
                frame = pattern(scale)
                result = check.inspect_frame(frame, QSize(480, 360), check.COLORS[0])
                self.assertEqual(result, dict(geometry=True, nonblack=True, full=True, region=True))

    def test_black_rejection_before_and_after_encoding(self):
        frame = QPixmap(483, 360)  # includes RGB row padding
        frame.fill(Qt.black)
        checks = check.inspect_frame(frame, frame.size(), check.COLORS[0])
        self.assertEqual(checks, dict(geometry=True, nonblack=False, full=False, region=False))
        with self.assertRaises(Problem):
            encode(frame)
        with self.assertRaises(Problem):
            encode(frame, QRect(10, 8, 19, 21))

    def test_bad_placement_is_distinct_from_empty_surface(self):
        frame = pattern(1.25)
        result = check.inspect_frame(frame, QSize(320, 200), check.COLORS[0])
        self.assertTrue(result["nonblack"])
        self.assertFalse(result["geometry"])
        self.assertTrue(result["full"])
        self.assertFalse(result["region"])
        self.assertFalse(check.inspect_frame(frame, QSize(480, 360), check.COLORS[1])["full"])

    def test_shortcut_conflict_does_not_keep_registration(self):
        keys = MagicMock()
        keys.start.side_effect = Problem("Conflict")
        with patch.object(check, "Shortcuts", return_value=keys), patch("builtins.print"):
            self.assertFalse(check.shortcut_test())
        keys.stop.assert_called_once()

    @unittest.skipUnless(sys.platform == "win32" and app.platformName() == "windows", "Windows only")
    def test_registered_hotkey_to_full_region_and_toggle(self):
        prefs = Preferences(Path(".work") / uuid4().hex)
        prefs.keys = ["Ctrl+Alt+Shift+" + key for key in "76459"]
        window = Window(prefs, MagicMock(), MagicMock())
        self.addCleanup(window.close)
        window.workspace()
        window.show()
        window.editor.setPlainText("offline test")
        QTest.qWait(50)
        bounds = window.geometry()

        def deliver(index):
            token = window.shortcuts.bindings[prefs.keys[index]]
            self.assertTrue(ctypes.windll.user32.PostThreadMessageW(
                ctypes.windll.kernel32.GetCurrentThreadId(), 0x312, token, 0))
            QTest.qWait(400)

        with patch("upassist.window.grab", return_value=pattern(1.25)), \
             patch("upassist.desktop.grab", return_value=pattern(1)):
            deliver(0)
            self.assertEqual(window.image, encode(pattern(1.25)))
            window.detach()
            deliver(1)
            self.assertTrue(window.overlays)
            view = window.overlays[0]
            rect = QRect(10, 12, 90, 60)
            QTest.mousePress(view, Qt.LeftButton, pos=rect.topLeft())
            QTest.mouseRelease(view, Qt.LeftButton, pos=rect.bottomRight())
            QTest.qWait(80)
            self.assertEqual(window.image, encode(pattern(1), rect))
            self.assertFalse(window.overlays)
            deliver(4)
            self.assertFalse(window.isVisible())
            deliver(4)
            self.assertTrue(window.isVisible())
            self.assertEqual(window.geometry(), bounds)
            self.assertEqual(window.editor.toPlainText(), "offline test")
            window.api.assert_not_called()


class MacVerification(unittest.TestCase):
    def test_deployment_floor_and_unknown_binary(self):
        self.assertTrue(verify.deployment_ok("cmd LC_BUILD_VERSION\n minos 14.4\n sdk 15.0"))
        self.assertTrue(verify.deployment_ok("LC_VERSION_MIN_MACOSX\n cmdsize 16\n version 11.0"))
        for data in ("", "sdk 14.2", "minos 14.4.1", "minos 15.0", "minos 11.0\nminos 15.1"):
            self.assertFalse(verify.deployment_ok(data))

    def test_deployment_target_parser_handles_macho_commands(self):
        self.assertFalse(verify.deployment_ok("Load command 10\n sdk 26.0\n"))
        shiboken = (
            "libshiboken6.abi3.6.12.dylib (architecture arm64):\n"
            "Load command 10\n"
            "      cmd LC_BUILD_VERSION\n"
            "  cmdsize 32\n"
            " platform 1\n"
            "    minos 26.0\n"
            "      sdk 26.0\n"
            "   ntools 1\n"
            "     tool 3\n"
            "  version 1167.4.1\n"
        )
        self.assertFalse(verify.deployment_ok(shiboken))
        self.assertEqual(verify.deployment_targets(shiboken),
                         [("LC_BUILD_VERSION minos", (26, 0, 0))])
        self.assertEqual(
            verify.deployment_failure(shiboken, "arm64"),
            "architecture arm64; detected LC_BUILD_VERSION minos 26.0.0; "
            "permitted <= 14.4.0")
        minimum = (
            "Load command 9\n"
            "      cmd LC_VERSION_MIN_MACOSX\n"
            "  cmdsize 16\n"
            "  version 11.0\n"
            "      sdk 26.0\n"
        )
        self.assertTrue(verify.deployment_ok(minimum))
        self.assertEqual(verify.deployment_targets(minimum),
                         [("LC_VERSION_MIN_MACOSX version", (11, 0, 0))])
        supported = shiboken.replace("minos 26.0", "minos 14.4")
        self.assertTrue(verify.deployment_ok(supported))
        mixed = supported + minimum.replace("11.0", "15.1")
        self.assertFalse(verify.deployment_ok(mixed))
        self.assertEqual(
            verify.deployment_failure(mixed, "x86_64"),
            "architecture x86_64; detected LC_BUILD_VERSION minos 14.4.0, "
            "LC_VERSION_MIN_MACOSX version 15.1.0; permitted <= 14.4.0")

    def test_macos_qt_pin_preserves_deployment_floor(self):
        requirements = (Path(__file__).resolve().parents[1] / "requirements.txt").read_text(
            encoding="utf-8")
        self.assertIn('PySide6-Essentials==6.9.3 ; sys_platform == "darwin"', requirements)
        self.assertIn('shiboken6==6.9.3 ; sys_platform == "darwin"', requirements)
        self.assertIn('PySide6-Essentials==6.12.0 ; sys_platform != "darwin"', requirements)
        self.assertIn('shiboken6==6.12.0 ; sys_platform != "darwin"', requirements)

    def test_inspect_bundle_reports_affected_binary_and_targets(self):
        shiboken = (
            "libshiboken6.abi3.6.12.dylib (architecture arm64):\n"
            "Load command 10\n"
            "      cmd LC_BUILD_VERSION\n"
            "  cmdsize 32\n"
            " platform 1\n"
            "    minos 26.0\n"
            "      sdk 26.0\n"
            "   ntools 1\n"
            "     tool 3\n"
            "  version 1167.4.1\n"
        )
        with TemporaryDirectory(dir=".work") as tmp:
            bundle = Path(tmp) / "UP Assist.app"
            (bundle / "Contents/MacOS").mkdir(parents=True)
            (bundle / "Contents/Info.plist").write_bytes(verify.plistlib.dumps({
                "CFBundleIdentifier": "app.upassist.desktop",
                "CFBundleShortVersionString": getattr(verify, "VERSION", "1.2.0"),
                "LSMinimumSystemVersion": "14.4",
            }))
            (bundle / "Contents/MacOS/UP Assist").write_bytes(b"not a Mach-O")
            (bundle / "Contents/MacOS/libshiboken6.abi3.6.12.dylib").write_bytes(
                b"\xca\xfe\xba\xbe")

            def output(cmd, *args, **kwargs):
                if cmd[:2] == ["lipo", "-archs"]:
                    return "arm64\n"
                if cmd[:3] == ["otool", "-arch", "arm64"]:
                    return shiboken
                raise AssertionError(f"Unexpected command: {cmd}")

            with patch.object(verify.subprocess, "run") as run, \
                 patch.object(verify.subprocess, "check_output", side_effect=output):
                with self.assertRaises(ValueError) as caught:
                    verify.inspect_bundle(bundle, "arm64")
            message = str(caught.exception)
            self.assertIn("libshiboken6.abi3.6.12.dylib", message)
            self.assertIn("architecture arm64", message)
            self.assertIn("LC_BUILD_VERSION minos 26.0.0", message)
            self.assertIn("permitted <= 14.4.0", message)
            self.assertEqual(run.call_count, 1)

    def test_load_commands_extract_dependencies_and_rpaths(self):
        commands = (
            "Load command 0\n"
            "          cmd LC_BUILD_VERSION\n"
            "      cmdsize 32\n"
            "     platform 1\n"
            "        minos 14.4\n"
            "          sdk 14.4\n"
            "       ntools 1\n"
            "         tool 3\n"
            "      version 1015.0\n"
            "Load command 1\n"
            "          cmd LC_ID_DYLIB\n"
            "      cmdsize 48\n"
            "         name /Library/Frameworks/Ignored.framework/Ignored (offset 24)\n"
            "   time stamp 1 Thu Jan  1 00:00:01 1970\n"
            "      current version 1.0.0\n"
            "compatibility version 1.0.0\n"
            "Load command 2\n"
            "          cmd LC_LOAD_DYLIB\n"
            "      cmdsize 56\n"
            "         name /usr/lib/libSystem.B.dylib (offset 24)\n"
            "   time stamp 2 Thu Jan  1 00:00:02 1970\n"
            "      current version 1345.100.2\n"
            "compatibility version 1.0.0\n"
            "Load command 3\n"
            "          cmd LC_LOAD_WEAK_DYLIB (with MY_weak)\n"
            "      cmdsize 56\n"
            "         name /System/Library/Frameworks/CoreFoundation.framework/Versions/A/CoreFoundation (offset 24)\n"
            "Load command 4\n"
            "          cmd LC_REEXPORT_DYLIB\n"
            "      cmdsize 56\n"
            "         name @rpath/libfoo.dylib (offset 24)\n"
            "Load command 5\n"
            "          cmd LC_LOAD_UPWARD_DYLIB\n"
            "      cmdsize 56\n"
            "         name @loader_path/libup.dylib (offset 24)\n"
            "Load command 6\n"
            "          cmd LC_RPATH\n"
            "      cmdsize 32\n"
            "         path @loader_path/.. (offset 12)\n"
        )
        self.assertEqual(verify.dependencies(commands), [
            "/usr/lib/libSystem.B.dylib",
            "/System/Library/Frameworks/CoreFoundation.framework/Versions/A/CoreFoundation",
            "@rpath/libfoo.dylib",
            "@loader_path/libup.dylib",
        ])
        self.assertEqual(
            [item["path"] for item in verify.load_commands(commands)
             if item["cmd"] == "LC_RPATH"],
            ["@loader_path/.."])

    def test_dependency_resolution_accepts_pyinstaller_layout_and_rejects_bad_paths(self):
        with TemporaryDirectory(dir=".work") as tmp:
            root = Path(tmp)
            bundle = root / "UP Assist.app"
            binary = bundle / "Contents/Frameworks/PySide6/QtCore.abi3.so"
            targets = [
                bundle / "Contents/MacOS/UP Assist",
                binary,
                bundle / "Contents/Frameworks/PySide6/libpyside6.abi3.6.9.dylib",
                bundle / "Contents/Frameworks/libpyside6.abi3.6.9.dylib",
                bundle / "Contents/Frameworks/QtCore",
                bundle / "Contents/Frameworks/libalt.dylib",
                bundle / "Contents/Frameworks/PySide6/Qt/lib/QtCore.framework/Versions/A/QtCore",
                root / "outside.dylib",
            ]
            for target in targets:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b"placeholder")
            commands = (
                "Load command 1\n"
                "          cmd LC_RPATH\n"
                "      cmdsize 32\n"
                "         path @loader_path/.. (offset 12)\n"
            )
            for dependency in (
                    "/usr/lib/libSystem.B.dylib",
                    "/System/Library/Frameworks/AppKit.framework/Versions/C/AppKit",
                    "@rpath/libpyside6.abi3.6.9.dylib",
                    "@rpath/QtCore",
                    "@loader_path/../libpyside6.abi3.6.9.dylib",
                    "@executable_path/../Frameworks/libpyside6.abi3.6.9.dylib"):
                with self.subTest(dependency=dependency):
                    self.assertIsNone(verify.dependency_failure(
                        bundle, binary, commands, dependency))
            for dependency, reason in (
                    ("/Library/Frameworks/Bad.framework/Bad",
                     "external or relative dependency"),
                    ("/usr/local/lib/libexternal.dylib",
                     "external or relative dependency"),
                    ("/Applications/UP Assist.app/Contents/Frameworks/libexternal.dylib",
                     "external or relative dependency"),
                    ("/usr/lib/../../Library/Bad.framework/Bad",
                     "external or relative dependency"),
                    ("librelative.dylib", "external or relative dependency"),
                    ("@rpath/missing.dylib", "unresolved via LC_RPATH @loader_path/.."),
                    ("@loader_path/missing.dylib", "does not resolve to a bundled file"),
                    ("@loader_path/../../../../outside.dylib",
                     "does not resolve to a bundled file"),
                    ("@executable_path/../Frameworks/missing.dylib",
                     "does not resolve to a bundled file")):
                with self.subTest(dependency=dependency):
                    self.assertEqual(verify.dependency_failure(
                        bundle, binary, commands, dependency), reason)
            rpath_missing = (
                "Load command 1\n"
                "          cmd LC_LOAD_DYLIB\n"
                "      cmdsize 56\n"
                "         name @rpath/libpyside6.abi3.6.9.dylib (offset 24)\n"
            )
            self.assertEqual(
                verify.dependency_failure(bundle, binary, rpath_missing,
                                          "@rpath/libpyside6.abi3.6.9.dylib"),
                "no usable LC_RPATH entry")
            absolute_rpath = rpath_missing + (
                "Load command 2\n"
                "          cmd LC_RPATH\n"
                "      cmdsize 32\n"
                "         path /usr/local/lib (offset 12)\n"
            )
            self.assertEqual(
                verify.dependency_failure(bundle, binary, absolute_rpath,
                                          "@rpath/libpyside6.abi3.6.9.dylib"),
                "no usable LC_RPATH entry")
            fallback_rpath = (
                "Load command 1\n"
                "          cmd LC_RPATH\n"
                "      cmdsize 32\n"
                "         path /usr/local/lib (offset 12)\n"
                "Load command 2\n"
                "          cmd LC_RPATH\n"
                "      cmdsize 32\n"
                "         path @loader_path/../../Missing (offset 12)\n"
                "Load command 3\n"
                "          cmd LC_RPATH\n"
                "      cmdsize 32\n"
                "         path @loader_path/../../Frameworks (offset 12)\n"
            )
            self.assertIsNone(verify.dependency_failure(
                bundle, binary, fallback_rpath, "@rpath/libalt.dylib"))

    def test_dependency_rpath_resolves_through_bundled_symlink_only(self):
        with TemporaryDirectory(dir=".work") as tmp:
            root = Path(tmp)
            bundle = root / "UP Assist.app"
            binary = bundle / "Contents/Frameworks/PySide6/QtCore.abi3.so"
            real = bundle / "Contents/Frameworks/PySide6/libpyside6.abi3.6.9.dylib"
            binary.parent.mkdir(parents=True)
            binary.write_bytes(b"placeholder")
            real.write_bytes(b"placeholder")
            (root / "outside.dylib").write_bytes(b"placeholder")
            commands = (
                "Load command 1\n"
                "          cmd LC_RPATH\n"
                "      cmdsize 32\n"
                "         path @loader_path/.. (offset 12)\n"
            )
            link = bundle / "Contents/Frameworks/libpyside6.abi3.6.9.dylib"
            with bundled_link(link, "PySide6/libpyside6.abi3.6.9.dylib"):
                self.assertIsNone(verify.dependency_failure(
                    bundle, binary, commands, "@rpath/libpyside6.abi3.6.9.dylib"))
            escape = bundle / "Contents/Frameworks/escape.dylib"
            with bundled_link(escape, "../../../outside.dylib"):
                self.assertEqual(
                    verify.dependency_failure(bundle, binary, commands,
                                              "@rpath/escape.dylib"),
                    "unresolved via LC_RPATH @loader_path/..")
            broken = bundle / "Contents/Frameworks/broken.dylib"
            with bundled_link(broken, "PySide6/missing.dylib"):
                self.assertEqual(
                    verify.dependency_failure(bundle, binary, commands,
                                              "@rpath/broken.dylib"),
                    "unresolved via LC_RPATH @loader_path/..")

    def test_inspect_bundle_accepts_bundled_rpath_dependencies(self):
        with TemporaryDirectory(dir=".work") as tmp:
            bundle = Path(tmp) / "UP Assist.app"
            (bundle / "Contents/MacOS").mkdir(parents=True)
            (bundle / "Contents/Frameworks/PySide6").mkdir(parents=True)
            (bundle / "Contents/Info.plist").write_bytes(verify.plistlib.dumps({
                "CFBundleIdentifier": "app.upassist.desktop",
                "CFBundleShortVersionString": getattr(verify, "VERSION", "1.2.0"),
                "LSMinimumSystemVersion": "14.4",
            }))
            (bundle / "Contents/MacOS/UP Assist").write_bytes(b"\xca\xfe\xba\xbe")
            (bundle / "Contents/MacOS/libunused").write_bytes(b"not Mach-O")
            binding = bundle / "Contents/Frameworks/PySide6/QtCore.abi3.so"
            binding.write_bytes(b"\xca\xfe\xba\xbe")
            (bundle / "Contents/Frameworks/libpyside6.abi3.6.9.dylib").write_bytes(
                b"bundled placeholder")
            main_commands = (
                "Load command 1\n"
                "          cmd LC_BUILD_VERSION\n"
                "      cmdsize 32\n"
                "        minos 14.4\n"
                "Load command 2\n"
                "          cmd LC_LOAD_DYLIB\n"
                "      cmdsize 56\n"
                "         name /usr/lib/libSystem.B.dylib (offset 24)\n"
            )
            binding_commands = (
                "Load command 1\n"
                "          cmd LC_BUILD_VERSION\n"
                "      cmdsize 32\n"
                "        minos 12.0\n"
                "Load command 2\n"
                "          cmd LC_RPATH\n"
                "      cmdsize 32\n"
                "         path @loader_path/.. (offset 12)\n"
                "Load command 3\n"
                "          cmd LC_LOAD_DYLIB\n"
                "      cmdsize 56\n"
                "         name @rpath/libpyside6.abi3.6.9.dylib (offset 24)\n"
            )

            def output(cmd, *args, **kwargs):
                if cmd[:2] == ["lipo", "-archs"]:
                    return "arm64\n"
                if cmd[:3] == ["otool", "-arch", "arm64"]:
                    return binding_commands if str(cmd[-1]).endswith(
                        "QtCore.abi3.so") else main_commands
                raise AssertionError(f"Unexpected command: {cmd}")

            with patch.object(verify.subprocess, "run") as run, \
                 patch.object(verify.subprocess, "check_output", side_effect=output), \
                 patch("builtins.print") as printed:
                verify.inspect_bundle(bundle, "arm64")
            printed.assert_called_once_with("Verified 2 native binaries for arm64")
            self.assertEqual(run.call_args_list[-1].args[0],
                             ["codesign", "--verify", "--deep", "--strict", bundle])

    def test_inspect_bundle_rejects_unverified_dependency_with_binary_path(self):
        invalid_commands = (
            "Load command 1\n"
            "          cmd LC_BUILD_VERSION\n"
            "      cmdsize 32\n"
            "        minos 14.4\n"
            "Load command 2\n"
            "          cmd LC_LOAD_DYLIB\n"
            "      cmdsize 56\n"
            "         name /Library/Frameworks/Bad.framework/Bad (offset 24)\n"
        )
        missing_name_commands = (
            "Load command 1\n"
            "          cmd LC_BUILD_VERSION\n"
            "      cmdsize 32\n"
            "        minos 14.4\n"
            "Load command 2\n"
            "          cmd LC_LOAD_DYLIB\n"
            "      cmdsize 24\n"
        )
        for label, commands, expected in (
                ("external", invalid_commands,
                 "/Library/Frameworks/Bad.framework/Bad (external or relative dependency)"),
                ("unnamed", missing_name_commands, "missing dependency name")):
            with self.subTest(label=label), TemporaryDirectory(dir=".work") as tmp:
                bundle = Path(tmp) / "UP Assist.app"
                (bundle / "Contents/MacOS").mkdir(parents=True)
                (bundle / "Contents/Info.plist").write_bytes(verify.plistlib.dumps({
                    "CFBundleIdentifier": "app.upassist.desktop",
                    "CFBundleShortVersionString": getattr(verify, "VERSION", "1.2.0"),
                    "LSMinimumSystemVersion": "14.4",
                }))
                (bundle / "Contents/MacOS/UP Assist").write_bytes(b"not a Mach-O")
                (bundle / "Contents/MacOS/libbad.dylib").write_bytes(b"\xca\xfe\xba\xbe")

                def output(cmd, *args, **kwargs):
                    if cmd[:2] == ["lipo", "-archs"]:
                        return "arm64\n"
                    if cmd[:3] == ["otool", "-arch", "arm64"]:
                        return commands
                    raise AssertionError(f"Unexpected command: {cmd}")

                with patch.object(verify.subprocess, "run") as run, \
                     patch.object(verify.subprocess, "check_output", side_effect=output):
                    with self.assertRaises(ValueError) as caught:
                        verify.inspect_bundle(bundle, "arm64")
                message = str(caught.exception)
                self.assertIn("libbad.dylib", message)
                self.assertIn("(arm64)", message)
                self.assertIn(expected, message)
                self.assertEqual(run.call_count, 1)

    def test_image_check_uses_ejected_copy_and_sanitized_environment(self):
        stage = Path(".work") / uuid4().hex
        self.addCleanup(stage.rmdir)
        stage.mkdir()
        self.addCleanup((stage / "image").rmdir)
        self.addCleanup((stage / "Applications").rmdir)
        with patch.object(verify, "TemporaryDirectory", return_value=nullcontext(stage)), \
             patch.object(Path, "is_symlink", lambda p: p.name == "Applications"), \
             patch.object(Path, "is_dir", return_value=True), \
             patch.object(Path, "readlink", return_value=Path("/Applications")), \
             patch.object(verify.subprocess, "run") as run, \
             patch.object(verify, "digest", return_value="same"), \
             patch.object(verify, "inspect_bundle") as inspect, patch("builtins.print"), \
             patch.dict(verify.os.environ, {"PYTHONPATH":"dev","VIRTUAL_ENV":"dev"}):
            verify.check_image(Path("review.dmg"), Path("original.app"), "arm64")
        installed = stage / "Applications" / "UP Assist.app"
        inspect.assert_called_once_with(installed, "arm64")
        cmds = [call.args[0] for call in run.call_args_list]
        self.assertEqual(cmds[0][:2], ["hdiutil","verify"])
        self.assertIn("-readonly", cmds[1])
        self.assertEqual(cmds[2][-1], installed)
        self.assertEqual(cmds[3][:2], ["hdiutil","detach"])
        self.assertEqual(cmds[4], [verify.executable(installed), "--check-runtime"])
        self.assertEqual(cmds[5], [verify.executable(installed), "--check-credentials"])
        for call in run.call_args_list[4:]:
            self.assertNotIn("PYTHONPATH",call.kwargs["env"])
            self.assertNotIn("VIRTUAL_ENV",call.kwargs["env"])
            self.assertTrue(call.kwargs["check"])
