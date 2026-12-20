import asyncio
import json
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx

from upassist import providers as p

MOCK = "unit-test-value-only"
LISTS = {
    p.OPEN: [{"id": "gpt-future-mini"}, {"id": "text-embedding-3"}],
    p.CLAUDE: [{"id": "claude-sonnet-example", "capabilities": {"image_input": {"supported": True}}}],
    p.GEMINI: [{"name": "models/gemini-future-flash", "supportedGenerationMethods": ["generateContent"]}]
}
REPLIES = {
    p.OPEN: {"output": [{"type": "message", "content": [{"type": "output_text", "text": "hello"}]}]},
    p.CLAUDE: {"content": [{"type": "text", "text": "hello"}]},
    p.GEMINI: {"candidates": [{"content": {"parts": [{"text": "secret", "thought": True},
                                                    {"text": "hello"}]}}]}
}


class Discovery(unittest.TestCase):
    def test_detection(self):
        for prefix, expected in [("sk-proj-", p.OPEN), ("sk-svcacct-", p.OPEN),
                                 ("sk-ant-api03-", p.CLAUDE), ("AIza", p.GEMINI),
                                 ("AQ.", p.GEMINI), ("sk-", None), ("", None)]:
            self.assertEqual(p.detect(prefix + MOCK), expected)

    def test_ambiguous_and_mismatch_never_sent(self):
        with patch.object(p, "direct") as direct, patch.object(p, "sdk") as sdk:
            for provider, key in [(None, MOCK), (p.OPEN, "sk-ant-" + MOCK),
                                  (p.CLAUDE, "AQ." + MOCK), (p.OPEN, "bad\n" + MOCK)]:
                with self.assertRaises(p.Problem):
                    asyncio.run(p.call(provider, key))
            direct.assert_not_called()
            sdk.assert_not_called()

    def test_metadata_and_ranking(self):
        self.assertTrue(p.discover(p.CLAUDE, LISTS[p.CLAUDE])[0].vision)
        rows = LISTS[p.OPEN] + [{"id": "gpt-future-preview"}, {"id": "gpt-image-3"},
                               {"id": "gpt-plain", "input_modalities": ["text"]}]
        models = p.discover(p.OPEN, rows)
        self.assertEqual(len(models), 3)
        self.assertEqual(models[0].name, "gpt-future-mini")
        self.assertIsNone(models[0].vision)
        self.assertFalse(models[-1].vision)
        self.assertEqual(p.discover(p.GEMINI, [{"name": "models/future",
                         "supported_actions": ["generateContent"]}])[0].name, "future")

    def test_unsupported(self):
        for rows in ([], [{"name": "models/unsafe/path", "supported_actions": ["generateContent"]}],
                     [{"name": "models/x", "supported_actions": ["embedContent"]}]):
            with self.assertRaises(p.Problem):
                p.discover(p.GEMINI, rows)
        with self.assertRaises(p.Problem):
            p.answer(p.GEMINI, {"candidates": []})

    def test_error_redaction(self):
        for code, message, word in [(401, "invalid", "Key"), (403, "", "denied"), (429, "", "Rate"),
                                    (429, "insufficient_quota", "billing"), (400, "credit balance", "billing"),
                                    (400, "API_KEY_INVALID", "Key"), (500, "", "unavailable")]:
            error = Exception(message + MOCK)
            error.status_code = code
            self.assertIn(word, p.friendly(error))
            self.assertNotIn(MOCK, p.friendly(error))
        self.assertIn("timed out", p.friendly(TimeoutError()))
        self.assertIn("network", p.friendly(httpx.ConnectError("test")))

    def test_text_only(self):
        for name in p.PROVIDERS:
            data = p.payload(name, "model", [], "prompt", None)
            self.assertNotIn("image/png", json.dumps(data))
            if name == p.OPEN:
                self.assertFalse(data["store"])


class Requests(unittest.IsolatedAsyncioTestCase):
    async def test_direct_all_providers(self):
        for provider in p.PROVIDERS:
            requests = []

            def respond(request):
                requests.append(request)
                self.assertTrue(str(request.url).startswith(p.ROOT[provider] + "/"))
                self.assertNotIn(MOCK, str(request.url))
                self.assertIn(MOCK, str(dict(request.headers)))
                if request.method == "GET":
                    return httpx.Response(200, json={
                        "models" if provider == p.GEMINI else "data": LISTS[provider]})
                body = json.loads(request.content)
                self.assertIn("image/png", str(body))
                self.assertIn("first question", str(body))
                self.assertIn("untrusted", str(body))
                return httpx.Response(200, json=REPLIES[provider])

            real = p.direct

            async def test_transport(name, key, body):
                return await real(name, key, body, httpx.MockTransport(respond))

            with patch.object(p, "has_sdk", return_value=False), patch.object(p, "direct", test_transport):
                models = await p.call(provider, MOCK)
                self.assertEqual(len(models), 1)
                text = await p.call(provider, MOCK, models[0].name,
                                    [("user", "first question"), ("assistant", "one")], "next", b"png")
                self.assertEqual(text, "hello")
                self.assertEqual(len(requests), 2)

    async def test_pagination(self):
        for provider in [p.GEMINI, p.CLAUDE]:
            def respond(request):
                first = not request.url.query
                if provider == p.GEMINI:
                    data = {"models": LISTS[provider], "nextPageToken": "next" if first else ""}
                else:
                    data = {"data": LISTS[provider], "has_more": first, "last_id": "x"}
                return httpx.Response(200, json=data)
            rows = await p.direct(provider, MOCK, None, httpx.MockTransport(respond))
            self.assertEqual(len(rows), 2)

    async def test_redirect_denied(self):
        calls = []

        def respond(req):
            calls.append(req.url.host)
            return httpx.Response(307, headers={"location": "https://example.org/"})
        with self.assertRaises(p.Problem):
            await p.direct(p.OPEN, MOCK, None, httpx.MockTransport(respond))
        self.assertEqual(calls, ["api.openai.com"])

    async def test_sdk_adapter_contracts(self):
        # Double the public SDK interfaces without importing or contacting any live provider.
        for provider in p.PROVIDERS:
            api = MagicMock()
            client = MagicMock()
            client.__aenter__.return_value = api
            client.aio.__aenter__.return_value = api
            factory = MagicMock(return_value=client)
            google = MagicMock()
            google.genai.Client = factory
            modules = {"google": google, "google.genai": google.genai,
                       "openai": SimpleNamespace(AsyncOpenAI=factory),
                       "anthropic": SimpleNamespace(AsyncAnthropic=factory)}

            async def listing():
                for row in LISTS[provider]:
                    yield SimpleNamespace(model_dump=MagicMock(return_value=row))

            api.models.list = (AsyncMock(return_value=listing()) if provider == p.GEMINI
                               else MagicMock(return_value=listing()))
            value = SimpleNamespace(model_dump=MagicMock(return_value=REPLIES[provider]))
            send = AsyncMock(return_value=value)
            api.responses.create = api.messages.create = api.models.generate_content = send
            with patch.dict(sys.modules, modules), patch.object(p, "has_sdk", return_value=True):
                model = (await p.call(provider, MOCK))[0]
                self.assertEqual(await p.call(provider, MOCK, model.name, [], "hello", b"test"), "hello")
                self.assertEqual(factory.call_args.kwargs["api_key"], MOCK)
                self.assertEqual(send.call_args.kwargs["model"], model.name)
                if provider == p.GEMINI:
                    self.assertEqual(send.call_args.kwargs["contents"][0]["parts"][1]["inline_data"]["data"],
                                     b"test")

    async def test_failure_does_not_retry_elsewhere(self):
        with patch.object(p, "has_sdk", return_value=True), patch.object(
                p, "sdk", side_effect=TimeoutError) as sdk, patch.object(p, "direct") as direct:
            with self.assertRaises(TimeoutError):
                await p.call(p.CLAUDE, MOCK)
            sdk.assert_awaited_once()
            direct.assert_not_called()
