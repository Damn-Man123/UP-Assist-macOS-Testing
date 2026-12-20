"""v1.1.0 model selection, health, UI workflow, diagnostics and single-instance tests."""
import asyncio
import base64
import io
import json
import subprocess
import sys
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from upassist import providers as p
from upassist.instance import SingleInstance
from upassist.limits import RESPONSE_LIMITS
from upassist.model_selection import (AUTO_LABEL, choose_model, diagnose, record_failure,
                                      record_success, recommend_model, sanitize_health)
from upassist.providers import Model
from upassist.settings import Settings
from upassist.status import Problem, Status
from upassist.system import Preferences
from upassist.window import Window

app = QApplication.instance() or QApplication([])
MOCK = "sk-proj-" + uuid.uuid4().hex


def image_pixmap():
    pixmap = QPixmap(120, 80)
    pixmap.fill(QColor("#43b89c"))
    return pixmap


class ModelSelectionTests(unittest.TestCase):
    def test_stable_model_preferred_and_deprecated_or_specialized_excluded(self):
        models = [Model("mock-preview", True, True),
                  Model("gpt-4o-audio-preview", True, True),
                  Model("mock-stable", True, True)]
        self.assertEqual(choose_model(p.OPEN, models)[0].name, "mock-stable")
        self.assertIsNone(choose_model(p.OPEN, [Model("mock-old", True, True, deprecated=True)])[0])
        self.assertIsNone(choose_model(p.OPEN, [Model("mock-text-only", False, True)],
                                       needs_image=True)[0])

    def test_health_records_success_failures_cooldowns_and_sanitizes(self):
        health = {}
        record_failure(health, p.OPEN, "model-a", Status.MODEL_UNAVAILABLE, now=1000)
        self.assertEqual(health[p.OPEN]["model-a"]["cooldown_until"], 1000 + 6 * 3600)
        record_failure(health, p.OPEN, "model-a", Status.MODEL_UNAVAILABLE, now=1100)
        self.assertEqual(health[p.OPEN]["model-a"]["consecutive_failures"], 2)
        self.assertEqual(health[p.OPEN]["model-a"]["cooldown_until"], 1100 + 12 * 3600)
        cooled = Model("model-a", True, True)
        healthy = Model("model-b", False, True)
        self.assertEqual(choose_model(p.OPEN, [cooled, healthy], health, now=1200), (healthy, False))
        self.assertEqual(choose_model(p.OPEN, [cooled], health, now=1200), (cooled, True))
        self.assertEqual(recommend_model(p.OPEN, [cooled, healthy], health, now=1200).name, "model-b")
        record_failure(health, p.OPEN, "rate-a", Status.RATE, now=1000)
        rate_model = Model("rate-a", True, True)
        self.assertEqual(choose_model(p.OPEN, [rate_model], health, now=1001),
                         (rate_model, True))
        record_success(health, p.OPEN, "model-a", now=1300)
        self.assertEqual(health[p.OPEN]["model-a"]["consecutive_failures"], 0)
        self.assertEqual(health[p.OPEN]["model-a"]["cooldown_until"], 0.0)
        self.assertEqual(health[p.OPEN]["model-a"]["successes"], 1)

        record_failure(health, p.OPEN, "vision-a", Status.UNSUPPORTED_IMAGE, now=2000, image=True)
        self.assertTrue(health[p.OPEN]["vision-a"]["no_image"])
        self.assertIsNone(choose_model(p.OPEN, [Model("vision-a", True, True)], health,
                                       needs_image=True, now=2001)[0])

        raw = {
            p.OPEN: {
                "good": {"successes": 2, "failures": True, "cooldown_until": 1e20,
                         "reason": "BAD-REASON", "no_image": True, "extra": "secret text"},
                "bad model name": {"successes": 5},
                "other": "not a dict",
            },
            "Unknown Provider": {"good": {"successes": 4}},
            p.CLAUDE: [],
        }
        clean = sanitize_health(raw, set(p.PROVIDERS))
        self.assertEqual(set(clean), {p.OPEN})
        entry = clean[p.OPEN]["good"]
        self.assertEqual(entry["successes"], 2)
        self.assertEqual(entry["failures"], 0)
        self.assertEqual(entry["cooldown_until"], 10_000_000_000.0)
        self.assertEqual(entry["reason"], "")
        self.assertTrue(entry["no_image"])
        self.assertNotIn("extra", entry)
        self.assertNotIn("secret", json.dumps(clean))
        self.assertNotIn("bad model name", clean[p.OPEN])

    def test_diagnosis_recommends_only_evaluated_compatible_alternatives(self):
        models = [Model("bad", True, True), Model("good", True, True),
                  Model("text-only", False, True)]
        health = {}
        record_failure(health, p.OPEN, "bad", Status.MODEL_UNAVAILABLE, now=100)
        result = diagnose(Status.MODEL_UNAVAILABLE, p.OPEN, "bad", models, health,
                          needs_image=False, now=200)
        self.assertEqual(result.category, Status.MODEL_UNAVAILABLE)
        self.assertEqual(result.recommended, "good")
        self.assertIn("unavailable", result.cause.lower())
        self.assertIn("kept", result.action)
        image_result = diagnose(Status.UNSUPPORTED_IMAGE, p.OPEN, "bad", models, health,
                                needs_image=True, now=200)
        self.assertEqual(image_result.recommended, "good")
        no_alt = diagnose(Status.MODEL_UNAVAILABLE, p.OPEN, "bad", [models[0]], health, now=200)
        self.assertIsNone(no_alt.recommended)
        invalid = diagnose(Status.INVALID, p.OPEN, "good", models, health, now=200)
        self.assertIsNone(invalid.recommended)
        rate = diagnose(Status.RATE, p.OPEN, "good", models, {}, now=30000)
        self.assertEqual(rate.recommended, "bad")

    def test_gemini_discovery_normalizes_names_and_filters_actions(self):
        def row(name, actions=None, **extra):
            data = {"name": name, "supportedGenerationMethods": actions or ["generateContent"]}
            data.update(extra)
            return data
        rows = [
            row("models/gemini-2.5-flash", inputModalities=["TEXT", "IMAGE"],
                outputTokenLimit=65536, inputTokenLimit=1048576, thinking=True),
            row("models/models/gemini-2.5-flash", inputModalities=["TEXT", "IMAGE"]),
            row("models/gemini-2.5-pro", inputModalities=["TEXT", "IMAGE"],
                outputTokenLimit=65536),
            row("models/gemini-2.5-flash-preview-05-20"),
            row("models/text-embedding-004", ["embedContent"]),
            row("models/gemini-count-only", ["countTokens"]),
            row("models/gemini-deprecated", deprecated=True),
            {"name": "models/gemma-3-27b-it", "supportedActions": ["generateContent"],
             "inputModalities": ["TEXT"]},
        ]
        models = p.discover(p.GEMINI, rows)
        names = [model.name for model in models]
        self.assertEqual(set(names), {"gemini-2.5-flash", "gemini-2.5-pro",
                                      "gemini-2.5-flash-preview-05-20", "gemma-3-27b-it"})
        self.assertEqual(len(names), len(set(names)))
        flash = next(model for model in models if model.name == "gemini-2.5-flash")
        self.assertEqual(flash.output_limit, 65536)
        self.assertEqual(flash.context_limit, 1048576)
        self.assertTrue(flash.vision)
        self.assertTrue(flash.text)
        self.assertTrue(flash.reasoning)
        self.assertFalse(any("embedding" in name or "count-only" in name or "deprecated" in name
                             for name in names))

    def test_preferences_limits_and_health_roundtrip(self):
        path = Path(".work") / (uuid.uuid4().hex + ".json")
        self.addCleanup(path.unlink, missing_ok=True)
        prefs = Preferences(path)
        self.assertEqual(prefs.response_limit, "Balanced")
        prefs.response_limit = "Extended"
        prefs.model_health = {}
        record_failure(prefs.model_health, p.OPEN, "gpt-test", Status.RATE, now=500)
        prefs.save()
        raw = json.loads(path.read_text("utf-8"))
        self.assertEqual(set(raw), {"dark", "pin", "shortcuts", "response_limit", "model_health"})
        self.assertEqual(raw["response_limit"], "Extended")
        self.assertNotIn(MOCK, path.read_text("utf-8"))
        loaded = Preferences(path)
        self.assertEqual(loaded.response_limit, "Extended")
        self.assertEqual(loaded.model_health[p.OPEN]["gpt-test"]["failures"], 1)
        path.write_text(json.dumps({"response_limit": "Unlimited", "model_health": {"bad": 1}}))
        loaded = Preferences(path)
        self.assertEqual(loaded.response_limit, "Balanced")
        self.assertEqual(loaded.model_health, {})


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.behavior = None
        self.models = [Model("mock-chat", True, True, output_limit=16384),
                       Model("mock-other", True, True),
                       Model("mock-text", False, True)]
        self.prefs_path = Path(".work") / (uuid.uuid4().hex + ".json")
        self.addCleanup(self.prefs_path.unlink, missing_ok=True)
        self.prefs = Preferences(self.prefs_path)
        self.vault = MagicMock()
        self.vault.read.return_value = MOCK

        async def fake(*args):
            self.calls.append(args)
            if len(args) == 2:
                return list(self.models)
            if self.behavior is not None:
                return await self.behavior(args)
            return "**answer**"

        self.api = fake
        self.w = Window(self.prefs, self.vault, self.api, MagicMock())
        self.w.show()
        QTest.qWait(25)

    def tearDown(self):
        self.w.close()
        self.wait()
        self.w.deleteLater()
        app.processEvents()

    def wait(self, cycles=500):
        for _ in range(cycles):
            QTest.qWait(10)
            if not self.w.job:
                return
        self.fail("Worker did not stop")

    def connect(self):
        self.w.secret.setText(MOCK)
        self.w.connect_btn.click()
        self.wait()
        self.assertEqual(self.w.provider, p.OPEN, self.w.status.text())

    def send(self, text):
        self.w.editor.setPlainText(text)
        self.w.submit.click()
        self.wait()

    def gen_calls(self):
        return [call for call in self.calls if len(call) == 6]

    def select_model(self, name):
        for index in range(self.w.models.count()):
            data = self.w.models.itemData(index)
            if isinstance(data, Model) and data.name == name:
                self.w.models.setCurrentIndex(index)
                return
        self.fail("Model not in selector: " + name)

    def test_auto_default_manual_override_and_capability_updates(self):
        self.connect()
        w = self.w
        self.assertEqual(w.models.currentText(), AUTO_LABEL)
        self.assertEqual({w.models.itemText(i) for i in range(w.models.count())},
                         {AUTO_LABEL, "mock-chat", "mock-other", "mock-text"})
        self.assertIn(AUTO_LABEL, w.capability.text())
        self.send("first")
        self.assertEqual(self.gen_calls()[-1][2], "mock-chat")
        self.assertEqual(w.last_diag.requested_budget, 8192)
        self.assertEqual(w.last_diag.budget, 8192)
        self.assertEqual(w.history[-1][1], "**answer**")
        self.select_model("mock-text")
        self.assertEqual(w.models.currentText(), "mock-text")
        self.assertEqual(w.capability.text(), "No images")
        self.send("manual")
        self.assertEqual(self.gen_calls()[-1][2], "mock-text")
        self.assertEqual(w.models.currentText(), "mock-text")
        self.w.models.setCurrentIndex(0)
        self.assertEqual(w.models.currentText(), AUTO_LABEL)
        self.assertEqual(w.models.currentData(), AUTO_LABEL)

    def test_failure_recommendation_preserves_work_and_requires_confirmation(self):
        self.connect()
        w = self.w
        failure = {"active": True}

        async def behavior(args):
            if failure["active"]:
                raise Problem("Model unavailable. Choose another model.", Status.MODEL_UNAVAILABLE)
            return "Recovered **answer**"

        self.behavior = behavior
        w.selected(image_pixmap(), None)
        original_image = w.image
        self.assertTrue(original_image)
        w.editor.setPlainText("keep this draft")
        calls_before = len(self.calls)
        w.submit.click()
        self.wait()
        self.assertEqual(w.state, Status.MODEL_UNAVAILABLE)
        self.assertEqual(self.gen_calls()[-1][2], "mock-chat")
        self.assertEqual(len(self.calls), calls_before + 1, "No automatic retry or switching")
        self.assertEqual(w.editor.toPlainText(), "keep this draft")
        self.assertEqual(w.image, original_image)
        self.assertFalse(w.history)
        self.assertTrue(w.suggest.isVisible())
        self.assertEqual(w.recommended, "mock-other")
        self.assertEqual(w.suggest_btn.text(), "Use mock-other")
        entry = self.prefs.model_health[p.OPEN]["mock-chat"]
        self.assertEqual(entry["failures"], 1)
        self.assertGreater(entry["cooldown_until"], time.time())

        w.suggest_btn.click()
        self.assertEqual(w.models.currentData().name, "mock-other")
        self.assertEqual(len(self.calls), calls_before + 1, "Confirming a model sends nothing")
        self.assertFalse(w.suggest.isVisible())
        self.assertEqual(w.editor.toPlainText(), "keep this draft")
        self.assertEqual(w.image, original_image)
        self.assertIn("No request was sent", w.status.text())

        failure["active"] = False
        w.submit.click()
        self.wait()
        self.assertEqual(w.state, Status.CONNECTED)
        self.assertEqual(self.gen_calls()[-1][2], "mock-other")
        self.assertEqual(w.history[0], ("user", "keep this draft"))
        self.assertIn("Recovered", w.history[-1][1])
        self.assertEqual(w.image, original_image)
        self.assertEqual(self.prefs.model_health[p.OPEN]["mock-other"]["successes"], 1)
        self.assertEqual(self.prefs.model_health[p.OPEN]["mock-other"]["consecutive_failures"], 0)
        self.assertFalse(w.suggest.isVisible())

    def test_empty_response_keeps_draft_and_attachment_and_grows_usage(self):
        self.connect()
        w = self.w

        async def behavior(args):
            if behavior.fail:
                raise Problem("The provider returned an empty response.", Status.EMPTY)
            return "Finally visible"

        behavior.fail = True
        self.behavior = behavior
        w.selected(image_pixmap(), None)
        original_image = w.image
        original_text = "question that should stay"
        before = len(self.calls)
        self.send(original_text)
        self.assertEqual(w.state, Status.EMPTY)
        self.assertEqual(len(self.calls), before + 1)
        self.assertEqual(w.editor.toPlainText(), original_text)
        self.assertEqual(w.image, original_image)
        self.assertTrue(w.attachment.isVisible())
        self.assertFalse(w.history)
        self.assertEqual(w.usage.failed_requests, 1)
        self.assertEqual(w.usage.successful_requests, 0)
        report = w.last_diag.report()
        self.assertIn("Outcome: Failed", report)
        self.assertIn("empty response", report)
        self.assertIn("Provider: OpenAI", report)
        self.assertIn("Model identifier: mock-chat", report)
        for sensitive in (MOCK, original_text, "base64", "data:image", "PNG"):
            self.assertNotIn(sensitive, report)
        self.assertEqual(self.prefs.model_health[p.OPEN]["mock-chat"]["failures"], 1)

        behavior.fail = False
        w.submit.click()
        self.wait()
        self.assertEqual(w.state, Status.CONNECTED)
        self.assertEqual(w.history[-1][1], "Finally visible")
        self.assertEqual(w.usage.successful_requests, 1)
        self.assertEqual(w.usage.failed_requests, 1)
        self.assertEqual(w.image, original_image)

    def test_settings_limit_usage_diagnostics_copy_and_persistence(self):
        self.connect()
        w = self.w
        self.send("first")
        self.assertEqual(w.usage.successful_requests, 1)
        dialog = Settings(w)
        self.assertEqual(dialog.limit.count(), len(RESPONSE_LIMITS))
        self.assertEqual(dialog.limit.currentData(), "Balanced")
        usage_text = dialog.usage_label.text()
        self.assertIn("Active AI provider: OpenAI", usage_text)
        self.assertIn("Active model: mock-chat", usage_text)
        self.assertIn("Successful requests: 1", usage_text)
        self.assertIn("Last response status: Unavailable", usage_text)
        diag_text = dialog.diag_view.toPlainText()
        self.assertIn("Provider: OpenAI", diag_text)
        self.assertIn("Model identifier: mock-chat", diag_text)
        self.assertIn("Configured output limit: 8192", diag_text)
        self.assertIn("Outcome: Answer received", diag_text)
        self.assertNotIn(MOCK, diag_text)
        self.assertNotIn("first", diag_text)
        with patch("upassist.settings.QApplication.clipboard") as clipboard:
            dialog.copy_diagnostics()
            clipboard.return_value.setText.assert_called_once_with(diag_text)
        self.assertEqual(dialog.message.text(), "Diagnostics copied.")
        dialog.dark.setChecked(True)
        dialog.limit.setCurrentIndex(dialog.limit.findData("Extended"))
        dialog.save()
        self.assertEqual(w.prefs.response_limit, "Extended")
        self.assertTrue(w.prefs.dark)
        saved = json.loads(self.prefs_path.read_text("utf-8"))
        self.assertEqual(saved["response_limit"], "Extended")
        self.assertTrue(saved["dark"])
        self.assertNotIn(MOCK, self.prefs_path.read_text("utf-8"))
        self.assertTrue(set(saved).issubset({"dark", "pin", "shortcuts", "saved_provider",
                                             "response_limit", "model_health"}))
        reloaded = Preferences(self.prefs_path)
        self.assertEqual(reloaded.response_limit, "Extended")
        self.assertTrue(reloaded.dark)
        w.apply_settings(save=False)
        self.send("second")
        self.assertEqual(w.last_diag.requested_budget, 32768)
        self.assertEqual(w.last_diag.budget, 16384)
        self.assertEqual(w.usage.successful_requests, 2)
        dialog.deleteLater()

    def test_stale_late_response_never_reaches_new_conversation(self):
        self.connect()
        w = self.w

        async def behavior(args):
            try:
                await asyncio.sleep(0.4)
                return "STALE ANSWER"
            except asyncio.CancelledError:
                return "STALE ANSWER"

        self.behavior = behavior
        w.editor.setPlainText("old question")
        w.submit.click()
        QTest.qWait(40)
        self.assertIsNotNone(w.job)
        w.new.click()
        self.wait()
        self.assertFalse(w.history)
        self.assertEqual(w.transcript.toPlainText(), "")
        self.assertEqual(w.editor.toPlainText(), "")
        self.assertIsNone(w.job)
        self.assertNotIn("STALE", w.status.text())
        self.assertEqual(w.state, Status.CONNECTED)

    def test_screenshot_lifecycle_diagnostics_and_removal(self):
        self.connect()
        w = self.w
        w.selected(image_pixmap(), None)
        self.assertTrue(w.image)
        with Image.open(io.BytesIO(w.image)) as picture:
            self.assertEqual(picture.format, "PNG")
            self.assertEqual(picture.size, (120, 80))
        self.send("explain this")
        sent = self.gen_calls()[-1]
        self.assertEqual(sent[-1], w.image)
        self.assertEqual(sent[4], "explain this")
        prefs_text = self.prefs_path.read_text("utf-8") if self.prefs_path.exists() else ""
        self.assertNotIn(base64.b64encode(w.image[:32]).decode(), prefs_text)
        report = w.last_diag.report()
        self.assertIn("Attachment count: 1", report)
        self.assertIn("Image dimensions: 120 x 80", report)
        self.assertIn(f"Image byte size: {len(w.image)}", report)
        self.assertNotIn(base64.b64encode(w.image[:24]).decode(), report)
        self.assertNotIn("explain this", report)
        self.assertEqual(w.last_diag.images, 1)

        w.detach()
        self.assertIsNone(w.image)
        self.assertFalse(w.attachment.isVisible())
        self.assertTrue(w.thumb.pixmap().isNull())
        self.assertEqual(len(w.history), 2)
        self.send("follow up without image")
        self.assertIsNone(self.gen_calls()[-1][-1])
        self.assertEqual(w.last_diag.images, 0)
        w.new.click()
        self.assertFalse(w.history)
        self.assertIsNone(w.image)

    def test_manual_text_only_model_blocks_image_without_switching(self):
        self.connect()
        w = self.w
        self.select_model("mock-text")
        w.selected(image_pixmap(), None)
        before = len(self.calls)
        self.send("describe")
        self.assertEqual(len(self.calls), before)
        self.assertIn("image-capable", w.status.text())
        self.assertEqual(w.models.currentText(), "mock-text")
        self.assertTrue(w.image)
        self.assertEqual(w.editor.toPlainText(), "describe")


class SingleInstanceTests(unittest.TestCase):
    def test_second_process_notifies_first_and_lock_releases(self):
        name = "UP Assist test " + uuid.uuid4().hex
        first = SingleInstance(name)
        whole = SingleInstance(name)
        self.addCleanup(first.close)
        self.addCleanup(whole.close)
        self.assertTrue(first.acquire())
        events = []
        first.activated.connect(lambda: events.append("shown"))
        code = (
            "import sys\n"
            "from PySide6.QtCore import QCoreApplication\n"
            "from upassist.instance import SingleInstance\n"
            "app = QCoreApplication([])\n"
            "instance = SingleInstance(sys.argv[1])\n"
            "started = instance.acquire()\n"
            "if started:\n"
            "    instance.close()\n"
            "    sys.exit(2)\n"
            "sys.exit(0)\n"
        )
        child = subprocess.Popen([sys.executable, "-c", code, name], cwd=Path.cwd())
        try:
            deadline = time.monotonic() + 8
            while child.poll() is None and time.monotonic() < deadline:
                QTest.qWait(25)
            if child.poll() is None:
                child.kill()
                self.fail("Second instance did not exit")
            self.assertEqual(child.returncode, 0)
            for _ in range(20):
                QTest.qWait(25)
                if events:
                    break
            self.assertEqual(events, ["shown"])
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)
        self.assertFalse(whole.acquire())
        first.close()
        self.assertFalse(first.lock.isLocked())
        whole.close()
        third = SingleInstance(name)
        self.addCleanup(third.close)
        self.assertTrue(third.acquire())
        third.close()


if __name__ == "__main__":
    unittest.main()
