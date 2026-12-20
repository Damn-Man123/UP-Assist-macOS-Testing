"""Offline window lifecycle checks. No production profile, network or login writes."""
import asyncio
import json
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from uuid import uuid4

from PySide6.QtCore import QEvent, QPoint, QRect, QSize, Qt, QTimer
from PySide6.QtGui import QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QSystemTrayIcon

from upassist import startup
from upassist.instance import SingleInstance
from upassist.providers import Model, OPEN, Problem
from upassist.registry import REGISTRY
from upassist.responses import current_options
from upassist.settings import Settings
from upassist.system import DEFAULTS, MAC, Preferences, REMEMBER, Session, normalize
from upassist.views import fit, read_positions
from upassist.window import Window

app = QApplication.instance() or QApplication([])


class Profiles(unittest.TestCase):
    def setUp(self):
        Path(".work").mkdir(exist_ok=True)
        self.path = Path(".work") / (uuid4().hex + ".json")
        for path in (self.path, self.path.with_suffix(".windows.json")):
            self.addCleanup(path.unlink, missing_ok=True)

    def test_migration_reads_only(self):
        original = json.dumps(dict(shortcuts=DEFAULTS, dark=True, pin=True, saved_provider=OPEN))
        self.path.write_text(original, encoding="utf8")
        prefs = Preferences(self.path)
        self.assertEqual((prefs.keys, prefs.startup_mode, prefs.opacity), (DEFAULTS, REMEMBER, 100))
        self.assertTrue(prefs.dark and prefs.pin)
        self.assertEqual(prefs.saved_provider, OPEN)
        self.assertEqual(self.path.read_text("utf8"), original)

    def test_invalid_settings(self):
        for invalid in [29, 101, False, "60", None]:
            self.path.write_text(json.dumps(dict(opacity=invalid, startup_mode="Hidden",
                                                 last="Hidden", Mini=[0, 0, 1, 10**16])))
            prefs = Preferences(self.path)
            self.assertEqual((prefs.opacity, prefs.startup_mode), (100, REMEMBER))
            self.assertEqual(read_positions(self.path), ("Desktop", {}))

    def test_disconnected_and_scaled_displays(self):
        primary = QRect(0, 0, 1280, 720)
        left = QRect(-1920, -60, 1920, 1040)
        target = QRect(-1100, 300, 480, 600)
        self.assertEqual(fit(target, [primary, left]), target)
        self.assertTrue(primary.contains(fit(target, [primary])))
        self.assertEqual(fit(QRect(50000, -990, 3000, 3000), [primary]), primary)
        self.assertEqual(fit(QRect(-1, 0, 4, 4), [primary], QSize(400, 500)),
                         QRect(0, 0, 400, 500))

    def test_mode_shortcut_conflicts(self):
        with self.assertRaisesRegex(ValueError, "Show assistant"):
            normalize(DEFAULTS + [DEFAULTS[3], ""])
        with self.assertRaisesRegex(ValueError, "Overlay Mode"):
            normalize(DEFAULTS + ["Alt+F6", "Alt+F6"])
        prefs = Preferences(self.path)
        prefs.keys = DEFAULTS + ["Alt+F6", "Alt+F7"]
        prefs.save()
        self.assertEqual(Preferences(self.path).keys, prefs.keys)

    def test_development_login_is_disabled(self):
        self.assertIsNone(startup.executable())
        with self.assertRaises(OSError):
            startup.set_registered(True)

    def test_login_item_is_unique_and_removable(self):
        path = Path("/Applications/UP Assist.app/Contents/MacOS/UP Assist")
        with patch.object(startup.sys, "platform", "darwin"), patch.object(startup, "executable", return_value=path), \
                patch.object(startup, "agent", return_value=self.path):
            self.assertFalse(startup.registered())
            startup.set_registered(True)
            startup.set_registered(True)
            self.assertTrue(startup.registered())
            self.assertEqual(startup.plistlib.loads(self.path.read_bytes())["ProgramArguments"],
                             ["/usr/bin/open", str(path.parents[2])])
            startup.set_registered(False)
            self.assertFalse(self.path.exists())

    def test_windows_run_is_user_scoped(self):
        fake = MagicMock()
        fake.OpenKey.side_effect = FileNotFoundError
        exe = r"C:\Program Files\UP Assist\UP Assist.exe"
        with patch.dict(sys.modules, winreg=fake), patch.object(startup.sys, "platform", "win32"), \
                patch.object(startup, "executable", return_value=exe):
            startup.set_registered(True)
            fake.CreateKeyEx.assert_called_once_with(fake.HKEY_CURRENT_USER, startup.RUN, 0, fake.KEY_SET_VALUE)
            self.assertEqual(fake.SetValueEx.call_args.args[-1], f'"{exe}"')
            fake.OpenKey.side_effect = None
            fake.QueryValueEx.return_value = (f'"{exe}"', fake.REG_SZ)
            startup.set_registered(True)
            fake.SetValueEx.assert_called_once()
            startup.set_registered(False)
            fake.DeleteValue.assert_called_once()

    def test_repeated_instance_shutdown(self):
        for _ in range(12):
            name = "UP Assist lifecycle " + uuid4().hex
            first = SingleInstance(name)
            try:
                self.assertTrue(first.acquire())
                if sys.platform == "win32":
                    other = SingleInstance(name)
                    self.assertFalse(other.acquire())
                    other.close()
            finally:
                first.close()
                first.close()
            self.assertIsNone(first.activation_handle)
            self.assertIsNone(first.waiter)
            self.assertFalse(first.lock.isLocked())


class Modes(unittest.TestCase):
    def setUp(self):
        Path(".work").mkdir(exist_ok=True)
        self.path = Path(".work") / (uuid4().hex + ".json")
        self.addCleanup(self.path.unlink, missing_ok=True)
        self.addCleanup(self.path.with_suffix(".windows.json").unlink, missing_ok=True)
        self.calls = []
        self.launch()

    def launch(self):
        keys = MagicMock()
        keys.actions = {combo: i for i, combo in enumerate(DEFAULTS)}
        self.w = w = Window(Preferences(self.path), MagicMock(), MagicMock(), keys)
        self.addCleanup(self.dispose, w)
        self.v = w.views
        self.v.available = MagicMock(return_value=True)
        self.v.start()
        QTest.qWait(15)

    def dispose(self, window):
        window.shutdown()
        window.deleteLater()
        app.sendPostedEvents(None, QEvent.DeferredDelete)
        app.processEvents()

    def chat(self):
        self.w.session = Session(OPEN, "synthetic", True)
        self.w.set_models([Model("mock-chat", True)])
        self.w.workspace()
        self.w.models.setCurrentIndex(1)
        self.w.editor.setPlainText("draft")
        self.w.history.extend([("user", "question"), ("assistant", "response")])
        self.w.archive.private = True
        self.w.render()

    def test_every_visibility_transition(self):
        self.chat()
        w, v = self.w, self.v
        tray = v.tray
        modes = ("Desktop", "Overlay", "Mini", "Background")
        actions = {a.text(): a for a in v.tray_menu.actions()}

        def enter(mode):
            if mode == "Background":
                v.hide()
            elif v.hidden or v.mode == "Desktop":
                actions[mode + " Mode"].trigger()
            else:
                v.switch(mode)
            app.processEvents()
            self.assertEqual(v.hidden, mode == "Background")
            self.assertEqual(tray.isVisible(), mode in ("Desktop", "Background"))
            self.assertEqual(w.isVisible(), mode in ("Desktop", "Overlay"))
            self.assertEqual(v.mini.isVisible(), mode == "Mini")
            self.assertIs(tray, v.tray)
            if mode != "Background":
                self.assertEqual(v.mode, mode)

        for _ in range(3):
            for source in modes:
                for target in modes:
                    if source != target:
                        with self.subTest(source=source, target=target):
                            enter(source)
                            enter(target)
        self.assertEqual(w.editor.toPlainText(), "draft")
        self.assertEqual(len(w.history), 2)
        self.assertEqual(len(v.findChildren(QSystemTrayIcon)), 1)
        w.api.assert_not_called()
        w.shortcuts.start.assert_called_once()

    def test_direct_floating_launch_defers_native_tray(self):
        for mode in ("Mini", "Overlay"):
            self.w.shutdown()
            prefs = Preferences(self.path)
            prefs.startup_mode = mode
            prefs.save()
            self.launch()
            v = self.v
            self.assertEqual(v.mode, mode)
            self.assertFalse(v.tray.isVisible())
            self.assertTrue(v.tray.icon().isNull())
            if app.platformName() == "windows":
                import os
                import win32gui
                import win32process

                def count_handlers():
                    handles = []

                    def collect(hwnd, _):
                        if (win32process.GetWindowThreadProcessId(hwnd)[1] == os.getpid()
                                and "TrayIconMessageWindow" in win32gui.GetClassName(hwnd)):
                            handles.append(hwnd)

                    win32gui.EnumWindows(collect, None)
                    return len(handles)

                self.assertEqual(count_handlers(), 0)
            v.hide()
            self.assertTrue(v.tray.isVisible())
            self.assertFalse(v.tray.icon().isNull())
            if app.platformName() == "windows":
                self.assertEqual(count_handlers(), 1)
            self.w.restore()
            self.assertFalse(v.tray.isVisible())
            if app.platformName() == "windows":
                self.assertEqual(count_handlers(), 0)

    def test_mini_control_and_logo_round_trip(self):
        self.chat()
        w, v = self.w, self.v
        w.prefs.opacity = 68
        v.overlay.click()
        QTest.qWait(35)
        self.assertEqual(v.shrink.toolTip(), "Collapse to Mini Mode")
        self.assertEqual(v.shrink.accessibleName(), v.shrink.toolTip())
        self.assertFalse(v.shrink.icon().isNull())
        self.assertTrue(all(b.isVisible() for b in (v.desktop, v.shrink, w.settings, v.dismiss)))
        before = w.pos(), w.size(), w.windowOpacity()
        QTest.mouseClick(v.shrink, Qt.LeftButton)
        self.assertEqual(v.mode, "Mini")
        self.assertFalse(v.mini.icon().isNull())
        self.assertFalse(v.tray.isVisible())
        QTest.mouseClick(v.mini, Qt.LeftButton)
        QTest.qWait(35)
        self.assertEqual(v.mode, "Overlay")
        self.assertEqual((w.pos(), w.size(), w.windowOpacity()), before)
        self.assertFalse(v.tray.isVisible())
        v.dismiss.click()
        self.assertTrue(v.hidden and v.tray.isVisible())
        w.shortcut(3)
        self.assertTrue(w.isVisible() and not v.tray.isVisible())

    def test_floating_windows_accept_input_and_restore_desktop(self):
        self.chat()
        w, v = self.w, self.v
        w.prefs.pin = True
        for mode in ("Overlay", "Mini", "Overlay", "Desktop"):
            v.switch(mode)
            QTest.qWait(45)
            widget = v.active
            tool = mode != "Desktop" and not MAC
            self.assertEqual(widget.windowType(), Qt.Tool if tool else Qt.Window)
            self.assertFalse(widget.windowFlags() & Qt.WindowDoesNotAcceptFocus)
            self.assertTrue(widget.windowFlags() & Qt.WindowStaysOnTopHint)
            if app.platformName() == "windows":
                import win32con
                import win32gui
                hwnd = int(widget.winId())
                style = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
                self.assertEqual(bool(style & win32con.WS_EX_TOOLWINDOW), tool)
                if tool:
                    self.assertFalse(style & win32con.WS_EX_APPWINDOW)
                else:
                    self.assertFalse(win32gui.GetWindow(hwnd, win32con.GW_OWNER))
            if mode != "Mini":
                self.assertIs(w.focusWidget(), w.editor)
                QTest.keyClicks(w.editor, "x")
        self.assertEqual(w.editor.toPlainText().count("x"), 3)

    def test_click_through_temporarily_restores_tray(self):
        w, v = self.w, self.v
        v.switch("Overlay")
        for recovery in (lambda: w.shortcut(3), v.tray_menu.actions()[0].trigger,
                         lambda: (v.tray.hide(), v.check_access())):
            self.assertFalse(v.tray.isVisible())
            v.set_passthrough(True)
            self.assertTrue(v.tray.isVisible() and v.passthrough)
            recovery()
            self.assertFalse(v.passthrough or v.tray.isVisible())
            self.assertFalse(w.windowFlags() & Qt.WindowTransparentForInput)
        v.set_passthrough(True)
        w.shortcut(2)
        self.assertTrue(v.hidden and v.tray.isVisible())
        self.assertFalse(v.passthrough)
        w.shortcut(3)
        self.assertFalse(v.tray.isVisible())

    def test_missing_tray_keeps_a_reachable_desktop(self):
        w, v = self.w, self.v
        v.available.return_value = False
        for mode in ("Overlay", "Mini"):
            v.switch(mode)
            v.hide()
            self.assertFalse(v.hidden)
            self.assertEqual(v.mode, "Desktop")
            self.assertEqual(w.windowType(), Qt.Window)
            self.assertTrue(w.isVisible())
            w.restore()
            self.assertFalse(w.isMinimized())

    def test_cocoa_activation_policy_transitions(self):
        # Test the native policy requests without changing the host's Dock.
        kit = MagicMock(NSApplicationActivationPolicyRegular=0, NSApplicationActivationPolicyAccessory=1)
        native = kit.NSApplication.sharedApplication.return_value
        native.activationPolicy.return_value = 0

        def apply(policy):
            native.activationPolicy.return_value = policy
            return True

        native.setActivationPolicy_.side_effect = apply
        v = self.v
        with patch.dict(sys.modules, AppKit=kit), patch("upassist.views.MAC", True), \
                patch.object(QApplication, "platformName", return_value="cocoa"):
            v.switch("Overlay")
            v.switch("Mini")
            v.hide()
            v.switch("Desktop")
            v.hide()
            self.w.restore()
            self.assertEqual([call.args[0] for call in native.setActivationPolicy_.call_args_list],
                             [1, 0, 1, 0])

    def test_desktop_overlay_and_restore(self):
        self.chat()
        w, v = self.w, self.v
        self.assertEqual(v.mode, "Desktop")
        w.resize(660, 640)
        w.move(52, 36)
        QTest.qWait(35)
        origin = w.pos(), w.size()
        v.overlay.click()
        self.assertTrue(w.windowFlags() & Qt.FramelessWindowHint)
        self.assertTrue(w.windowFlags() & Qt.WindowStaysOnTopHint)
        self.assertTrue(w.full.isVisible() and w.region.isVisible())
        v.desktop.click()
        QTest.qWait(35)
        self.assertFalse(w.windowFlags() & Qt.FramelessWindowHint)
        self.assertFalse(w.windowFlags() & Qt.WindowStaysOnTopHint)
        self.assertEqual((w.pos(), w.size()), origin)

    def test_mini_drag_click_menu(self):
        v = self.v
        v.switch("Overlay")
        v.shrink.click()
        self.assertTrue(v.mini.isVisible() and self.w.isHidden())
        self.assertFalse(v.mini.text())
        self.assertTrue(v.mini.windowFlags() & Qt.WindowStaysOnTopHint)
        old = v.mini.pos()
        QTest.mousePress(v.mini, Qt.LeftButton, pos=QPoint(40, 40))
        QTest.mouseRelease(v.mini, Qt.LeftButton, pos=QPoint(4, 4))
        QTest.qWait(20)
        self.assertEqual(v.mode, "Mini")
        self.assertNotEqual(old, v.mini.pos())
        saved = v.mini.pos()
        QTest.mouseClick(v.mini, Qt.LeftButton)
        self.assertEqual(v.mode, "Overlay")
        v.switch("Mini")
        QTest.qWait(20)
        self.assertEqual(saved, v.mini.pos())
        self.assertEqual([a.text() for a in v.mini_menu.actions() if a.text()],
                         ["Open Overlay", "Open Desktop", "Settings", "Hide", "Quit"])

    def test_minimum_overlay_attachment_and_grip(self):
        self.chat()
        w, v = self.w, self.v
        v.switch("Overlay")
        QTest.qWait(30)
        w.resize(400, 500)
        image = QPixmap(620, 410)
        image.fill(Qt.darkCyan)
        w.selected(image, None)
        QTest.qWait(40)
        self.assertTrue(v.grip.isVisible())
        for control in (w.submit, w.full, w.region, w.attachment):
            self.assertTrue(control.isVisible())
            self.assertGreaterEqual(control.height(), control.minimumSizeHint().height())
        self.assertGreaterEqual(w.body.height(), 70)
        start = w.windowHandle().framePosition()
        QTest.mousePress(v.bar, Qt.LeftButton, pos=QPoint(100, 12))
        QTest.mouseMove(v.bar, QPoint(40, 12))
        QTest.mouseRelease(v.bar, Qt.LeftButton, pos=QPoint(40, 12))
        QTest.qWait(40)
        self.assertLess(w.windowHandle().framePosition().x(), start.x())

    def test_login_failure_preserves_preferences_and_bindings(self):
        with patch.object(startup, "registered", return_value=False), \
                patch.object(startup, "executable", return_value=Path("synthetic")):
            d = Settings(self.w)
        d.login_start.setChecked(True)
        d.start_mode.setCurrentText("Overlay")
        d.opacity.setValue(55)
        d.mode_fields[0].assign("Alt+F6")
        with patch.object(startup, "set_registered", side_effect=OSError):
            d.save()
        self.assertFalse(d.result())
        self.w.shortcuts.start.assert_called_with(DEFAULTS)
        self.assertEqual(self.w.prefs.startup_mode, REMEMBER)
        self.assertEqual(self.w.prefs.opacity, 100)
        self.assertFalse(self.path.exists())

    def test_show_shortcut_keeps_position_after_hide(self):
        self.w.resize(650, 600)
        self.w.move(65, 90)
        QTest.qWait(150)
        position = self.w.pos()
        self.w.shortcut(2)
        self.w.shortcut(3)
        QTest.qWait(30)
        self.assertEqual(self.w.pos(), position)

    def test_tray_close_and_shortcuts(self):
        self.chat()
        w, v = self.w, self.v
        tray = v.tray
        v.start()
        self.assertIs(tray, v.tray)
        self.assertEqual([a.text() for a in v.tray_menu.actions() if a.text()],
                         ["Open UP Assist", "Desktop Mode", "Overlay Mode", "Mini Mode", "Settings", "Quit"])
        for mode in ("Desktop", "Overlay", "Mini"):
            v.switch(mode)
            v.active.close()
            self.assertTrue(v.active.isHidden())
            self.assertFalse(w.closing)
            if MAC:
                v.tray_menu.actions()[0].trigger()
            else:
                v.tray.activated.emit(QSystemTrayIcon.Trigger)
            self.assertTrue(v.active.isVisible())
            w.shortcut(2)
            self.assertTrue(v.active.isHidden())
            w.shortcut(4)
            self.assertTrue(v.active.isVisible())
            self.assertEqual(v.mode, mode)
        w.shortcut(5)
        self.assertEqual(v.mode, "Overlay")
        w.shortcut(6)
        self.assertEqual(v.mode, "Desktop")
        self.assertEqual(w.editor.toPlainText(), "draft")
        w.shortcuts.start.assert_called_once()

    def test_unavailable_tray(self):
        self.v.hide()
        self.v.available.return_value = False
        self.v.check_access()
        self.assertTrue(self.w.isVisible())
        self.v.switch("Mini")
        self.v.hide()
        self.assertTrue(self.w.isVisible())
        self.assertEqual(self.v.mode, "Desktop")
        self.w.restore()
        self.assertFalse(self.w.isMinimized())

    def test_explicit_quit_is_idempotent(self):
        self.v.switch("Mini")
        with patch.object(QApplication, "quit") as quit_app:
            self.v.mini_menu.actions()[-1].trigger()
            quit_app.assert_called_once()
        self.assertTrue(self.w.closing)
        self.assertFalse(self.v.tray.isVisible() or self.v.mini.isVisible())
        self.w.shutdown()
        self.w.shortcuts.stop.assert_called_once()

    def test_click_through_requires_both_exits(self):
        v = self.v
        v.switch("Overlay")
        for tray, registered in [(False, True), (True, False), (True, True)]:
            v.available.return_value = tray
            self.w.shortcuts.actions = {DEFAULTS[3]: 3} if registered else {}
            v.set_passthrough(True)
            self.assertEqual(v.passthrough, tray and registered)
        self.assertTrue(self.w.windowFlags() & Qt.WindowTransparentForInput)
        self.assertTrue(v.indicator.isVisible())
        self.w.shortcut(3)
        self.assertFalse(self.w.windowFlags() & Qt.WindowTransparentForInput)
        v.set_passthrough(True)
        v.available.return_value = False
        v.check_access()
        self.assertFalse(v.passthrough)

    def test_settings_and_tray_restore_input(self):
        v = self.v
        v.switch("Overlay")
        dialog = Settings(self.w)
        dialog.click.setChecked(True)
        dialog.save()
        self.assertTrue(v.passthrough)
        v.tray_menu.actions()[0].trigger()
        self.assertFalse(v.passthrough)
        v.set_passthrough(True)
        QTimer.singleShot(50, lambda: app.activeModalWidget().reject())
        self.w.open_settings()
        self.assertFalse(v.passthrough)

    def test_opacity_live_preview_cancel_and_restart(self):
        self.v.switch("Overlay")
        d = Settings(self.w)
        d.opacity.setValue(30)
        self.assertAlmostEqual(self.w.windowOpacity(), .30, places=2)
        d.reject()
        self.assertEqual(self.w.windowOpacity(), 1)
        d = Settings(self.w)
        d.opacity.setValue(64)
        d.save()
        self.v.set_passthrough(True)
        self.w.shutdown()
        self.launch()
        self.assertEqual(self.v.mode, "Overlay")
        self.assertFalse(self.v.passthrough)
        self.assertAlmostEqual(self.w.windowOpacity(), .64, places=2)
        self.v.switch("Desktop")
        self.assertEqual(self.w.windowOpacity(), 1)

    def test_fixed_startup_reset_and_restore(self):
        d = Settings(self.w)
        d.start_mode.setCurrentText("Mini")
        d.save()
        self.v.switch("Overlay")
        QTest.qWait(25)  # Let Qt finish removing the native title bar before QWidget.move.
        self.w.move(80, 55)
        self.w.resize(470, 540)
        QTest.qWait(20)
        self.w.shutdown()
        self.launch()
        self.assertEqual(self.v.mode, "Mini")
        self.v.switch("Overlay")
        QTest.qWait(25)
        self.assertEqual(self.w.pos(), QPoint(80, 55))
        self.assertEqual(self.w.size(), QSize(470, 540))
        self.v.reset()
        self.assertFalse(self.v.positions)

    def test_capture_cancel_denied_and_success(self):
        self.chat()
        w, v = self.w, self.v
        w.prefs.opacity = 75
        pixmap = QPixmap(80, 80)
        pixmap.fill(Qt.blue)
        for mode in ("Overlay", "Mini"):
            v.switch(mode)
            QTest.qWait(30)
            pos = v.active.pos()
            with patch("upassist.window.grab", return_value=pixmap):
                w.shortcut(0)
                self.assertTrue(v.active.isHidden())
                w.restore()
                self.assertTrue(v.active.isHidden())
                QTest.qWait(310)
                self.assertTrue(w.image)
            with patch("upassist.desktop.grab", return_value=pixmap):
                w.shortcut(1)
                QTest.qWait(310)
                QTest.keyClick(w.overlays[0], Qt.Key_Escape)
                self.assertFalse(w.capturing)
            with patch("upassist.window.grab", side_effect=Problem("Permission denied")):
                w.shortcut(0)
                QTest.qWait(310)
                self.assertIn("denied", w.status.text())
            self.assertEqual(v.mode, mode)
            self.assertTrue(v.active.isVisible())
            self.assertEqual(v.active.pos(), pos)
            self.assertAlmostEqual(v.active.windowOpacity(), .75 if mode == "Overlay" else 1, places=2)
            self.assertEqual(w.editor.toPlainText(), "draft")
            w.api.assert_not_called()

    def test_100_cycles_preserve_one_workspace(self):
        self.chat()
        w, v = self.w, self.v
        w.image = b"synthetic"
        w.attachment.show()
        expected = (w.chat_id, w.session, w.models.currentData(), w.history.copy(), w.transcript, v.tray)
        for _ in range(100):
            for mode in ("Overlay", "Mini", "Overlay", "Desktop"):
                v.switch(mode)
                app.processEvents()
                self.assertTrue(v.active.isVisible())
            v.hide()
            w.restore()
            self.assertEqual(expected, (w.chat_id, w.session, w.models.currentData(), w.history, w.transcript, v.tray))
            self.assertTrue(w.archive.private)
            self.assertEqual(w.editor.toPlainText(), "draft")
            self.assertEqual(w.image, b"synthetic")
        self.assertEqual(len(REGISTRY), 20)
        self.assertEqual(len(v.findChildren(QSystemTrayIcon)), 1)
        w.shortcuts.start.assert_called_once()
        w.vault.read.assert_not_called()
        w.api.assert_not_called()

    def streaming(self):
        self.chat()
        gate = threading.Event()

        async def reply(*args):
            self.calls.append(args)
            current_options.get()["progress"]("first chunk")
            while not gate.is_set():
                await asyncio.sleep(.01)
            return "complete answer"

        self.w.api = reply
        self.w.send()
        for _ in range(100):
            QTest.qWait(10)
            if self.w.partial.toPlainText():
                break
        self.assertEqual(self.w.partial.toPlainText(), "first chunk")
        return gate

    def test_streaming_while_hidden(self):
        gate = self.streaming()
        w, v = self.w, self.v
        job = w.job
        for mode in ("Overlay", "Mini", "Desktop"):
            v.switch(mode)
            self.assertIs(w.job, job)
            self.assertIs(w.body.currentWidget(), w.partial)
        w.close()
        self.assertFalse(job.cancelled)
        gate.set()
        for _ in range(100):
            QTest.qWait(10)
            if not w.job:
                break
        self.assertTrue(w.isHidden())
        w.restore()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(w.history[-2:], [("user", "draft"), ("assistant", "complete answer")])
        self.assertEqual(len(w.history), 4)

    def test_quit_cancels_worker(self):
        self.streaming()
        job = self.w.job
        self.v.hide()
        self.w.shutdown()
        self.assertFalse(job.isRunning())
        self.assertTrue(job.cancelled)
        self.assertEqual(len(self.calls), 1)
