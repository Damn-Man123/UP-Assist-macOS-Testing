"""Local v1.3 contracts. No network, real accounts or screen capture."""
import asyncio
from dataclasses import replace
import json
from pathlib import Path
import time
import unittest
from unittest.mock import MagicMock, patch
from uuid import uuid4

import httpx
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from upassist import adapters, providers as p
from upassist.catalog import (BEST, FAST, FREE, LOW, MODES, TTL, Model, catalog,
                              metadata, rates)
from upassist.connections import Models
from upassist.history import Archive
from upassist.registry import (CHAT, CUSTOM, GEN, GO, LM, LOCAL, MSG, NATIVE, OLLAMA,
                               QWEN, REGISTRY, RESP, ROUTER, ZEN, Profile, endpoint,
                               identifier, load_profiles)
from upassist.responses import Diagnostics, request_scope
from upassist.routing import alternatives, execute, rank, within_budget
from upassist.status import Problem, Status
from upassist.system import DEFAULTS, Preferences, Session
from upassist.window import Window

app = QApplication.instance() or QApplication([])
TOKEN = "test-" + uuid4().hex
ID = "example-chat"
SAMPLE = b"synthetic"
ROOTS = {
    ROUTER: "https://openrouter.ai/api/v1",
    "DeepSeek": "https://api.deepseek.com",
    "Groq": "https://api.groq.com/openai/v1",
    "Mistral AI": "https://api.mistral.ai/v1",
    "xAI Grok": "https://api.grok.com/v1",
    "Together AI": "https://api.together.ai/v1",
    "Fireworks AI": "https://api.fireworks.ai/inference/v1",
    "Cerebras": "https://api.cerebras.ai/v1",
    "NVIDIA NIM": "https://integrate.api.nvidia.com/v1",
    QWEN: "https://example.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1",
    "Moonshot AI Kimi": "https://api.moonshot.ai/v1",
    "Zhipu AI / Z.ai": "https://api.z.ai/api/paas/v4",
    LM: "http://127.0.0.1:1234/v1",
    OLLAMA: "http://127.0.0.1:11434/api",
    CUSTOM: "https://example.invalid/v1",
}


def console_row(service, protocol=CHAT, name=ID):
    return dict(id=name, type="chat", modalities=dict(input=["text", "image/png"], output=["text"]),
                limit=dict(context=64000, input=32000, output=2048),
                cost=dict(text=dict(input=dict(price=1), output=dict(price=3))),
                capabilities=dict(reasoning=dict(supported=True, effort=["high"])),
                api={protocol: dict(base_url=REGISTRY[service].root + NATIVE[protocol])})


def event_stream(proto, parts=("A", " B"), stop=True):
    if proto == CHAT:
        rows = [dict(choices=[dict(delta=dict(content=s, reasoning_content="hidden"))]) for s in parts]
        final = dict(choices=[dict(finish_reason="stop")])
    if proto == RESP:
        rows = [dict(type="response.output_text.delta", delta=s) for s in parts]
        final = dict(type="response.completed", response=dict(status="completed"))
    if proto == MSG:
        rows = [dict(type="content_block_delta", delta=dict(type="text_delta", text=s)) for s in parts]
        final = dict(type="message_delta", delta=dict(stop_reason="end_turn"))
    if proto == GEN:
        rows = [dict(candidates=[dict(content=dict(parts=[dict(thought=True, text="hidden"), dict(text=s)]))])
                for s in parts]
        final = dict(candidates=[dict(finishReason="STOP")])
    if proto == LOCAL:
        rows = [dict(message=dict(content=s)) for s in parts]
        final = dict(done=True)
    if stop:
        rows.append(final)
    local = proto == LOCAL
    return httpx.Response(200, headers={"content-type": "application/x-ndjson" if local else "text/event-stream"},
                          content="".join(("" if local else "data: ") + json.dumps(r) + "\n\n" for r in rows))


class Contracts(unittest.IsolatedAsyncioTestCase):
    def test_registry_coverage(self):
        self.assertEqual(set(REGISTRY), {*ROOTS, *p.PROVIDERS, ZEN, GO})

    async def check_provider(self, service):
        root = ROOTS[service]
        profile = Profile(service, "Test", root) if service in (CUSTOM, QWEN) else Profile(service)
        manual = service in (QWEN, "Fireworks AI", "Zhipu AI / Z.ai")
        key = "" if service in (OLLAMA, LM) else TOKEN
        proto = {OLLAMA: LOCAL, "xAI Grok": RESP}.get(service, CHAT)
        visited = []

        def mock(req):
            visited.append(req.method)
            self.assertEqual(req.headers.get("Authorization"), "Bearer " + key if key else None)
            self.assertNotIn(TOKEN, str(req.url) + str(req.content))
            if req.method == "GET":
                if service == LM and str(req.url) == "http://127.0.0.1:1234/api/v1/models":
                    return httpx.Response(404)
                path = {OLLAMA: "/tags", "xAI Grok": "/language-models"}.get(service, "/models")
                self.assertEqual(str(req.url), root + path)
                if service == OLLAMA:
                    return httpx.Response(200, json={"models": [{"model": ID}]})
                data = [dict(id=ID, input_modalities=["text", "image"])]
                if service == "Together AI":
                    return httpx.Response(200, json=data)
                return httpx.Response(200, json={("models" if service == "xAI Grok" else "data"): data})
            body = json.loads(req.content)
            if str(req.url) == root + "/show":
                return httpx.Response(200, json=dict(capabilities=["completion", "vision"]))
            self.assertEqual(str(req.url), root + {RESP: "/responses", LOCAL: "/chat"}.get(proto, "/chat/completions"))
            self.assertEqual(body["model"], ID)
            self.assertIn("c3ludGhldGlj", str(body))
            self.assertIn("question", str(body))
            self.assertIn("previous", str(body))
            self.assertTrue(body["stream"])
            return event_stream(proto)

        opts = dict(profile=profile, manual=ID if manual else "")
        diag = Diagnostics(profile.identity)
        with request_scope(diag, opts):
            transport = httpx.MockTransport(mock)
            entries = await adapters.invoke(profile, key, None, [], "", None, 0, transport)
            self.assertEqual(bool(visited), not manual)
            self.assertEqual(entries[0].name, ID)
            self.assertFalse(entries[0].verified)
            opts["entry"] = entries[0]
            answer = await adapters.invoke(profile, key, ID, [("user", "previous")],
                                            "question", SAMPLE, 512, transport)
            self.assertEqual(answer, "A B")
            self.assertTrue(opts["streamed"])
            self.assertNotIn("question", diag.report())

    async def test_opencode_native_routes(self):
        for service, slug in [(ZEN, "opencode"), (GO, "opencode-go")]:
            for proto, suffix in [(CHAT, "/openai/v1/chat/completions"), (RESP, "/openai/v1/responses"),
                                  (MSG, "/anthropic/v1/messages"), (GEN, "/google/v1beta/models/" + ID +
                                                                     ":streamGenerateContent?alt=sse")]:
                with self.subTest(service=service, protocol=proto):
                    def mock(req):
                        self.assertEqual(req.headers["Authorization"], "Bearer " + TOKEN)
                        if req.method == "GET":
                            self.assertEqual(str(req.url), "https://opencode.ai/console/api/v1/models")
                            return httpx.Response(200, json={slug: {"models": {ID: console_row(service, proto)}}})
                        self.assertEqual(str(req.url), REGISTRY[service].root + suffix)
                        if service == GO:
                            self.assertEqual(req.headers["x-opencode-session"], "same-session")
                            self.assertTrue(req.headers["user-agent"].startswith("UP-Assist/"))
                        self.assertIn("image/png", str(req.content))
                        self.assertIn("2048", str(req.content))
                        return event_stream(proto)

                    options = dict(profile=Profile(service), coding=True, conversation="same-session")
                    with patch.object(httpx.AsyncHTTPTransport, "handle_async_request",
                                      new=httpx.MockTransport(mock).handle_async_request), \
                            request_scope(Diagnostics(service), options):
                        entry = (await p.call(service, TOKEN))[0]
                        self.assertEqual(entry.effort, ("high",))
                        self.assertTrue(entry.vision)
                        self.assertEqual(entry.context_limit, 64000)
                        options.update(entry=entry, advertised=entry.output_limit)
                        self.assertEqual(await p.call(service, TOKEN, ID, [], "test", SAMPLE), "A B")

    def test_opencode_protocol_allowlist(self):
        row = console_row(ZEN)
        row["api"][CHAT]["base_url"] = "https://example.invalid"
        self.assertFalse(metadata(ZEN, row).usable)
        self.assertFalse(metadata(GO, console_row(ZEN)).usable)
        with self.assertRaises(Problem):
            catalog(ZEN, [], manual=ID)

    def test_opencode_free_models_restricted(self):
        row = console_row(ZEN)
        row["cost"]["text"] = dict(input=dict(price=0), output=dict(price=0))
        self.assertEqual(metadata(ZEN, row).state, "Restricted")
        row.pop("cost")
        self.assertFalse(metadata(ZEN, row).usable)
        self.assertIsNone(metadata(GO, console_row(GO)).prices)

    async def test_go_no_subscription(self):
        transport = httpx.MockTransport(lambda r: httpx.Response(200, json={"opencode": {}}))
        with self.assertRaises(Problem) as caught:
            await adapters.invoke(Profile(GO), TOKEN, None, [], "", None, 0, transport)
        self.assertEqual(caught.exception.category, Status.SUBSCRIPTION)

    def test_go_requires_coding_confirmation(self):
        with self.assertRaises(Problem):
            adapters.request(Profile(GO), ID, [], "", None, 10, True, dict(entry=metadata(GO, console_row(GO))))

    async def test_local_offline(self):
        native = dict(key="demo/example", type="llm", max_context_length=16000,
                      capabilities=dict(vision=True, reasoning=dict(allowed_options=["on","off"])))
        transport = httpx.MockTransport(lambda r: httpx.Response(200, json={"models": [native]}))
        entry = (await adapters.invoke(Profile(LM), "", None, [], "", None, 0, transport))[0]
        self.assertEqual((entry.name, entry.vision, entry.effort), ("demo/example", True, ("on","off")))
        def offline(req):
            raise httpx.ConnectError(TOKEN)
        for provider in (OLLAMA, LM):
            with self.assertRaises(Problem) as c:
                await adapters.invoke(Profile(provider), "", None, [], "", None, 0, httpx.MockTransport(offline))
            self.assertEqual(c.exception.category, Status.LOCAL)
            self.assertNotIn(TOKEN, str(c.exception))

    async def test_no_ollama_cloud(self):
        self.assertIsNone(metadata(OLLAMA, dict(name="mock:cloud")))
        calls = []
        def mock(req):
            calls.append(str(req.url))
            return httpx.Response(200, json=dict(remote_host="remote"))
        with self.assertRaises(Problem):
            await adapters.invoke(Profile(OLLAMA), "", ID, [], "private", SAMPLE, 10, httpx.MockTransport(mock))
        self.assertEqual(calls, [ROOTS[OLLAMA]+"/show"])

    async def test_no_redirect(self):
        calls = []
        def mock(req):
            calls.append(str(req.url))
            return httpx.Response(307, headers={"location": "https://example.invalid"})
        with self.assertRaises(Problem) as c:
            await adapters.invoke(Profile(ROUTER), TOKEN, None, [], "", None, 0, httpx.MockTransport(mock))
        self.assertEqual(c.exception.category, Status.ENDPOINT)
        self.assertEqual(len(calls), 1)

    async def test_stream_interruption(self):
        for proto in (CHAT, RESP, GEN, MSG, LOCAL):
            options, diag = dict(progress=MagicMock()), Diagnostics("test")
            with request_scope(diag, options):
                out = await adapters.streamed(event_stream(proto, stop=False), proto, TOKEN, options)
            self.assertEqual(out.text, "A B")
            self.assertTrue(diag.continuable)
            self.assertTrue(options["received"])
            self.assertFalse(options["streamed"])

    async def test_split_credential(self):
        seen = []
        opts = dict(progress=seen.append)
        with request_scope(Diagnostics(ROUTER), opts):
            answer = await adapters.invoke(Profile(ROUTER), TOKEN, ID, [], "", None, 15,
                httpx.MockTransport(lambda r: event_stream(CHAT, [TOKEN[:9], TOKEN[9:]])))
        self.assertNotIn(TOKEN, answer)
        self.assertNotIn(TOKEN[:9], "".join(seen))

    async def test_nonstream(self):
        with request_scope(Diagnostics(ROUTER), {"stream": False}):
            def mock(req):
                self.assertFalse(json.loads(req.content)["stream"])
                return httpx.Response(200, json=dict(choices=[dict(message=dict(content="hello"), finish_reason="stop")]))
            answer = await adapters.invoke(Profile(ROUTER), TOKEN, ID, [], "", None, 5, httpx.MockTransport(mock))
            self.assertEqual(answer, "hello")


def contract(service):
    async def test(self):
        await self.check_provider(service)
    return test


for number, name in enumerate(ROOTS):
    setattr(Contracts, "test_provider_" + str(number) + "_" + name.split()[0], contract(name))


class Policy(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.free = Model("zero", True, True, prices=(0, 0))
        self.paid = Model("paid", False, True, prices=(3, 6), reasoning=True)
        self.unknown = Model("unknown-free", None)

    def test_url_rules(self):
        for url in ("http://remote.invalid", "https://a@b", "https://key:pass@b", "https://x?secret",
                    "https://x#secret", "https://x/%2f", "ftp://localhost", "http://127.0.0.1.evil",
                    "https://x:65536", "https://x\\@other", "https://a/../b", "http://[::2]"):
            with self.subTest(url=url), self.assertRaises(Problem):
                endpoint(url)
        for host in ("localhost", "127.0.0.1", "[::1]"):
            self.assertTrue(endpoint("http://" + host + ":8080/v1")[1])
        self.assertFalse(endpoint("https://example.invalid/")[1])

    def test_ids(self):
        self.assertTrue(identifier("accounts/demo/models/a:b"))
        for value in ("../test", "oc_sk_example", "gsk_example", "bad\nname", "x?query"):
            self.assertFalse(identifier(value))

    def test_profile_isolation(self):
        a = Profile(CUSTOM, "First", ROOTS[CUSTOM])
        b = replace(a, url="https://second.invalid/v1")
        c = replace(a, name="Second")
        self.assertEqual(len({a.identity,b.identity,c.identity}), 3)
        self.assertFalse(load_profiles({a.identity: vars(b)}))
        with self.assertRaises(Problem):
            Profile(LM,"Alias","https://remote.invalid").identity

    def test_restricted_deprecated(self):
        for attr, state in [("accessible","Restricted"), ("deprecated","Deprecated")]:
            entry = metadata(ROUTER, {"id": ID, attr: attr == "deprecated"})
            self.assertEqual(entry.state, state)
            self.assertFalse(entry.usable)

    def test_mode_ranking_and_vision(self):
        models = [self.unknown, self.paid, self.free]
        health = {"p": {"paid": {"latency": 1}, "zero": {"latency": 4}}}
        for mode, result in [(FREE, "zero"), (LOW, "zero"), (FAST, "paid"), (BEST, "paid")]:
            self.assertEqual(rank("p", models, health, mode, None, False, 1, 12, 100)[0].name, result)
        self.assertNotIn(self.paid, rank("p", models, {}, BEST, None, True, 1, 12, 60))
        self.assertFalse(rank("p", [replace(self.free,context_limit=16)], {}, FREE, None, False, 0, 9, 10))

    def test_pricing_strict(self):
        self.assertFalse(within_budget(self.unknown, FREE, None))
        self.assertFalse(within_budget(self.paid, BEST, 5))
        for rate in ("-1", False, "NaN", "Infinity", None, "1e-9999999"):
            self.assertIsNone(rates(rate, 0))
        row = dict(id=ID, pricing=dict(prompt="0",completion="0",request="0",image="0"))
        row["architecture"] = dict(input_modalities=["text", "image"], output_modalities=["text"])
        entry = metadata(ROUTER, row)
        self.assertTrue(entry.text and entry.vision)
        self.assertTrue(entry.free)
        row["pricing"]["request"] = "0.02"
        self.assertFalse(metadata(ROUTER, row).free)
        body = adapters.request(Profile(ROUTER), ID, [], "t", None, 8, True, dict(entry=entry))[2]
        self.assertEqual(body["provider"]["max_price"]["completion"], 0)
        self.assertFalse(body["provider"]["allow_fallbacks"])

    def test_no_paid_fallback(self):
        self.assertFalse(alternatives(self.free, [self.paid, self.unknown], {}, False, 2))
        self.assertFalse(alternatives(self.free, [replace(self.free, name="text", vision=False)], {}, True, 2))
        self.assertFalse(alternatives(self.paid, [self.free], {}, True, 0))

    async def test_bounded_recovery(self):
        args = (ROUTER, TOKEN, "first", [], "original", SAMPLE)
        calls = []
        diag = Diagnostics(ROUTER)
        async def rejected(*request):
            calls.append(request)
            diag.http_status = 404
            raise Problem("Absent", Status.MODEL_UNAVAILABLE)
        with request_scope(diag, dict(alternatives=[self.free, replace(self.free,name="other"), self.free])):
            with self.assertRaises(Problem):
                await execute(rejected, args)
        self.assertEqual([c[2] for c in calls], ["first","zero","other"])
        self.assertTrue(all(c[:2] == args[:2] and c[3:] == args[3:] for c in calls))

    async def test_no_ambiguous_replay(self):
        for category in (Status.AUTH, Status.INVALID, Status.NETWORK, Status.TIMEOUT, Status.QUOTA,
                         Status.QUOTA_EXHAUSTED, Status.BILLING, Status.EMPTY, Status.MODEL_UNAVAILABLE):
            calls = []
            async def fail(*args):
                calls.append(args)
                raise Problem("Failed", category)
            with request_scope(Diagnostics(ROUTER, http_status=404),
                               dict(alternatives=[self.free], received=category == Status.MODEL_UNAVAILABLE)):
                with self.assertRaises(Problem):
                    await execute(fail, (ROUTER, TOKEN, ID))
            self.assertEqual(len(calls), 1)

    def test_diagnostics(self):
        for status, detail, category in [(401,"key",Status.INVALID), (403,"subscription",Status.SUBSCRIPTION),
                                         (429,"quota exceeded",Status.QUOTA_EXHAUSTED),
                                         (429,"rate limit",Status.RATE), (410,"",Status.MODEL_UNAVAILABLE)]:
            issue = p._response_error(status,detail+" "+TOKEN,httpx.Response(status,headers={"Retry-After":"20"}))
            self.assertEqual(issue.category, category)
            if status == 429:
                self.assertEqual(issue.retry_after, 20)
            self.assertNotIn(TOKEN,str(issue))

    def test_platform_gates(self):
        self.assertIn("workflow_dispatch:",Path(".github/workflows/build-macos.yml").read_text("utf8"))
        self.assertIn("MACOSX_DEPLOYMENT_TARGET=14.4",Path("build-macos.sh").read_text("utf8"))
        for mod in ("catalog", "connections", "adapters", "registry", "routing"):
            self.assertIn("!/upassist/"+mod+".py",Path(".gitignore").read_text("utf8"))


class Profiles(unittest.TestCase):
    def setUp(self):
        work = Path(".work")
        work.mkdir(exist_ok=True)
        self.path = work / ("test-" + uuid4().hex + ".json")
        for path in (self.path, self.path.with_suffix(".chats.json"), self.path.with_suffix(".chats.recovery")):
            self.addCleanup(path.unlink, missing_ok=True)

    def test_migration_without_implicit_write(self):
        old = dict(saved_provider=p.OPEN, pin=True, keep_history=True, response_limit="Advanced",
                   shortcuts=DEFAULTS[:4], dark=True)
        self.path.write_text(json.dumps(old), encoding="utf8")
        prefs = Preferences(self.path)
        self.assertEqual(json.loads(self.path.read_bytes()), old)
        self.assertEqual(prefs.keys[:4], DEFAULTS[:4])
        archive = Archive(prefs)
        archive.append(p.OPEN, "mock", "saved", "answer", "")
        prefs.save()
        loaded = Preferences(self.path)
        self.assertEqual(loaded.saved_provider, p.OPEN)
        self.assertEqual(loaded.response_limit,"Advanced")
        self.assertTrue(loaded.pin and loaded.dark and loaded.keep_history)
        self.assertEqual(Archive(loaded).records, archive.records)

    def test_profiles_roundtrip(self):
        prefs = Preferences(self.path)
        profile = Profile(CUSTOM, "Test", ROOTS[CUSTOM])
        prefs.profiles[profile.identity] = profile
        prefs.saved_provider = profile.identity
        prefs.strategy, prefs.budget, prefs.fallback = FAST, 0.05, 2
        prefs.preferred[profile.identity] = "org/model"
        prefs.keep_history = True
        prefs.save()
        Archive(prefs).append(profile.identity, ID, "test " + TOKEN, TOKEN, TOKEN)
        loaded = Preferences(self.path)
        self.assertEqual(loaded.profiles, prefs.profiles)
        self.assertEqual(loaded.preferred, prefs.preferred)
        self.assertEqual(loaded.saved_provider, profile.identity)
        self.assertEqual((loaded.strategy, loaded.budget, loaded.fallback), (FAST, 0.05, 2))
        self.assertNotIn(TOKEN,self.path.read_text())
        self.assertNotIn(TOKEN,str(Archive(loaded).records))

    def desktop(self):
        self.requests = []
        async def fake(*args):
            self.requests.append(args)
            if len(args) == 2:
                return [Model(ID, True, True), Model("example-text", False, True)]
            return "ok"
        self.vault = MagicMock()
        self.keys = {}
        self.vault.read.side_effect = self.keys.get
        self.vault.write.side_effect = self.keys.__setitem__
        self.vault.remove.side_effect = self.keys.pop
        self.w = Window(Preferences(self.path), self.vault, fake, MagicMock())
        self.addCleanup(self.w.close)
        self.w.show()
        QTest.qWait(20)
        return self.w

    def wait(self):
        for _ in range(800):
            app.processEvents()
            time.sleep(.01)
            if self.w.job is None:
                return
        self.fail("Background request timeout")

    def test_local_no_key_and_refresh(self):
        w = self.desktop()
        self.assertFalse(self.requests)
        w.choice.setCurrentText(OLLAMA)
        w.connect_btn.click()
        self.wait()
        self.assertEqual(w.provider, OLLAMA)
        self.vault.write.assert_not_called()
        w.editor.setPlainText("first")
        w.send()
        self.wait()
        self.assertTrue(w.catalog[0].verified)
        history = w.history.copy()
        w.editor.setPlainText("draft")
        w.catalog_time -= TTL+1
        w.send()
        self.assertIn("expired", w.status.text())
        w.refresh_models()
        self.wait()
        self.assertEqual(w.history, history)
        self.assertFalse(w.catalog[0].verified)
        self.assertEqual(w.editor.toPlainText(), "draft")
        self.assertEqual(len(self.requests),3)

    def test_manual_selection_and_filter(self):
        w = self.desktop()
        w.choice.setCurrentText(LM)
        w.connect_btn.click()
        self.wait()
        dialog = Models(w)
        dialog.filter.setCurrentIndex(2)
        self.assertEqual(dialog.list.count(), 1)
        dialog.choose()
        self.assertEqual(Preferences(self.path).preferred[LM], "example-text")
        w.models.setCurrentIndex(0)
        self.assertNotIn(LM, Preferences(self.path).preferred)

    def test_test_connection_never_saves(self):
        w = self.desktop()
        w.choice.setCurrentText(ZEN)
        w.secret.setText(TOKEN)
        w.test_btn.click()
        self.wait()
        self.assertIsNone(w.session)
        self.assertFalse(w.secret.text())
        self.assertFalse(self.keys)
        self.assertEqual(self.requests, [(ZEN, TOKEN)])

    def test_named_profiles_do_not_share_token_or_chat(self):
        w = self.desktop()
        for n in ("one", "two"):
            w.connect_page()
            w.choice.setCurrentText(CUSTOM)
            w.profile_name.setText(n)
            w.endpoint.setText("https://" + n + ".invalid/v1")
            w.secret.setText(TOKEN + n)
            w.connect_btn.click()
            self.wait()
            self.assertFalse(w.history)
            self.assertEqual(w.profile().name, n)
            w.editor.setPlainText("ask")
            w.send()
            self.wait()
        self.assertEqual(len(self.keys), 2)
        self.assertNotIn(TOKEN, self.path.read_text())
        w.archive.active = w.archive.records[-1]
        w.editor.setPlainText("do not cross")
        w.send()
        self.assertEqual(len(self.requests), 4)
        self.assertIn("original provider", w.status.text())

    def test_auto_recovery_end_to_end(self):
        w = self.desktop()
        w.api = p.call
        w.prefs.fallback = 1
        sent = []

        def mock(request):
            self.assertEqual(request.url.host, "openrouter.ai")
            if request.method == "GET":
                rows = [dict(id="demo/" + name, pricing=dict(prompt="0", completion="0", request="0", image="0"),
                             architecture=dict(input_modalities=modes, output_modalities=["text"]))
                        for name, modes in [("text", ["text"]), ("vision", ["text","image"])]]
                return httpx.Response(200, json=dict(data=rows))
            body = json.loads(request.content)
            sent.append(body)
            if body["model"] == "demo/text":
                return httpx.Response(404, json=dict(error=dict(message="model_not_found")))
            return event_stream(CHAT)

        with patch.object(httpx.AsyncHTTPTransport, "handle_async_request",
                          new=httpx.MockTransport(mock).handle_async_request):
            w.choice.setCurrentText(ROUTER)
            w.secret.setText(TOKEN)
            w.connect_btn.click()
            self.wait()
            w.editor.setPlainText("request")
            w.submit.click()
            self.wait()
        self.assertEqual([body["model"] for body in sent], ["demo/text", "demo/vision"])
        self.assertEqual(sent[0]["messages"], sent[1]["messages"])
        self.assertEqual(w.history, [("user","request"),("assistant","A B")])
        self.assertIn("Fallback", w.status.text())
        self.assertEqual(w.last_diag.model, "demo/vision")
        self.assertTrue(w.catalog[1].stream_verified)

    def test_no_credential_carryover_on_switch(self):
        w = self.desktop()
        w.choice.setCurrentText(ZEN)
        w.search.setText("OpenCode")
        self.assertFalse(w.search.isHidden())
        self.assertEqual(w.choice.findText("OpenAI"), -1)
        w.choice.setCurrentText(ZEN)
        w.secret.setText(TOKEN)
        w.choice.setCurrentText(GO)
        self.assertFalse(w.secret.text())
        self.assertFalse(self.requests)
