import asyncio
import ctypes
import io
import json
import sys
import unittest
import uuid
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image
from PySide6.QtCore import QPoint, QRect, Qt, QTimer
from PySide6.QtGui import QPixmap, QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox, QLineEdit

from upassist.desktop import Region, Shortcuts, encode
from upassist.providers import Model, OPEN, CLAUDE, Problem
from upassist.settings import Settings
from upassist.system import DEFAULTS, FOOTER, Preferences, Vault, normalize
from upassist.window import Window

app = QApplication.instance() or QApplication([])
MOCK = "sk-proj-" + uuid.uuid4().hex


def frame():
    pixmap = QPixmap(500, 400)
    pixmap.fill(QColor("#31ca90"))
    pixmap.setDevicePixelRatio(1.25)
    return pixmap


class Local(unittest.TestCase):
    def test_preferences_allowlist(self):
        work = Path(".work")
        work.mkdir(exist_ok=True)
        path = work / (uuid.uuid4().hex + ".json")
        self.addCleanup(path.unlink, missing_ok=True)
        path.write_text("{", encoding="utf-8")
        prefs = Preferences(path)
        prefs.secret = MOCK
        prefs.dark = True
        prefs.save()
        self.assertEqual(set(json.loads(path.read_bytes())), {"dark", "pin", "shortcuts"})
        self.assertNotIn(MOCK, path.read_text())
        self.assertTrue(Preferences(path).dark)

    def test_normalize(self):
        self.assertEqual(normalize(DEFAULTS), DEFAULTS)
        with self.assertRaises(ValueError):
            normalize(["Ctrl+Shift+A", "Shift+Ctrl+A", "Alt+B", "Alt+D"])
        for invalid in ["F", "Ctrl+Tab", "Ctrl+Ctrl+Z", "Meta+R"]:
            with self.assertRaises(ValueError):
                normalize([invalid, *DEFAULTS[1:]])

    @unittest.skipUnless(sys.platform == "win32", "Requires Windows")
    def test_real_credential_manager(self):
        vault = Vault("UP Assist regression " + uuid.uuid4().hex)
        self.assertIsNone(vault.read(OPEN))
        try:
            vault.write(OPEN, MOCK)
            self.assertTrue(vault.read(OPEN) == MOCK)
            vault.write(OPEN, MOCK + "x")
            self.assertTrue(vault.read(OPEN) == MOCK + "x")
        finally:
            vault.remove(OPEN)
        self.assertIsNone(vault.read(OPEN))

    @unittest.skipUnless(sys.platform == "win32" and app.platformName() == "windows", "Native Windows")
    def test_windows_hotkeys(self):
        keys = Shortcuts()
        self.addCleanup(keys.stop)
        events = []
        keys.activated.connect(events.append)
        keys.start(["Ctrl+Alt+Shift+" + c for c in "7645"])
        for token in keys.listener.ids:
            self.assertTrue(ctypes.windll.user32.PostThreadMessageW(
                ctypes.windll.kernel32.GetCurrentThreadId(), 0x312, token, 0))
        QTest.qWait(60)
        self.assertEqual(events, [0, 1, 2, 3])
        keys.stop()
        keys.start(["Ctrl+Alt+Shift+" + c for c in "7645"])

    def test_capture_at_scale(self):
        with Image.open(io.BytesIO(encode(frame(), QRect(4, 12, 120, 80)))) as im:
            self.assertEqual(im.size, (150, 100))
            self.assertEqual(im.getpixel((3, 3)), (49, 202, 144))
        large = QPixmap(3200, 1200)
        large.fill(Qt.red)
        with Image.open(io.BytesIO(encode(large))) as im:
            self.assertEqual(im.size, (2048, 768))

    def test_black_capture(self):
        pic = frame()
        pic.fill(Qt.black)
        with self.assertRaises(Problem):
            encode(pic)

    def test_region_cancel(self):
        with patch("upassist.desktop.grab", return_value=frame()):
            view = Region(app.primaryScreen())
            results = []
            view.chosen.connect(lambda *r: results.append(r))
            QTest.keyClick(view, Qt.Key_Escape)
            view.dispose()
            self.assertEqual(results, [(None, None)])


class UI(unittest.TestCase):
    def setUp(self):
        self.calls = []

        async def fake(*args):
            self.calls.append(args)
            if len(args) == 2:
                return [Model("mock-chat", True), Model("mock-alt", False)]
            return "**Hello**\n\n" + chr(96) * 3 + "py\nprint(123)\n" + chr(96) * 3

        self.vault = MagicMock()
        self.vault.read.return_value = MOCK
        prefs = Preferences(Path(".work") / uuid.uuid4().hex)
        prefs.save = MagicMock()
        self.w = Window(prefs, self.vault, fake, MagicMock())
        self.w.show()
        QTest.qWait(25)

    def tearDown(self):
        self.w.close()
        self.wait()
        self.w.deleteLater()
        app.processEvents()

    def wait(self):
        for _ in range(300):
            QTest.qWait(10)
            if not self.w.job:
                return
        self.fail("Worker did not stop")

    def connect(self):
        self.w.secret.setText(MOCK)
        self.w.connect_btn.click()
        self.wait()
        self.assertEqual(self.w.provider, OPEN)
        self.vault.write.assert_called_once_with(OPEN, MOCK)
        self.assertFalse(self.w.secret.text())

    def test_ambiguous_key(self):
        self.assertEqual(self.w.secret.echoMode(), QLineEdit.Password)
        self.w.secret.setText("ambiguous-mock-value")
        self.w.connect_btn.click()
        self.assertFalse(self.calls)
        self.w.choice.setCurrentText(CLAUDE)
        self.vault.read.return_value = self.w.secret.text()
        self.w.connect_btn.click()
        self.wait()
        self.assertEqual(self.calls[0][0], CLAUDE)

    def test_followup_model_reset_and_copy(self):
        self.connect()
        w = self.w
        w.editor.setPlainText("hello")
        QTest.keyClick(w.editor, Qt.Key_Return)
        self.wait()
        self.assertIn("print(123)", w.transcript.toPlainText())
        self.assertNotIn("**", w.transcript.toPlainText())
        with patch("upassist.window.QApplication.clipboard") as clip:
            w.copy.click()
            clip.return_value.setText.assert_called_once_with(w.history[-1][1])
        w.models.setCurrentIndex(2)
        w.editor.setPlainText("follow up")
        w.submit.click()
        self.wait()
        self.assertEqual(self.calls[-1][2], "mock-alt")
        self.assertEqual(len(self.calls[-1][3]), 2)
        w.new.click()
        self.assertEqual(w.history, [])
        self.assertFalse(w.transcript.toPlainText())

    def test_region_preview_and_new_chat(self):
        self.connect()
        w = self.w
        with patch("upassist.desktop.grab", side_effect=lambda _: frame()):
            w.region.click()
            QTest.qWait(340)
            self.assertEqual(len(w.overlays), len(app.screens()))
            view = w.overlays[0]
            QTest.mousePress(view, Qt.LeftButton, pos=QPoint(4, 4))
            QTest.mouseRelease(view, Qt.LeftButton, pos=QPoint(83, 43))
        self.assertFalse(w.overlays)
        self.assertTrue(w.attachment.isVisible())
        self.assertEqual(len(self.calls), 1)
        with Image.open(io.BytesIO(w.image)) as im:
            self.assertEqual(im.size, (100, 50))
        QTimer.singleShot(40, lambda: app.activeModalWidget().accept())
        w.preview()
        w.models.setCurrentIndex(2)
        w.submit.click()
        self.assertEqual(len(self.calls), 1)
        w.models.setCurrentIndex(0)
        w.submit.click()
        self.wait()
        self.assertEqual(self.calls[-1][-1], w.image)
        w.new.click()
        self.assertIsNone(w.image)
        self.assertFalse(w.history)
        self.assertTrue(w.thumb.pixmap().isNull())

    def test_full_and_shortcuts(self):
        w = self.w
        w.shortcut(2)
        self.assertTrue(w.isHidden())
        w.shortcut(3)
        with patch("upassist.window.grab", return_value=frame()):
            w.shortcut(0)
            QTest.qWait(350)
        self.assertTrue(w.isVisible())
        self.assertTrue(w.image)
        self.assertFalse(self.calls)
        w.detach()
        self.assertIsNone(w.image)

    def test_cancel_discovery(self):
        async def slow(*args):
            await asyncio.sleep(30)
        self.w.api = slow
        self.w.secret.setText(MOCK)
        self.w.connect_btn.click()
        self.w.back.click()
        self.wait()
        self.assertIsNone(self.w.provider)
        self.vault.write.assert_not_called()

    def test_cancel_reset_and_shutdown(self):
        self.connect()
        w = self.w

        async def slow(*args):
            await asyncio.sleep(30)

        w.api = slow
        for action in [w.submit.click, w.new.click, w.close]:
            w.editor.setPlainText("wait")
            w.submit.click()
            QTest.qWait(30)
            action()
            self.wait()
            self.assertEqual(w.history, [])
        self.assertTrue(w.isHidden())

    def test_error_keeps_draft(self):
        self.connect()

        async def failed(*args):
            raise ValueError(MOCK)

        self.w.api = failed
        self.w.editor.setPlainText("retry")
        self.w.submit.click()
        self.wait()
        self.assertNotIn(MOCK, self.w.status.text())
        self.assertEqual(self.w.editor.toPlainText(), "retry")
        self.assertFalse(self.w.history)

    @patch.object(QMessageBox, "question", return_value=QMessageBox.No)
    def test_vault_failure(self, question):
        self.vault.write.side_effect = OSError(MOCK)
        self.w.secret.setText(MOCK)
        self.w.connect_btn.click()
        self.wait()
        question.assert_called_once()
        self.assertIsNone(self.w.provider)
        self.assertNotIn(MOCK, self.w.status.text())

    def test_remove(self):
        self.connect()
        self.w.account.click()
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            self.w.remove.click()
        self.vault.remove.assert_called_once_with(OPEN)
        self.assertIsNone(self.w.provider)

    def test_settings_and_footer(self):
        self.w.workspace()
        self.w.mini.click()
        self.assertTrue(self.w.compact)
        self.assertIn("1.4.0", FOOTER)
        d = Settings(self.w)
        d.dark.setChecked(True)
        d.top.setChecked(True)
        with patch.object(self.w.prefs, "save"):
            d.save()
        self.assertTrue(self.w.prefs.dark)
        self.assertTrue(self.w.windowFlags() & Qt.WindowStaysOnTopHint)
        self.assertFalse(self.w.transcript.openLinks())
        self.assertIsNone(self.w.transcript.loadResource(2, "file:///test.png"))
        d.deleteLater()
