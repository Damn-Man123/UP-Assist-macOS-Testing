"""Focus-scoped Qt interaction, persistence and native registration regression tests."""
import ctypes
import json
import sys
import unittest
import uuid
from pathlib import Path
from unittest.mock import MagicMock, patch

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QTabWidget

from upassist.providers import Problem
from upassist.settings import Settings
from upassist.shortcuts import MAC_KEYS, WIN_KEYS, Shortcuts
from upassist.system import (ACTIONS, DEFAULTS, KEYS, MAC, Preferences, check_reserved,
                             normalize, normalize_combo, shortcut_label)
from upassist.window import Window

app = QApplication.instance() or QApplication([])
WINDOWS = sys.platform == "win32" and app.platformName() == "windows"


class ShortcutSettings(unittest.TestCase):
    def setUp(self):
        Path(".work").mkdir(exist_ok=True)
        self.path = Path(".work") / f"shortcuts-{uuid.uuid4().hex}.json"
        self.addCleanup(self.path.unlink, missing_ok=True)
        self.prefs = Preferences(self.path)
        self.hotkeys = MagicMock()
        self.main = Window(self.prefs, MagicMock(), MagicMock(), self.hotkeys)
        self.main.show()
        self.dialog = Settings(self.main)
        self.dialog.show()
        self.dialog.findChild(QTabWidget).setCurrentIndex(1)
        self.dialog.activateWindow()
        QTest.qWait(40)
        self.field = self.dialog.fields[4]

    def tearDown(self):
        self.dialog.reject()
        self.dialog.deleteLater()
        self.main.close()
        self.main.deleteLater()
        app.processEvents()

    def begin(self, field=None):
        field = field or self.field
        QTest.mouseClick(field, Qt.LeftButton)
        self.assertTrue(field.hasFocus())
        self.assertTrue(field.recording)
        self.assertEqual(field.text(), "Press your shortcut...")

    def record(self, key, mods=Qt.NoModifier, field=None):
        field = field or self.field
        self.begin(field)
        QTest.keyClick(field, key, mods)
        self.assertFalse(field.recording)

    def test_live_modifiers_and_release(self):
        self.begin()
        field = self.field
        QTest.keyPress(field, Qt.Key_Control)
        first = "Cmd" if MAC else "Ctrl"
        self.assertEqual(field.text(), shortcut_label(first))
        QTest.keyPress(field, Qt.Key_Shift)
        QTest.keyPress(field, Qt.Key_F6)
        expected = normalize_combo(first + "+Shift+F6")
        self.assertEqual(field.text(), shortcut_label(expected))
        self.assertEqual(field.combo, DEFAULTS[4])
        QTest.keyRelease(field, Qt.Key_F6)
        self.assertTrue(field.recording)
        QTest.keyRelease(field, Qt.Key_Shift)
        QTest.keyRelease(field, Qt.Key_Control)
        self.assertFalse(field.recording)
        self.assertEqual(field.combo, expected)

    def test_key_families_and_platform_modifier(self):
        for key, name in [(Qt.Key_B, "B"), (Qt.Key_8, "8"), (Qt.Key_0, "0"),
                          (Qt.Key_Space, "Space"), (Qt.Key_Left, "Left"),
                          (Qt.Key_Right, "Right"), (Qt.Key_Up, "Up"), (Qt.Key_Down, "Down")]:
            self.record(key, Qt.ControlModifier | Qt.AltModifier)
            self.assertEqual(self.field.combo.split("+")[-1], name)
        self.record(Qt.Key_F7, Qt.MetaModifier | Qt.ShiftModifier)
        self.assertIn("Ctrl" if MAC else "Win", self.field.combo)
        self.assertEqual(set(WIN_KEYS), KEYS)
        self.assertEqual(set(MAC_KEYS), KEYS)

    def test_function_keys(self):
        for i in range(12):
            self.record(Qt.Key(Qt.Key_F1 + i))
            self.assertEqual(self.field.combo, f"F{i+1}")
            if not MAC and i == 11:
                self.assertIn("reserved", self.dialog.message.text())
                self.assertFalse(self.dialog.save_button.isEnabled())
            else:
                self.assertTrue(self.dialog.save_button.isEnabled())

    def test_repeat_and_escape(self):
        self.begin()
        QTest.keyPress(self.field, Qt.Key_Alt)
        previous = self.field.text()
        for kind in (QEvent.KeyPress, QEvent.KeyRelease):
            event = QKeyEvent(kind, Qt.Key_K, Qt.AltModifier, "", True, 4)
            QApplication.sendEvent(self.field, event)
            self.assertEqual(self.field.text(), previous)
        QTest.keyClick(self.field, Qt.Key_Escape)
        self.assertTrue(self.dialog.isVisible())
        self.assertFalse(self.field.recording)
        self.assertEqual(self.field.combo, DEFAULTS[4])

    def test_only_explicit_focus(self):
        self.begin()
        QTest.keyPress(self.field, Qt.Key_Alt)
        self.dialog.save_button.setFocus()
        self.assertFalse(self.field.recording)
        self.assertEqual(self.field.text(), shortcut_label(DEFAULTS[4]))
        QTest.keyClick(self.field, Qt.Key_K, Qt.AltModifier)
        self.assertEqual(self.field.combo, DEFAULTS[4])
        self.assertTrue(self.field.isReadOnly())

    def test_clear_and_save(self):
        self.record(Qt.Key_Backspace)
        self.record(Qt.Key_Backspace, field=self.dialog.fields[0])
        self.assertEqual(self.field.combo, "")
        self.assertEqual(self.field.text(), "Unassigned")
        self.dialog.save_button.click()
        self.assertEqual(Preferences(self.path).keys, ["", *DEFAULTS[1:4], ""])
        self.hotkeys.start.assert_called_with(["", *DEFAULTS[1:4], ""])

    def test_duplicate_invalid_and_defaults(self):
        self.record(Qt.Key_J)
        self.assertTrue(self.dialog.message.text())
        self.assertEqual(self.field.combo, DEFAULTS[4])
        self.record(Qt.Key_K, Qt.AltModifier, self.dialog.fields[0])
        self.record(Qt.Key_K, Qt.AltModifier)
        self.assertIn(ACTIONS[0], self.dialog.message.text())
        self.assertFalse(self.dialog.save_button.isEnabled())
        self.dialog.save()
        self.assertFalse(self.path.exists())
        self.dialog.defaults()
        self.assertEqual([f.combo for f in self.dialog.fields], DEFAULTS)
        self.assertTrue(self.dialog.save_button.isEnabled())

    def test_cancel_discards(self):
        self.record(Qt.Key_F8, Qt.AltModifier)
        self.dialog.reject()
        self.assertEqual(self.prefs.keys, DEFAULTS)
        self.assertFalse(self.path.exists())
        self.assertEqual(self.hotkeys.start.call_count, 1)

    def test_save_and_reopen(self):
        self.record(Qt.Key_F8, Qt.AltModifier)
        self.dialog.save_button.click()
        saved = Preferences(self.path)
        self.assertEqual(saved.keys, DEFAULTS[:4] + ["Alt+F8"])
        self.hotkeys.start.assert_called_with(saved.keys)
        reopened = Settings(self.main)
        self.assertEqual(reopened.fields[4].text(), shortcut_label("Alt+F8"))
        reopened.deleteLater()

    def test_storage_failure_restores_registrations(self):
        self.record(Qt.Key_F7, Qt.AltModifier)
        with patch.object(self.prefs, "save", side_effect=OSError):
            self.dialog.save()
        self.hotkeys.start.assert_called_with(DEFAULTS)
        self.assertEqual(self.prefs.keys, DEFAULTS)
        self.assertIn("restored", self.dialog.message.text())

    def test_toggle_keeps_window_and_pending_work(self):
        self.dialog.reject()
        w = self.main
        w.workspace()
        w.history.extend([("user", "first"), ("assistant", "answer")])
        w.editor.setPlainText("draft")
        w.image = b"mock attachment"
        w.pending = "pending"
        w.move(90, 70)
        QTest.qWait(30)
        before = (w.pos(), w.size(), w.history.copy(), w.editor.toPlainText(), w.image, w.pending)
        w.shortcut(4)
        self.assertTrue(w.isHidden())
        w.shortcut(4)
        QTest.qWait(30)
        self.assertTrue(w.isVisible())
        self.assertEqual(before, (w.pos(), w.size(), w.history, w.editor.toPlainText(), w.image, w.pending))

    def test_legacy_migration(self):
        previous = ["Alt+1", "Alt+2", "Alt+3", "Alt+4"]
        for toggle_used in (True, False):
            previous[0] = DEFAULTS[-1] if toggle_used else "Alt+1"
            self.path.write_text(json.dumps(dict(shortcuts=previous, dark=True)), encoding="utf-8")
            restored = Preferences(self.path)
            self.assertTrue(restored.dark)
            self.assertEqual(restored.keys[:4], previous)
            self.assertEqual(restored.keys[-1], "" if toggle_used else DEFAULTS[-1])
            restored.save()
            self.assertEqual(Preferences(self.path).keys, restored.keys)

    def test_shortcut_names_and_reservations(self):
        self.assertEqual(shortcut_label("Ctrl+Alt+Shift+Cmd+Left", True), "⌃ ⌥ ⇧ ⌘ ←")
        self.assertEqual(shortcut_label("Ctrl+Win+Space", False), "Ctrl+Win+Space")
        for value, mac in [("Cmd+Q", True), ("Cmd+Space", True), ("Win+L", False),
                           ("Alt+F4", False), ("Ctrl+F12", False)]:
            with self.assertRaisesRegex(ValueError, "reserved"):
                check_reserved(value, mac)
        for invalid in ("Ctrl+F13", "Ctrl+A+B", "Ctrl+Ctrl+Right", "Shift+A", "Space", "Ctrl+"):
            with self.assertRaises(ValueError):
                normalize_combo(invalid)
        with self.assertRaisesRegex(ValueError, "assigned"):
            normalize(["Control+Alt+8", "Alt+Ctrl+8", "", "", ""])

    @unittest.skipUnless(WINDOWS, "Windows native registrations")
    def test_focused_existing_hotkey_never_executes(self):
        manager = Shortcuts()
        self.addCleanup(manager.stop)
        events = []
        manager.activated.connect(events.append)
        manager.start(["Ctrl+Alt+Shift+8", "", "", "", ""])
        self.begin()
        token = next(iter(manager.listener.ids))
        self.assertTrue(ctypes.windll.user32.PostThreadMessageW(
            ctypes.windll.kernel32.GetCurrentThreadId(), 0x312, token, 0))
        QTest.qWait(100)
        self.assertEqual(events, [])
        self.assertEqual(self.field.combo, "Ctrl+Alt+Shift+8")

    @unittest.skipUnless(WINDOWS, "Windows native registrations")
    def test_busy_chord_at_startup_leaves_other_actions_available(self):
        manager = Shortcuts()
        self.addCleanup(manager.stop)
        user = ctypes.windll.user32
        self.assertTrue(user.RegisterHotKey(None, 0x299B, 0x4007, ord("4")))
        self.addCleanup(user.UnregisterHotKey, None, 0x299B)
        with self.assertRaisesRegex(Problem, "Unavailable"):
            manager.start(["Ctrl+Alt+Shift+4", "", "", "", "Ctrl+Alt+Shift+5"], initial=True)
        self.assertEqual(manager.actions, {"Ctrl+Alt+Shift+5": 4})

    @unittest.skipUnless(WINDOWS, "Windows native registrations")
    def test_real_conflict_keeps_old_shortcuts_and_releases_new(self):
        manager = Shortcuts()
        self.addCleanup(manager.stop)
        original = ["Ctrl+Alt+Shift+7", "", "", "", "Ctrl+Alt+Shift+6"]
        manager.start(original)
        old_ids = manager.listener.ids.copy()
        user = ctypes.windll.user32
        self.assertTrue(user.RegisterHotKey(None, 0x299A, 0x4007, ord("4")))
        self.addCleanup(user.UnregisterHotKey, None, 0x299A)
        with self.assertRaisesRegex(Problem, "unavailable"):
            manager.start(["Ctrl+Alt+Shift+5", "Ctrl+Alt+Shift+4", "", "", ""])
        self.assertEqual(manager.listener.ids, old_ids)
        events = []
        manager.activated.connect(events.append)
        self.assertTrue(user.PostThreadMessageW(ctypes.windll.kernel32.GetCurrentThreadId(), 0x312,
                                                manager.bindings[original[4]], 0))
        QTest.qWait(60)
        self.assertEqual(events, [4])
        manager.start(["Ctrl+Alt+Shift+5", "", "", "", ""])
        self.assertEqual(list(manager.listener.ids.values()), ["Ctrl+Alt+Shift+5"])
