"""Supplement contract doubles with real SDK serialization once packages are available."""
import json
import socket
import unittest
from unittest.mock import patch

import httpx

from upassist import providers as p
from test_providers import MOCK, LISTS, REPLIES


class Installed(unittest.IsolatedAsyncioTestCase):
    async def exercise(self, provider):
        hosts = []
        self.assertTrue(p.has_sdk(provider))

        async def intercept(client, request, *args, **kwargs):
            self.assertTrue(str(request.url).startswith(p.ROOT[provider] + "/"))
            hosts.append(request.url.host)
            if request.method == "GET":
                data = {"data": LISTS[provider], "has_more": False}
                if provider == p.GEMINI:
                    data = {"models": LISTS[provider]}
            else:
                self.assertIn("image/png", str(json.loads(request.content)))
                data = REPLIES[provider]
            return httpx.Response(200, json=data, request=request)

        with patch.object(socket.socket, "connect", side_effect=AssertionError("network forbidden")), \
             patch.object(socket, "getaddrinfo", side_effect=AssertionError("network forbidden")), \
             patch.object(httpx.AsyncClient, "send", intercept):
            model = (await p.call(provider, MOCK))[0]
            text = await p.call(provider, MOCK, model.name, [], "inspect", b"mock-image")
        self.assertEqual(text, "hello")
        self.assertEqual(len(hosts), 2)

    @unittest.skipUnless(p.has_sdk(p.OPEN), "OpenAI SDK absent")
    async def test_openai(self):
        await self.exercise(p.OPEN)

    @unittest.skipUnless(p.has_sdk(p.CLAUDE), "Anthropic SDK absent")
    async def test_claude(self):
        await self.exercise(p.CLAUDE)

    @unittest.skipUnless(p.has_sdk(p.GEMINI), "Google Gen AI SDK absent")
    async def test_gemini(self):
        await self.exercise(p.GEMINI)
