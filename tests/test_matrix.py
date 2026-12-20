"""Provider-by-provider UI regression matrix. No live credentials, screens or network."""
import asyncio
import json
import socket
import subprocess
import sys
import time
import unittest
import uuid
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import httpx
from PySide6.QtCore import QRect
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtWidgets import QApplication, QMessageBox

from upassist import providers as p
from upassist.model_selection import AUTO_LABEL
from upassist.providers import Status
from upassist.system import Preferences, Vault
from upassist.window import Window

app = QApplication.instance() or QApplication([])
KEY_PREFIX = {p.OPEN: "sk-proj-", p.CLAUDE: "sk-ant-api03-", p.GEMINI: "AQ."}
MODEL_PREFIX = {p.OPEN: "gpt-", p.CLAUDE: "claude-", p.GEMINI: "gemini-"}
URL = {p.OPEN: "https://api.openai.com/v1/", p.CLAUDE: "https://api.anthropic.com/v1/",
       p.GEMINI: "https://generativelanguage.googleapis.com/v1beta/"}


def mock_key(provider):
    return KEY_PREFIX[provider] + uuid.uuid4().hex


class MemoryVault:
    def __init__(self):
        self.data = {}
        self.reads = 0

    def read(self, provider):
        self.reads += 1
        return self.data.get(provider)

    def write(self, provider, key):
        self.data[provider] = key

    def remove(self, provider):
        self.data.pop(provider, None)


class SimulatedProvider:
    """Supply dynamic catalogs, record requests and exercise real response parsing."""
    def __init__(self, provider):
        self.provider = provider
        self.key = mock_key(provider)
        self.requests = []
        self.error = None
        self.refresh()

    def refresh(self):
        self.model = MODEL_PREFIX[self.provider] + uuid.uuid4().hex
        self.only_text = self.model + "-text"
        self.models = []
        for name, modes in [(self.model, ["TEXT", "IMAGE"]), (self.only_text, ["TEXT"])]:
            if self.provider == p.GEMINI:
                self.models.append(dict(name="models/" + name, supportedGenerationMethods=["generateContent"],
                                        inputModalities=modes))
            else:
                self.models.append(dict(id=name, input_modalities=modes))

    def reply(self):
        if self.provider == p.OPEN:
            return {"output": [{"type": "message", "content": [{"type": "output_text", "text": "**OK**"}]}]}
        if self.provider == p.CLAUDE:
            return {"content": [{"type": "text", "text": "**OK**"}]}
        return {"candidates": [{"content": {"parts": [{"text": "**OK**"}]}}]}

    async def handle(self, request):
        name = self.provider
        header = {p.OPEN: "authorization", p.CLAUDE: "x-api-key", p.GEMINI: "x-goog-api-key"}[name]
        expected = "Bearer " + self.key if name == p.OPEN else self.key
        assert request.headers.get(header) == expected
        assert self.key not in str(request.url)
        assert self.key.encode() not in request.content
        if request.method == "GET":
            assert str(request.url) == URL[name] + "models"
            self.requests.append(None)
            data = {"models" if name == p.GEMINI else "data": self.models}
        else:
            body = json.loads(request.content)
            endpoint = {p.OPEN: "responses", p.CLAUDE: "messages",
                        p.GEMINI: "models/" + self.model + ":generateContent"}[name]
            assert str(request.url) == URL[name] + endpoint
            if name != p.GEMINI:
                assert body["model"] == self.model
            self.requests.append(body)
            data = self.reply()
        if self.error == "wait":
            await asyncio.sleep(60)
        if self.error == "network":
            raise httpx.ConnectError(self.key)
        if self.error:
            code, message = self.error
            return httpx.Response(code, json={"error": {"message": message + " " + self.key}})
        return httpx.Response(200, json=data)

    def mock_sdk(self, stack):
        # Replace only SDK clients. The production SDK adapters construct all requests.
        client = MagicMock()
        api = client.__aenter__.return_value
        client.aio.__aenter__.return_value = api

        def factory(**kwargs):
            assert kwargs["api_key"] == self.key
            if self.provider == p.GEMINI:
                assert kwargs["http_options"]["base_url"] == URL[self.provider].split("/v1beta")[0]
            else:
                assert kwargs["base_url"].rstrip("/") + "/" == (
                    URL[p.OPEN] if self.provider == p.OPEN else "https://api.anthropic.com/")
            return client

        async def listing():
            self.requests.append(None)
            for item in self.models:
                yield SimpleNamespace(model_dump=lambda: item)

        async def google_list():
            return listing()

        async def generate(**body):
            assert body["model"] == self.model
            self.requests.append(body)
            if self.error == "wait":
                await asyncio.sleep(60)
            if self.error == "network":
                raise httpx.ConnectError(self.key)
            if self.error:
                error = Exception(self.error[1] + self.key)
                error.status_code = self.error[0]
                raise error
            return SimpleNamespace(model_dump=lambda **_: self.reply())

        api.models.list = google_list if self.provider == p.GEMINI else listing
        api.models.generate_content = api.responses.create = api.messages.create = generate
        google = SimpleNamespace(genai=SimpleNamespace(
            Client=factory, types=SimpleNamespace(HttpOptions=dict, HttpRetryOptions=dict)))
        stack.enter_context(patch.dict(sys.modules, {
            "openai": SimpleNamespace(AsyncOpenAI=factory),
            "anthropic": SimpleNamespace(AsyncAnthropic=factory),
            "google": google, "google.genai": google.genai}))


class Matrix(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        # Windows asyncio needs a loopback socket pair to start each worker.
        for target, method in ((socket, "getaddrinfo"), (httpx.AsyncHTTPTransport, "handle_async_request")):
            self.stack.enter_context(patch.object(target, method, side_effect=AssertionError("network disabled")))
        Path(".work").mkdir(exist_ok=True)
        self.path = Path(".work") / (uuid.uuid4().hex + ".json")
        self.addCleanup(self.path.unlink, missing_ok=True)
        self.vault = MemoryVault()
        self.services = {name: SimulatedProvider(name) for name in p.PROVIDERS}
        self.transport = self.stack.enter_context(patch.object(p, "has_sdk", return_value=False))
        direct = p.direct

        async def fake(name, key, body):
            return await direct(name, key, body, httpx.MockTransport(self.services[name].handle))

        self.stack.enter_context(patch.object(p, "direct", fake))
        self.dialog = self.stack.enter_context(patch.object(QMessageBox, "question", return_value=QMessageBox.No))
        self.open()

    def open(self):
        self.w = Window(Preferences(self.path), self.vault, p.call, MagicMock())
        self.w.show()
        app.processEvents()

    def close(self):
        self.w.close()
        self.wait()
        self.assertIsNone(self.w.session)
        self.assertIsNone(self.w.restored)
        self.w.deleteLater()
        app.processEvents()

    def tearDown(self):
        self.close()

    def wait(self):
        end = time.monotonic() + 8
        while self.w.job and time.monotonic() < end:
            app.processEvents()
            time.sleep(0.005)
        self.assertIsNone(self.w.job)
        app.processEvents()

    def connect(self, service, saved=False):
        w = self.w
        if w.pages.currentWidget() is w.chat:
            w.account.click()
        w.choice.setCurrentText(service.provider)
        if not saved:
            w.secret.setText("  " + service.key + "  ")
        w.connect_btn.click()
        self.assertEqual(w.state, Status.CONNECTING)
        self.wait()
        self.assertEqual(w.state, Status.CONNECTED, w.status.text())
        self.assertEqual(w.provider, service.provider)
        self.assertEqual(w.models.currentText(), AUTO_LABEL)
        self.assertEqual({w.models.itemText(i) for i in range(w.models.count())},
                         {AUTO_LABEL, service.model, service.only_text})
        self.assertNotIn(service.key, repr(w.session))
        self.assertNotIn(service.key, self.path.read_text("utf-8"))

    def send(self, prompt):
        self.w.editor.setPlainText(prompt)
        self.w.submit.click()
        self.wait()

    def attach(self, region=False):
        image = QPixmap(300, 180)
        image.fill(QColor("#63c5ad"))
        self.w.selected(image, QRect(50, 50, 45, 20) if region else None)
        self.assertTrue(self.w.image)

    def lifecycle(self, name, sdk):
        service = self.services[name]
        if sdk:
            service.mock_sdk(self.stack)
            self.transport.return_value = True
        w = self.w
        self.connect(service)
        self.assertEqual(self.vault.reads, 1)
        w.models.setCurrentIndex(2)
        self.assertEqual(w.models.currentText(), service.only_text)
        w.models.setCurrentIndex(0)
        self.send("first text")
        self.assertEqual(w.state, Status.CONNECTED)
        self.assertNotIn("image/png", str(service.requests[-1]))
        self.assertIn("OK", w.transcript.toPlainText())
        self.assertNotIn("**", w.transcript.toPlainText())
        for region in [False, True]:
            self.attach(region)
            self.send("image question")
            self.assertIn("image/png", str(service.requests[-1]))
            self.assertIn("first text", str(service.requests[-1]))
            self.assertEqual(w.state, Status.CONNECTED)
        self.send("follow up")
        self.assertIn("image question", str(service.requests[-1]))
        w.new.click()
        self.assertFalse(w.history)
        self.assertIsNone(w.image)
        self.send("fresh")
        self.assertNotIn("first text", str(service.requests[-1]))
        self.assertNotIn("image/png", str(service.requests[-1]))
        self.assertEqual(self.vault.reads, 1)
        service.error = "wait"
        w.editor.setPlainText("cancel me")
        old_count = len(service.requests)
        w.submit.click()
        for _ in range(300):
            if len(service.requests) > old_count:
                break
            time.sleep(.005)
        self.assertGreater(len(service.requests), old_count)
        w.submit.click()
        self.wait()
        self.assertEqual(w.editor.toPlainText(), "cancel me")
        self.assertEqual(len(w.history), 2)
        service.error = None
        service.refresh()
        service.key = mock_key(name)
        self.connect(service)
        self.assertTrue(self.vault.data[name] == service.key)
        self.send("replacement")
        self.assertEqual(w.state, Status.CONNECTED)
        self.close()
        count = len(service.requests)
        self.open()
        self.assertEqual(len(service.requests), count)
        self.assertEqual(self.w.state, Status.DISCONNECTED)
        self.assertEqual(self.w.choice.currentText(), name)
        self.assertTrue(self.w.restored)
        self.connect(service, saved=True)
        self.send("after restart")
        self.assertEqual(self.w.state, Status.CONNECTED)
        self.assertEqual(self.vault.reads, 3)
        self.w.account.click()
        self.w.disconnect_btn.click()
        self.assertIsNone(self.w.session)
        self.assertEqual(self.w.state, Status.DISCONNECTED)
        self.assertIn(name, self.vault.data)
        self.connect(service, saved=True)
        self.w.account.click()
        self.dialog.return_value = QMessageBox.Yes
        self.w.remove.click()
        self.assertNotIn(name, self.vault.data)
        self.assertIsNone(self.w.session)

    def test_independent_provider_switching(self):
        for name in (*p.PROVIDERS, *reversed(p.PROVIDERS)):
            service = self.services[name]
            self.connect(service, saved=name in self.vault.data)
            self.assertFalse(self.w.history)
            self.assertIsNone(self.w.image)
            self.attach()
            self.send("send")
            self.assertEqual(self.w.state, Status.CONNECTED)
        self.assertEqual(len(self.vault.data), len(p.PROVIDERS))

    def errors(self, name, sdk):
        service = self.services[name]
        if sdk:
            service.mock_sdk(self.stack)
            self.transport.return_value = True
        self.connect(service)
        w = self.w
        self.attach(True)
        original = w.image
        for error, state in [
            ((402, "insufficient credits"), Status.BILLING),
            ((429, "insufficient_quota"), Status.BILLING),
            ((403, "permission denied"), Status.DENIED),
            ((404, "model_not_found"), Status.DENIED),
            ((429, "too many requests"), Status.RATE),
            ("network", Status.NETWORK),
            ((503, "service unavailable"), Status.UNAVAILABLE),
            ((401, "invalid_api_key"), Status.INVALID),
            ((400, "API_KEY_EXPIRED"), Status.INVALID),
            ((403, "key has been revoked"), Status.INVALID),
        ]:
            with self.subTest(error=error):
                service.error = error
                self.send("keep this")
                self.assertEqual(w.state, state)
                self.assertNotIn(service.key, w.status.text())
                self.assertEqual(w.editor.toPlainText(), "keep this")
                self.assertEqual(w.image, original)
                self.assertFalse(w.history)
                if state == Status.INVALID:
                    self.assertIsNone(w.session)
                    service.error = None
                    service.key = mock_key(name)
                    self.connect(service)
                    self.assertEqual(w.editor.toPlainText(), "keep this")
                    self.assertEqual(w.image, original)
        self.send("retry")
        self.assertEqual(w.state, Status.CONNECTED)

    def test_missing_credential_recovery(self):
        for service in self.services.values():
            self.connect(service)
            self.close()
            self.vault.data.clear()
            self.open()
            self.assertEqual(self.w.state, Status.STORAGE)
            self.assertFalse(self.w.session)
            self.w.connect_btn.click()
            self.assertEqual(self.w.state, Status.STORAGE)
            self.connect(service)

    def test_discovery_auth_failure(self):
        for service in self.services.values():
            service.error = (401, "invalid")
            self.w.secret.setText(service.key)
            self.w.connect_btn.click()
            self.wait()
            self.assertEqual(self.w.state, Status.INVALID)
            self.assertIsNone(self.w.session)
            self.assertFalse(self.vault.data)
            self.assertNotIn(service.key, self.w.status.text())

    def test_readback_failure_requires_consent(self):
        for service in self.services.values():
            self.dialog.return_value = QMessageBox.No
            with patch.object(self.vault, "read", return_value="mismatch"):
                self.w.choice.setCurrentText(service.provider)
                self.w.secret.setText(service.key)
                self.w.connect_btn.click()
                self.wait()
                self.assertEqual(self.w.state, Status.STORAGE)
                self.assertIsNone(self.w.session)
            self.dialog.return_value = QMessageBox.Yes
            with patch.object(self.vault, "read", side_effect=ModuleNotFoundError("win32timezone")):
                self.w.secret.setText(service.key)
                self.w.connect_btn.click()
                self.wait()
                self.assertEqual(self.w.state, Status.TEMPORARY)
                self.send("temporary")
                self.assertEqual(self.w.history[-1][1], "**OK**")
                self.assertEqual(self.w.state, Status.TEMPORARY)
            self.w.account.click()
            self.w.disconnect_btn.click()

    def test_write_failure_session_only(self):
        self.dialog.return_value = QMessageBox.Yes
        with patch.object(self.vault, "write", side_effect=OSError):
            self.w.secret.setText(self.services[p.OPEN].key)
            self.w.connect_btn.click()
            self.wait()
            self.assertEqual(self.w.state, Status.TEMPORARY)
            self.assertFalse(self.vault.data)
            self.send("temporary")
            self.assertEqual(self.w.state, Status.TEMPORARY)

    def test_future_and_ambiguous_keys(self):
        for name in p.PROVIDERS:
            key = "new.version." + uuid.uuid4().hex
            self.assertIsNone(p.detect(key))
            self.services[name].key = key
            self.connect(self.services[name])
        for source in p.PROVIDERS:
            for target in p.PROVIDERS:
                if target != source:
                    with self.assertRaises(p.Problem):
                        p.validate(target, mock_key(source))

    def test_explicit_capabilities(self):
        for name in p.PROVIDERS:
            service = self.services[name]
            for output in ["audio", "image"]:
                unsupported = dict(service.models[0], output_modalities=[output])
                with self.assertRaises(p.Problem):
                    p.discover(name, [unsupported])
            row = dict(service.models[0], input_modalities=["image"])
            with self.assertRaises(p.Problem):
                p.discover(name, [row])
            for key in ("input_modalities", "inputModalities"):
                row.pop(key, None)
            unknown = p.discover(name, [row])[0]
            self.assertIsNone(unknown.vision)
            self.assertIsNone(unknown.text)

    @unittest.skipUnless(sys.platform == "win32", "Windows only")
    def test_native_vault_across_processes(self):
        service = "UP Assist process test " + uuid.uuid4().hex
        vault = Vault(service)
        for name in p.PROVIDERS:
            self.assertIsNone(vault.read(name))
            self.addCleanup(vault.remove, name)
            vault.write(name, mock_key(name))
        # Only the random namespace is passed on the command line.
        code = ("from upassist.system import Vault, PROVIDERS; import sys; "
                "from upassist.providers import detect; v=Vault(sys.argv[1]); "
                "sys.exit(0 if all(detect(v.read(n)) == n for n in PROVIDERS) else 1)")
        subprocess.run([sys.executable, "-c", code, service], check=True, timeout=20)


def matrix_case(method, provider, sdk):
    def case(self):
        method(self, provider, sdk)
    return case


for label, provider in [("openai", p.OPEN), ("claude", p.CLAUDE), ("gemini", p.GEMINI)]:
    for transport in ("direct", "mock_sdk"):
        for scenario in (Matrix.lifecycle, Matrix.errors):
            setattr(Matrix, f"test_{label}_{transport}_{scenario.__name__}",
                    matrix_case(scenario, provider, transport == "mock_sdk"))
