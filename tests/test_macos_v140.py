"""Offline macOS hotfix checks. No AppKit, Quartz, network or live provider calls."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch
from uuid import uuid4

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from scripts.macos import verify
from upassist import VERSION, diagnostics, macos_native, provenance
from upassist.shortcuts import (MacKeys, MAC_KEYS, MAC_MODS, MAC_QUARTZ_MODS,
                                Shortcuts, mac_quartz_flags)
from upassist.system import DEFAULTS, FOOTER, Preferences
from upassist.views import set_dock_visible
from upassist.window import Window

app = QApplication.instance() or QApplication([])


class FakeQuartz:
    kCGSessionEventTap = 1
    kCGHeadInsertEventTap = 0
    kCGEventTapOptionListenOnly = 1
    kCGEventKeyDown = 10
    kCGEventKeyUp = 11
    kCGEventTapDisabledByTimeout = 0xFFFFFFFE
    kCGEventTapDisabledByUserInput = 0xFFFFFFFF
    kCGKeyboardEventKeycode = 9
    kCGKeyboardEventAutorepeat = 8
    kCFRunLoopCommonModes = "common"

    def __init__(self, preflight=False, granted=False, tap_ok=True):
        self.preflight = preflight
        self.granted = granted
        self.tap_ok = tap_ok
        self.requests = 0
        self.tap_args = None
        self.callback = None
        self.enabled = []
        self.sources_added = []
        self.sources_removed = []
        self.invalidated = []

    def CGPreflightListenEventAccess(self):
        return self.preflight

    def CGRequestListenEventAccess(self):
        self.requests += 1
        if self.granted:
            self.preflight = True
        return self.granted

    def CGEventMaskBit(self, kind):
        return 1 << kind

    def CGEventTapCreate(self, *args):
        self.tap_args = args
        self.callback = args[4]
        return object() if self.tap_ok else None

    def CFMachPortCreateRunLoopSource(self, allocator, tap, order):
        return "source"

    def CFRunLoopGetMain(self):
        return "main"

    def CFRunLoopAddSource(self, loop, source, mode):
        self.sources_added.append((loop, source, mode))

    def CFRunLoopRemoveSource(self, loop, source, mode):
        self.sources_removed.append((loop, source, mode))

    def CGEventTapEnable(self, tap, enabled):
        self.enabled.append((tap, bool(enabled)))

    def CFMachPortInvalidate(self, tap):
        self.invalidated.append(tap)

    def CGEventGetIntegerValueField(self, event, field):
        return event[1] if field == self.kCGKeyboardEventAutorepeat else event[0]

    def CGEventGetFlags(self, event):
        return event[2]


def carbon_mock(fail=False):
    carbon = MagicMock()
    carbon.GetApplicationEventTarget.return_value = 1
    carbon.InstallEventHandler.return_value = 0
    carbon.RegisterEventHotKey.return_value = 1 if fail else 0
    return carbon


class MacShortcuts(unittest.TestCase):
    def test_carbon_and_quartz_modifier_mapping(self):
        cases = {
            "Cmd+Shift+Space": (49, 0x100000 | 0x20000, 256 | 512),
            "Alt+F6": (97, 0x80000, 2048),
            "Ctrl+Alt+Shift+7": (26, 0x40000 | 0x80000 | 0x20000, 4096 | 2048 | 512),
            "Cmd+Right": (124, 0x100000, 256),
            "Ctrl+9": (25, 0x40000, 4096),
        }
        for combo, (code, flags, carbon_mask) in cases.items():
            with self.subTest(combo=combo):
                self.assertEqual(mac_quartz_flags(combo), (code, flags))
                *mods, key = combo.split("+")
                self.assertEqual(MAC_KEYS[key], code)
                self.assertEqual(sum(MAC_MODS[m] for m in mods), carbon_mask)
                self.assertEqual(sum(MAC_QUARTZ_MODS[m] for m in mods), flags)
        self.assertEqual(set(MAC_KEYS), {key for key in MAC_KEYS})
        self.assertTrue(all(combo.split("+")[-1] in MAC_KEYS for combo in DEFAULTS))

    def test_carbon_first_registration_and_tap_primary_dispatch(self):
        carbon = carbon_mock()
        quartz = FakeQuartz(preflight=True)
        events = []
        keys = MacKeys(lambda combo, released: events.append((combo, released)),
                       carbon=carbon, quartz=quartz)
        keys.register(0x6A10, "Cmd+Shift+Space")
        keys.ready()
        self.assertTrue(keys.carbon_ok and keys.tap.active)
        args = carbon.RegisterEventHotKey.call_args.args
        self.assertEqual(args[:2], (49, 256 | 512))
        self.assertEqual(quartz.tap_args[0], quartz.kCGSessionEventTap)
        self.assertEqual(quartz.tap_args[2], quartz.kCGEventTapOptionListenOnly)
        self.assertEqual(quartz.sources_added, [("main", "source", "common")])
        self.assertEqual(quartz.enabled[-1][1], True)
        tap = keys.tap.tap
        quartz.callback(tap, quartz.kCGEventKeyDown,
                        (49, 0, 0x100000 | 0x20000 | 0x10000), None)
        self.assertEqual(events, [("Cmd+Shift+Space", False)])
        quartz.callback(tap, quartz.kCGEventKeyDown,
                        (49, 0, 0x100000 | 0x20000), None)
        self.assertEqual(len(events), 1)  # wrong modifiers are ignored
        quartz.callback(tap, quartz.kCGEventKeyDown,
                        (49, 1, 0x100000 | 0x20000), None)
        self.assertEqual(len(events), 1)  # auto-repeat is ignored
        self.assertEqual(keys._dispatch(None, None, None), 0)
        self.assertEqual(len(events), 1)  # Carbon duplicate is suppressed
        quartz.callback(tap, quartz.kCGEventKeyUp, (49, 0, 0), None)
        self.assertEqual(events[-1], ("Cmd+Shift+Space", True))
        quartz.callback(tap, quartz.kCGEventTapDisabledByTimeout, None, None)
        self.assertEqual(quartz.enabled[-1], (tap, True))
        keys.close()
        self.assertEqual(quartz.enabled[-1], (tap, False))
        self.assertEqual(quartz.sources_removed, [("main", "source", "common")])

    def test_permission_denial_then_recovery_on_refresh(self):
        quartz = FakeQuartz(preflight=False, granted=False)
        events = []
        keys = MacKeys(lambda combo, released: events.append((combo, released)),
                       carbon=carbon_mock(), quartz=quartz)
        keys.register(0x6A10, "Alt+F6")
        keys.ready()
        self.assertFalse(keys.tap.active)
        self.assertEqual(keys.permission_status(), "carbon")
        self.assertEqual(keys.request_permission(), "denied")
        self.assertEqual(quartz.requests, 1)
        self.assertEqual(keys.request_permission(), "denied")
        self.assertEqual(quartz.requests, 1)  # no repeated prompts in one session
        quartz.granted = True
        quartz.preflight = False
        self.assertEqual(keys.refresh(), "denied")
        quartz.preflight = True
        self.assertEqual(keys.refresh(), "granted")
        self.assertTrue(keys.tap.active)
        quartz.callback(keys.tap.tap, quartz.kCGEventKeyDown,
                        (97, 0, 0x80000), None)
        self.assertEqual(events, [("Alt+F6", False)])
        keys.close()

    def test_tap_creation_failure_is_reported_not_crashed(self):
        quartz = FakeQuartz(preflight=True, tap_ok=False)
        keys = MacKeys(lambda *_: None, carbon=carbon_mock(), quartz=quartz)
        keys.register(0x6A10, "Cmd+Shift+Space")
        keys.ready()
        self.assertFalse(keys.tap.active)
        self.assertEqual(keys.permission_status(), "denied")
        keys.close()

    def test_shortcut_wrapper_delegates_permission_and_refresh(self):
        shortcuts = Shortcuts()
        shortcuts.listener = MagicMock()
        shortcuts.listener.request_permission.return_value = "denied"
        shortcuts.listener.refresh.return_value = "granted"
        shortcuts.listener.permission_status.return_value = "carbon"
        self.assertEqual(shortcuts.request_permission(), "denied")
        self.assertEqual(shortcuts.refresh(), "granted")
        self.assertEqual(shortcuts.permission_status(), "carbon")


class NativeWindowConfiguration(unittest.TestCase):
    class Kit:
        NSFloatingWindowLevel = 3
        NSNormalWindowLevel = 0
        NSWindowCollectionBehaviorCanJoinAllSpaces = 1
        NSWindowCollectionBehaviorMoveToActiveSpace = 2
        NSWindowCollectionBehaviorFullScreenAuxiliary = 256
        NSApplicationActivationPolicyRegular = 0
        NSApplicationActivationPolicyAccessory = 1

        def __init__(self):
            self.app = MagicMock()
            self.policy = 0
            self.calls = []

            def set_policy(policy):
                self.calls.append(policy)
                self.policy = policy
                return True

            self.app.activationPolicy.side_effect = lambda: self.policy
            self.app.setActivationPolicy_.side_effect = set_policy
            self.NSApplication = MagicMock()
            self.NSApplication.sharedApplication.return_value = self.app

    class Native:
        def __init__(self):
            self.calls = []

        def setLevel_(self, level):
            self.calls.append(("level", level))

        def setCollectionBehavior_(self, behavior):
            self.calls.append(("behavior", behavior))

        def setHidesOnDeactivate_(self, hidden):
            self.calls.append(("hides", hidden))

    class View:
        def __init__(self, native):
            self.native = native

        def window(self):
            return self.native

    class Objc:
        def __init__(self, native):
            self.native = native
            self.wids = []

        def objc_object(self, c_void_p):
            self.wids.append(c_void_p)
            return NativeWindowConfiguration.View(self.native)

    class Widget:
        def __init__(self, wid):
            self.wid = wid

        def windowHandle(self):
            return None

        def winId(self):
            return self.wid

    def test_floating_and_desktop_window_plans(self):
        for mode in ("Overlay", "Mini"):
            floating, behavior = macos_native.window_plan(mode)
            self.assertTrue(floating)
            self.assertEqual(behavior, 1 | 256)
            self.assertFalse(behavior & macos_native.MOVE_TO_ACTIVE_SPACE)
        self.assertEqual(macos_native.window_plan("Desktop"), (False, 0))
        self.assertEqual(macos_native.window_plan("Desktop", pin=True), (True, 0))

    def test_native_window_level_spaces_and_deactivation(self):
        kit = self.Kit()
        for mode, pin, level, behavior in (
                ("Overlay", False, 3, 257), ("Mini", False, 3, 257),
                ("Overlay", True, 3, 257), ("Desktop", False, 0, 0),
                ("Desktop", True, 3, 0)):
            native = self.Native()
            objc = self.Objc(native)
            with self.subTest(mode=mode, pin=pin):
                self.assertTrue(macos_native.apply_window(
                    self.Widget(1234), mode, pin, kit=kit, objc_module=objc))
                self.assertEqual(objc.wids, [1234])
                self.assertIn(("level", level), native.calls)
                self.assertIn(("behavior", behavior), native.calls)
                self.assertIn(("hides", False), native.calls)
                self.assertNotIn(("behavior", 2), native.calls)

    def test_dock_and_menu_bar_policy_mapping(self):
        kit = self.Kit()
        self.assertTrue(macos_native.set_dock_visible(False, kit=kit))
        self.assertTrue(macos_native.set_dock_visible(False, kit=kit))
        self.assertTrue(macos_native.set_dock_visible(True, kit=kit))
        self.assertTrue(macos_native.set_dock_visible(True, kit=kit))
        self.assertEqual(kit.calls, [1, 0])

    def test_missing_native_handle_is_safe(self):
        kit = self.Kit()
        self.assertFalse(macos_native.apply_window(
            self.Widget(0), "Overlay", kit=kit, objc_module=self.Objc(self.Native())))


class ViewsMacIntegration(unittest.TestCase):
    def setUp(self):
        Path(".work").mkdir(exist_ok=True)
        self.path = Path(".work") / (uuid4().hex + ".json")
        self.addCleanup(self.path.unlink, missing_ok=True)
        self.addCleanup(self.path.with_suffix(".windows.json").unlink, missing_ok=True)
        self.keys = MagicMock()
        self.keys.actions = {combo: i for i, combo in enumerate(DEFAULTS)}
        self.w = Window(Preferences(self.path), MagicMock(), MagicMock(), self.keys)
        self.v = self.w.views
        self.v.available = MagicMock(return_value=True)
        self.native_calls = []
        self.dock_calls = []
        self.observer = []
        self.callback = None
        self.patches = [
            patch("upassist.views.MAC", True),
            patch.object(QApplication, "platformName", return_value="cocoa"),
            patch("upassist.macos_native.set_dock_visible",
                  side_effect=lambda visible: self.dock_calls.append(bool(visible)) or True),
            patch("upassist.macos_native.apply_window",
                  side_effect=lambda widget, mode, pin: self.native_calls.append((mode, pin)) or True),
            patch("upassist.macos_native.observe_space_changes",
                  side_effect=lambda callback: self.observer.append(callback) or "token"),
            patch("upassist.macos_native.unobserve_space_changes"),
        ]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)
        self.v.start()
        QTest.qWait(20)

    def tearDown(self):
        self.w.shutdown()
        self.w.deleteLater()
        app.sendPostedEvents()
        app.processEvents()

    def test_mode_transitions_apply_native_floating_and_dock_rules(self):
        self.v.switch("Overlay")
        QTest.qWait(20)
        self.v.switch("Mini")
        QTest.qWait(20)
        self.v.switch("Overlay")
        QTest.qWait(20)
        self.v.switch("Overlay")
        QTest.qWait(20)
        self.assertEqual(len(self.observer), 1)
        self.callback = self.observer[0]
        self.v.screen_change = MagicMock()
        self.native_calls.clear()
        self.callback()
        QTest.qWait(20)
        self.assertEqual(self.native_calls, [("Overlay", False)])
        self.v.screen_change.assert_called()
        self.v.switch("Desktop")
        QTest.qWait(20)
        self.v.hide()
        QTest.qWait(20)
        self.assertEqual(self.native_calls[-1], ("Desktop", False))
        for mode, visible in (("Overlay", False), ("Mini", False),
                              ("Overlay", False), ("Desktop", True)):
            self.assertIn(visible, self.dock_calls)
        self.native_calls.clear()
        self.callback()
        QTest.qWait(20)
        self.assertEqual(self.native_calls, [])

    def test_app_state_refreshes_permission_and_native_window(self):
        self.v.switch("Overlay")
        QTest.qWait(20)
        self.w.refresh_shortcut_permission = MagicMock()
        self.native_calls.clear()
        self.v.app_state(Qt.ApplicationActive)
        self.assertTrue(self.w.refresh_shortcut_permission.called)
        self.assertTrue(self.native_calls)

    def test_window_permission_notice_clears_after_grant(self):
        w = MagicMock()
        w._shortcut_notice = ""
        w.status.text.return_value = ""
        Window.apply_shortcut_permission(w, "denied")
        self.assertIn("Input Monitoring", w._shortcut_notice)
        w.status.text.return_value = w._shortcut_notice
        Window.apply_shortcut_permission(w, "granted")
        self.assertEqual(w._shortcut_notice, "")
        w.notice.assert_called_with()

    def test_windows_path_does_not_call_appkit(self):
        with patch("upassist.views.MAC", False), \
                patch.object(QApplication, "platformName", return_value="windows"), \
                patch("upassist.macos_native.set_dock_visible") as dock:
            self.assertTrue(set_dock_visible(False))
            dock.assert_not_called()
        with patch("upassist.views.MAC", False):
            self.v.apply_native()


class VersionAndBuildConsistency(unittest.TestCase):
    def test_version_footer_revision_and_diagnostics(self):
        self.assertEqual(VERSION, "1.4.0")
        self.assertTrue(FOOTER.endswith("UP Assist v1.4.0"))
        self.assertNotIn("v1.3.0", FOOTER)
        self.assertIn("v1.4.0", provenance.source_revision())
        report = diagnostics.diagnostic_report()
        self.assertIn("UP Assist v1.4.0", report)
        self.assertIn(provenance.source_revision(), report)
        self.assertNotIn("v1.3.0", report)

    def test_verify_rejects_mismatched_plist_version(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "Contents").mkdir()
            (root / "Contents/Info.plist").write_bytes(verify.plistlib.dumps({
                "CFBundleIdentifier": "app.upassist.desktop",
                "CFBundleShortVersionString": "1.3.0",
                "CFBundleVersion": "1.3.0",
                "LSMinimumSystemVersion": "14.4",
            }))
            with patch.object(verify.subprocess, "check_output", return_value="arm64\n"):
                with self.assertRaisesRegex(ValueError, "Unexpected application identity"):
                    verify.inspect_bundle(root, "arm64")


if __name__ == "__main__":
    unittest.main()
