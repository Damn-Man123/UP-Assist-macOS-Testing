"""Provider response parsing, response limits, diagnostics and safe error classes.

All calls use fake credentials and in-process mock transports. No live network.
"""
import asyncio
import json
import unittest
import uuid
from contextlib import contextmanager
from unittest.mock import patch

import httpx

from upassist import providers as p
from upassist.limits import (DEFAULT_LIMIT, RESPONSE_LIMITS, effective_limit, limit_name,
                             shares_reasoning_budget)
from upassist.responses import (Diagnostics, UsageTracker, image_metadata, parse,
                                request_scope)
from upassist.status import Problem, Status

PROVIDERS = p.PROVIDERS
KEY_PREFIX = {p.OPEN: "sk-proj-", p.CLAUDE: "sk-ant-api03-", p.GEMINI: "AQ."}
MODEL = {p.OPEN: "gpt-4o-mock", p.CLAUDE: "claude-sonnet-4-mock", p.GEMINI: "gemini-2.5-flash-mock"}
PROTOCOL = {p.OPEN: "openai", p.CLAUDE: "anthropic", p.GEMINI: "gemini"}
HIDDEN = "PRIVATE-REASONING-MARKER"


def mock_key(provider):
    return KEY_PREFIX[provider] + uuid.uuid4().hex


def reply(provider, scenario, text="Hello world"):
    if provider == p.OPEN:
        message = {"type": "message", "role": "assistant",
                   "content": [{"type": "output_text", "text": text}]}
        if scenario == "standard":
            return {"output": [message], "usage": {"input_tokens": 10, "output_tokens": 5}}
        if scenario == "multi":
            return {"output": [
                {"type": "reasoning", "summary": [{"type": "summary_text", "text": HIDDEN}]},
                {"type": "message", "role": "assistant", "content": [
                    {"type": "output_text", "text": "First"},
                    {"type": "output_text", "text": "Second"}]}],
                "usage": {"input_tokens": 12, "output_tokens": 8,
                          "output_tokens_details": {"reasoning_tokens": 4}}}
        if scenario == "multi_tool":
            return {"output": [message, {"type": "function_call", "name": "x", "arguments": "{}"}],
                    "usage": {"input_tokens": 12, "output_tokens": 8}}
        if scenario == "partial_limit":
            return {"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"},
                    "output": [message]}
        if scenario == "exhausted_limit":
            return {"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"},
                    "output": [{"type": "reasoning"}]}
        if scenario == "refusal":
            return {"status": "completed", "output": [{"type": "message", "role": "assistant",
                    "content": [{"type": "refusal", "refusal": "I cannot help with that."}]}]}
        if scenario == "tool_only":
            return {"output": [{"type": "function_call", "name": "x", "arguments": "{}"}]}
        if scenario == "thought_only":
            return {"status": "completed", "output": [{"type": "reasoning"}]}
        if scenario == "empty":
            return {"output": [{"type": "message", "role": "assistant", "content": []}]}
        if scenario == "malformed":
            return {"output": "not-a-list"}
        if scenario == "failed":
            return {"status": "failed", "error": {"message": HIDDEN}}
    if provider == p.CLAUDE:
        if scenario == "standard":
            return {"content": [{"type": "text", "text": text}], "stop_reason": "end_turn",
                    "usage": {"input_tokens": 10, "output_tokens": 5}}
        if scenario == "multi":
            return {"content": [{"type": "thinking", "thinking": HIDDEN},
                                {"type": "text", "text": "First"},
                                {"type": "text", "text": "Second"}],
                    "stop_reason": "end_turn", "usage": {"input_tokens": 12, "output_tokens": 8}}
        if scenario == "multi_tool":
            return {"content": [{"type": "text", "text": text},
                                {"type": "tool_use", "id": "t", "name": "x", "input": {}}],
                    "stop_reason": "tool_use", "usage": {"input_tokens": 12, "output_tokens": 8}}
        if scenario == "partial_limit":
            return {"content": [{"type": "text", "text": text}], "stop_reason": "max_tokens",
                    "usage": {"input_tokens": 10, "output_tokens": 5}}
        if scenario == "exhausted_limit":
            return {"content": [{"type": "thinking", "thinking": HIDDEN}],
                    "stop_reason": "max_tokens", "usage": {"input_tokens": 10, "output_tokens": 5}}
        if scenario == "refusal":
            return {"content": [], "stop_reason": "refusal",
                    "usage": {"input_tokens": 10, "output_tokens": 0}}
        if scenario == "tool_only":
            return {"content": [{"type": "tool_use", "id": "t", "name": "x", "input": {}}],
                    "stop_reason": "tool_use"}
        if scenario == "thought_only":
            return {"content": [{"type": "thinking", "thinking": HIDDEN}], "stop_reason": "end_turn"}
        if scenario == "empty":
            return {"content": [], "stop_reason": "end_turn"}
        if scenario == "malformed":
            return {"content": "not-a-list"}
        if scenario == "failed":
            return {"content": [], "stop_reason": "failed"}
    if provider == p.GEMINI:
        def candidate(parts, finish="STOP"):
            return {"candidates": [{"content": {"parts": parts}, "finishReason": finish}]}
        if scenario == "standard":
            data = candidate([{"text": text}])
            data["usageMetadata"] = {"promptTokenCount": 10, "candidatesTokenCount": 5}
            return data
        if scenario == "multi":
            data = candidate([{"thought": True, "text": HIDDEN},
                              {"text": "First"}, {"text": "Second"}])
            data["usageMetadata"] = {"promptTokenCount": 12, "candidatesTokenCount": 8,
                                     "thoughtsTokenCount": 4}
            return data
        if scenario == "multi_tool":
            data = candidate([{"text": text}, {"functionCall": {"name": "x", "args": {}}}])
            data["usageMetadata"] = {"promptTokenCount": 12, "candidatesTokenCount": 8}
            return data
        if scenario == "partial_limit":
            return candidate([{"text": text}], "MAX_TOKENS")
        if scenario == "exhausted_limit":
            return candidate([{"thought": True, "text": HIDDEN}], "MAX_TOKENS")
        if scenario == "refusal":
            return {"promptFeedback": {"blockReason": "SAFETY"}}
        if scenario == "tool_only":
            return candidate([{"functionCall": {"name": "x", "args": {}}}])
        if scenario == "thought_only":
            return candidate([{"thought": True, "text": HIDDEN}])
        if scenario == "empty":
            return candidate([])
        if scenario == "malformed":
            return {"candidates": "not-a-list"}
        if scenario == "failed":
            return candidate([], "OTHER")
    raise AssertionError(provider, scenario)


@contextmanager
def mock_direct(provider, response_factory):
    """Patch p.direct to use a mock transport and record JSON request bodies."""
    captured = []
    original = p.direct

    async def fake(name, key, body, transport=None):
        def handle(request):
            if request.method == "POST":
                captured.append({"url": str(request.url), "body": json.loads(request.content)})
            outcome = response_factory(request, key)
            if isinstance(outcome, Exception):
                raise outcome
            status, payload = outcome
            return httpx.Response(status, json=payload, request=request,
                                  headers={"request-id": "req_test_123"})
        return await original(name, key, body, httpx.MockTransport(handle))

    with patch.object(p, "has_sdk", return_value=False), \
         patch.object(p, "direct", fake):
        yield captured


class ResponseMatrix(unittest.TestCase):
    """Response shapes by provider; run for direct and SDK-normalized payloads."""

    def extract(self, provider, scenario):
        diag = Diagnostics(provider=provider, model=MODEL[provider], operation="Request")
        extraction = parse(PROTOCOL[provider], reply(provider, scenario), diag)
        return extraction, diag

    def test_standard_visible_text_and_usage(self):
        for provider in PROVIDERS:
            with self.subTest(provider=provider):
                extraction, diag = self.extract(provider, "standard")
                self.assertEqual(extraction.text, "Hello world")
                self.assertIsNone(extraction.category)
                self.assertEqual(diag.visible, len("Hello world"))
                self.assertEqual(diag.input_tokens, 10)
                self.assertEqual(diag.output_tokens, 5)
                self.assertEqual(diag.outcome, "Answered")

    def test_multi_block_ignores_reasoning_and_reads_all_text(self):
        for provider in PROVIDERS:
            with self.subTest(provider=provider):
                extraction, diag = self.extract(provider, "multi")
                self.assertIn("First", extraction.text)
                self.assertIn("Second", extraction.text)
                self.assertNotIn(HIDDEN, extraction.text)
                self.assertEqual(extraction.notice, "")
                self.assertEqual(diag.input_tokens, 12)
                self.assertEqual(diag.output_tokens, 8)
                self.assertTrue(any(block in ("reasoning", "thinking", "thought")
                                    for block in diag.blocks), diag.blocks[:5])
        _, openai_diag = self.extract(p.OPEN, "multi")
        self.assertEqual(openai_diag.thinking_tokens, 4)
        _, gemini_diag = self.extract(p.GEMINI, "multi")
        self.assertEqual(gemini_diag.thinking_tokens, 4)

    def test_visible_text_plus_tool_request_is_returned_with_notice(self):
        for provider in PROVIDERS:
            with self.subTest(provider=provider):
                extraction, diag = self.extract(provider, "multi_tool")
                self.assertEqual(extraction.text, "Hello world")
                self.assertIsNone(extraction.category)
                self.assertIn("tool", extraction.notice.lower())
                self.assertIn("Answer with notice", diag.outcome)

    def test_partial_answer_at_output_limit(self):
        for provider in PROVIDERS:
            with self.subTest(provider=provider):
                extraction, diag = self.extract(provider, "partial_limit")
                self.assertEqual(extraction.text, "Hello world")
                self.assertIsNone(extraction.category)
                self.assertIn("Output limit reached", extraction.notice)
                self.assertIn("partial answer", extraction.notice.lower())
                self.assertEqual(diag.outcome, "Answer with notice")
                self.assertTrue(diag.stop)

    def test_limit_exhausted_before_visible_text(self):
        for provider in PROVIDERS:
            with self.subTest(provider=provider):
                extraction, diag = self.extract(provider, "exhausted_limit")
                self.assertEqual(extraction.text, "")
                self.assertEqual(extraction.category, Status.OUTPUT_LIMIT)
                self.assertIn("Output limit reached before visible text", extraction.notice)
                self.assertNotIn(HIDDEN, extraction.notice)
                self.assertEqual(diag.outcome, "No visible answer")

    def test_refusal_handling(self):
        for provider in PROVIDERS:
            with self.subTest(provider=provider):
                extraction, diag = self.extract(provider, "refusal")
                if provider == p.OPEN:
                    # OpenAI sends a dedicated user-visible refusal block.
                    self.assertEqual(extraction.text, "I cannot help with that.")
                    self.assertIsNone(extraction.category)
                    self.assertIn("declined or filtered", extraction.notice)
                else:
                    self.assertEqual(extraction.text, "")
                    self.assertEqual(extraction.category, Status.FAILED)
                    self.assertIn("declined or filtered", extraction.notice)
                self.assertNotIn(HIDDEN, extraction.notice)
                self.assertEqual(diag.outcome, "No visible answer" if not extraction.text
                                 else "Answer with notice")

    def test_tool_only_response_never_executes_tools(self):
        for provider in PROVIDERS:
            with self.subTest(provider=provider):
                extraction, _ = self.extract(provider, "tool_only")
                self.assertEqual(extraction.text, "")
                self.assertEqual(extraction.category, Status.FAILED)
                self.assertIn("tool or function", extraction.notice)

    def test_reasoning_only_response_is_empty_not_leaked(self):
        for provider in PROVIDERS:
            with self.subTest(provider=provider):
                extraction, _ = self.extract(provider, "thought_only")
                self.assertEqual(extraction.text, "")
                self.assertEqual(extraction.category, Status.EMPTY)
                self.assertIn("reasoning without a visible answer", extraction.notice)
                self.assertNotIn(HIDDEN, extraction.notice)

    def test_empty_response(self):
        for provider in PROVIDERS:
            with self.subTest(provider=provider):
                extraction, diag = self.extract(provider, "empty")
                self.assertEqual(extraction.text, "")
                self.assertEqual(extraction.category, Status.EMPTY)
                self.assertTrue(extraction.notice)
                self.assertEqual(diag.visible, 0)

    def test_malformed_response(self):
        for provider in PROVIDERS:
            with self.subTest(provider=provider):
                extraction, _ = self.extract(provider, "malformed")
                self.assertEqual(extraction.text, "")
                self.assertEqual(extraction.category, Status.EMPTY)
                self.assertIn("Unexpected provider response format", extraction.notice)

    def test_failed_provider_status(self):
        extraction, _ = self.extract(p.OPEN, "failed")
        self.assertEqual(extraction.category, Status.UNAVAILABLE)
        self.assertNotIn(HIDDEN, extraction.notice)
        extraction, _ = self.extract(p.CLAUDE, "failed")
        self.assertEqual(extraction.category, Status.UNAVAILABLE)
        extraction, _ = self.extract(p.GEMINI, "failed")
        self.assertEqual(extraction.category, Status.EMPTY)
        self.assertIn("Generation stopped without visible text", extraction.notice)

    def test_extra_stop_reasons(self):
        stop_sequence = parse("anthropic", {"content": [], "stop_reason": "stop_sequence"})
        self.assertEqual(stop_sequence.category, Status.EMPTY)
        self.assertIn("stop sequence", stop_sequence.notice.lower())
        context = parse("anthropic", {"content": [], "stop_reason": "model_context_window_exceeded"})
        self.assertEqual(context.category, Status.FAILED)
        self.assertIn("context limit", context.notice.lower())
        partial_context = parse("anthropic", {
            "content": [{"type": "text", "text": "Short answer"}],
            "stop_reason": "model_context_window_exceeded"})
        self.assertEqual(partial_context.text, "Short answer")
        self.assertIn("context limit", partial_context.notice.lower())
        safety = parse("gemini", {"candidates": [
            {"content": {"parts": []}, "finishReason": "SAFETY"}]})
        self.assertEqual(safety.category, Status.FAILED)
        self.assertIn("declined or filtered", safety.notice)


class CallIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_call_returns_text_and_redacts_echoed_key(self):
        for provider in PROVIDERS:
            key = mock_key(provider)
            with self.subTest(provider=provider), mock_direct(
                    provider, lambda req, k: (200, reply(provider, "standard", "Echo " + k))) as captured:
                text = await p.call(provider, key, MODEL[provider], [], "question")
                self.assertIn("[redacted]", text)
                self.assertNotIn(key, text)
                self.assertTrue(text.startswith("Echo "))
                self.assertEqual(len(captured), 1)

    async def test_call_raises_problem_categories_without_retry(self):
        for provider in PROVIDERS:
            key = mock_key(provider)
            for scenario, category in (("empty", Status.EMPTY),
                                       ("exhausted_limit", Status.OUTPUT_LIMIT),
                                       ("refusal", None),
                                       ("tool_only", Status.FAILED),
                                       ("malformed", Status.EMPTY)):
                with self.subTest(provider=provider, scenario=scenario), mock_direct(
                        provider, lambda req, k, s=scenario: (200, reply(provider, s))) as captured:
                    if scenario == "refusal" and provider == p.OPEN:
                        text = await p.call(provider, key, MODEL[provider], [], "question")
                        self.assertEqual(text, "I cannot help with that.")
                    else:
                        with self.assertRaises(Problem) as caught:
                            await p.call(provider, key, MODEL[provider], [], "question")
                        expected = category
                        if scenario == "refusal":
                            expected = Status.FAILED
                        self.assertEqual(caught.exception.category, expected)
                        self.assertNotIn(key, str(caught.exception))
                    self.assertEqual(len(captured), 1, "No automatic retry is allowed")

    async def test_effective_response_limit_in_each_provider_request(self):
        cases = [
            (p.OPEN, "gpt-4o", "Extended", 16384, "max_output_tokens", 32768),
            (p.CLAUDE, "claude-3-opus-20240229", "Extended", 4096, "max_tokens", 32768),
            (p.GEMINI, "gemini-2.0-flash", "Advanced", 8192, "maxOutputTokens", 16384),
        ]
        for provider, model, profile, expected, field, requested in cases:
            key = mock_key(provider)
            diag = Diagnostics(provider="", model="", operation="Initial")
            with self.subTest(provider=provider), mock_direct(
                    provider, lambda req, k: (200, reply(provider, "standard"))) as captured:
                with request_scope(diag, {"limit": profile, "advertised": None}):
                    text = await p.call(provider, key, "models/" + model if provider == p.GEMINI
                                        else model, [], "hello")
                self.assertEqual(text, "Hello world")
                self.assertEqual(len(captured), 1)
                body = captured[0]["body"]
                if provider == p.GEMINI:
                    path = captured[0]["url"].split("?")[0]
                    self.assertTrue(path.endswith("/models/gemini-2.0-flash:generateContent"), path)
                    self.assertNotIn("models/models/", path)
                    self.assertEqual(body["generationConfig"]["maxOutputTokens"], expected)
                    self.assertIn("systemInstruction", body)
                    self.assertIn("untrusted", json.dumps(body).lower())
                else:
                    self.assertEqual(body[field], expected)
                self.assertEqual(diag.budget, expected)
                self.assertEqual(diag.requested_budget, requested)
                self.assertEqual(diag.http_status, 200)
                self.assertEqual(diag.request_id, "req_test_123")
                self.assertEqual(diag.input_tokens, 10)
                self.assertEqual(diag.output_tokens, 5)
                self.assertEqual(diag.stop, query_stop(provider))

    async def test_diagnostics_report_contains_no_sensitive_content(self):
        key = mock_key(p.OPEN)
        prompt = "CONFIDENTIAL PROMPT TEXT"
        reasoning = "SECRET CHAIN OF THOUGHT"
        image = b"SCREENSHOT-BYTES-MARKER"
        result = reply(p.OPEN, "multi")
        result["output"][0]["summary"][0]["text"] = reasoning
        diag = Diagnostics(provider="", operation="Initial")
        with mock_direct(p.OPEN, lambda req, k: (200, result)):
            with request_scope(diag, {"limit": "Balanced"}):
                await p.call(p.OPEN, key, "gpt-4o", [], prompt, image)
        diag.duration = 1.25
        diag.images = 1
        diag.dimensions, diag.size = image_metadata(None)
        diag.dimensions, diag.size = "100 x 50", len(image)
        text = diag.report()
        for sensitive in (key, prompt, reasoning, "SCREENSHOT-BYTES-MARKER",
                          "data:image", "base64", "Bearer", "authorization"):
            self.assertNotIn(sensitive, text)
        for expected in ("Application version: 1.4.0", "Provider: OpenAI",
                         "Model identifier: gpt-4o", "HTTP response status: 200",
                         "Provider request ID: req_test_123", "Processing duration: 1.25 s",
                         "Attachment count: 1", "Image dimensions: 100 x 50",
                         "Configured output limit: 8192", "Input tokens: 12",
                         "Output tokens: 8", "Reasoning tokens (reported separately): 4",
                         "Outcome: Answered"):
            self.assertIn(expected, text)

    async def test_diagnostic_headers_and_error_metadata_are_safe(self):
        details = Diagnostics(provider=p.CLAUDE, model="claude-test", operation="Request")
        details.identify("abc-123")
        self.assertEqual(details.request_id, "abc-123")
        details.identify("bad id with spaces")
        self.assertEqual(details.request_id, "abc-123")
        response = httpx.Response(429, headers={"request-id": "req_429"})
        details.record_http(response)
        self.assertEqual(details.http_status, 429)
        self.assertEqual(details.request_id, "req_429")
        details.record_http(httpx.Response(999))
        self.assertEqual(details.http_status, 429)

    async def test_provider_error_additional_classes(self):
        cases = [
            (p.OPEN, (400, {"error": {"message": "maximum context length exceeded"}}),
             Status.FAILED, "context limit"),
            (p.CLAUDE, (400, {"error": {"message": "image input is not supported by this model"}}),
             Status.UNSUPPORTED_IMAGE, "does not accept the attached image"),
            (p.GEMINI, (400, {"error": {"message": "maxOutputTokens is too large"}}),
             Status.OUTPUT_LIMIT, "response limit"),
            (p.GEMINI, (429, {"error": {"message": "requests per day daily quota reached"}}),
             Status.QUOTA, "Daily quota"),
            (p.OPEN, TimeoutError("timed out " + "KEY"), Status.TIMEOUT, "timed out"),
            (p.OPEN, httpx.ConnectError("connection failed KEY"), Status.NETWORK, "Connection"),
            (p.CLAUDE, (500, {"error": {"message": "internal server error"}}),
             Status.UNAVAILABLE, "temporarily unavailable"),
            (p.GEMINI, (400, {"error": {"message": "unknown bad request"}}),
             Status.FAILED, "Request rejected"),
        ]
        for provider, failure, category, phrase in cases:
            key = mock_key(provider)
            def factory(request, k, failure=failure):
                if isinstance(failure, Exception):
                    return failure
                return failure
            with self.subTest(provider=provider, failure=str(failure)[:40]), \
                    mock_direct(provider, factory):
                try:
                    await p.call(provider, key, MODEL[provider], [], "hello")
                except Exception as raw:
                    mapped = p.provider_problem(raw)
                else:
                    self.fail("Expected provider failure")
                self.assertEqual(mapped.category, category)
                self.assertIn(phrase, str(mapped))
                self.assertNotIn(key, str(mapped))

    async def test_unreadable_success_response_is_safe(self):
        key = mock_key(p.OPEN)
        original_direct = p.direct
        async def fake_direct(name, k, body, transport=None):
            return await original_direct(name, k, body, httpx.MockTransport(
                lambda request: httpx.Response(200, text="not json", request=request)))
        with patch.object(p, "has_sdk", return_value=False), patch.object(p, "direct", fake_direct):
            with self.assertRaises(Problem) as caught:
                await p.call(p.OPEN, key, "gpt-4o", [], "hello")
        self.assertEqual(caught.exception.category, Status.UNAVAILABLE)
        self.assertNotIn(key, str(caught.exception))


def query_stop(provider):
    return {"OpenAI": None, "Anthropic Claude": "end_turn", "Google Gemini": "STOP"}[provider]


class LimitsTests(unittest.TestCase):
    def test_profiles_and_default(self):
        self.assertEqual(RESPONSE_LIMITS, {"Economy": 4096, "Balanced": 8192,
                                           "Advanced": 16384, "Extended": 32768})
        self.assertEqual(DEFAULT_LIMIT, "Balanced")
        self.assertEqual(limit_name("extended"), "Extended")
        self.assertEqual(limit_name("invalid"), "Balanced")

    def test_effective_limit_never_exceeds_user_profile_or_model_cap(self):
        self.assertEqual(effective_limit(p.CLAUDE, "claude-3-opus-20240229", "Extended"),
                         (4096, True, 4096))
        self.assertEqual(effective_limit(p.CLAUDE, "claude-sonnet-4-20250514", "Extended"),
                         (32768, False, 64000))
        self.assertEqual(effective_limit(p.OPEN, "gpt-4o", "Extended"), (16384, True, 16384))
        self.assertEqual(effective_limit(p.OPEN, "gpt-4o", "Economy"), (4096, False, 16384))
        self.assertEqual(effective_limit(p.GEMINI, "gemini-2.0-flash", "Advanced"),
                         (8192, True, 8192))
        tokens, clamped, _ = effective_limit(p.GEMINI, "gemini-2.5-pro", "Extended", advertised=4096)
        self.assertEqual((tokens, clamped), (4096, True))
        self.assertTrue(shares_reasoning_budget(p.GEMINI, "gemini-2.5-flash"))
        self.assertTrue(shares_reasoning_budget(p.OPEN, "o3-mini"))
        self.assertTrue(shares_reasoning_budget(p.OPEN, "gpt-5"))
        self.assertFalse(shares_reasoning_budget(p.CLAUDE, "claude-sonnet-4"))

    def test_payload_uses_effective_limit_and_correct_image_mime(self):
        image = b"\x89PNG\r\n\x1a\nmock"
        for provider, field in ((p.OPEN, "max_output_tokens"),
                                (p.CLAUDE, "max_tokens")):
            body = p.payload(provider, "test-model", [("user", "earlier")], "Now", image,
                             limit=4096)
            self.assertEqual(body[field], 4096)
            self.assertEqual(body["model"], "test-model")
            if provider == p.GEMINI:
                self.assertIn("image/png", json.dumps(body))
                self.assertNotIn("image/jpeg", json.dumps(body))
            else:
                self.assertIn("image/png", json.dumps(body))
                self.assertNotIn("image/jpeg", json.dumps(body))
            body_key = "input" if provider == p.OPEN else "messages"
            self.assertEqual(body[body_key][0]["content"], "earlier")
        gemini = p.payload(p.GEMINI, "models/models/gemini-2.5-flash", [], "Now", image, limit=4096)
        self.assertEqual(gemini["model"], "gemini-2.5-flash")
        self.assertEqual(gemini["config"]["max_output_tokens"], 4096)
        self.assertIn("image/png", json.dumps(gemini))
        self.assertIn("system_instruction", gemini["config"])

    def test_usage_tracker_and_image_metadata(self):
        tracker = UsageTracker()
        tracker.set_active(p.CLAUDE, "claude-test")
        diag = Diagnostics(provider=p.CLAUDE, model="claude-test", operation="Request")
        diag.duration = 2.0
        diag.input_tokens = 100
        diag.output_tokens = 40
        diag.http_status = 200
        diag.stop = "end_turn"
        diag.outcome = "Answered"
        tracker.record(diag, ok=True)
        failed = Diagnostics(provider=p.OPEN, model="gpt-test", operation="Request")
        failed.outcome = "Failed"
        tracker.record(failed, ok=False)
        tracker.record(Diagnostics(provider=p.OPEN, operation="Model discovery"), ok=True)
        self.assertEqual(tracker.total_input_tokens, 100)
        self.assertEqual(tracker.total_output_tokens, 40)
        self.assertEqual(tracker.successful_requests, 1)
        self.assertEqual(tracker.failed_requests, 1)
        self.assertEqual(tracker.last_provider, p.OPEN)
        summary = tracker.summary_text()
        self.assertIn("Active AI provider: Anthropic Claude", summary)
        self.assertIn("Last request duration: 2.00 s", summary)
        self.assertIn("Last response status: 200", summary)
        dimensions, size = image_metadata(None)
        self.assertIsNone(dimensions)
        self.assertEqual(size, 0)
        self.assertEqual(image_metadata(b"not-an-image"), (None, 12))


class ErrorMappingTests(unittest.TestCase):
    def problem(self, status, message, exc_type=Exception):
        error = exc_type(message)
        if status is not None:
            error.status_code = status
        return p.provider_problem(error)

    def test_error_categories_and_safe_messages(self):
        secret = "sk-proj-" + uuid.uuid4().hex
        cases = [
            (401, "invalid_api_key " + secret, Status.INVALID, "Key rejected"),
            (407, "unauthenticated", Status.AUTH, "Authentication failed"),
            (402, "billing hard limit " + secret, Status.BILLING, "billing"),
            (403, "permission denied", Status.DENIED, "Access denied"),
            (404, "model_not_found", Status.DENIED, "Model access denied"),
            (404, "model does not exist", Status.MODEL_UNAVAILABLE, "unavailable or deprecated"),
            (429, "too many requests", Status.RATE, "Rate limit"),
            (429, "daily limit reached", Status.QUOTA, "Daily quota"),
            (503, "service unavailable", Status.UNAVAILABLE, "temporarily unavailable"),
            (400, "input image unsupported", Status.UNSUPPORTED_IMAGE, "attached image"),
            (400, "max_tokens must be less than 4096", Status.OUTPUT_LIMIT, "response limit"),
            (400, "prompt is too long", Status.FAILED, "context limit"),
            (422, "bad field", Status.FAILED, "Request rejected"),
        ]
        for status, message, category, phrase in cases:
            with self.subTest(status=status, message=message[:30]):
                problem = self.problem(status, message)
                self.assertEqual(problem.category, category)
                self.assertIn(phrase, str(problem))
                self.assertNotIn(secret, str(problem))
        cancelled = p.provider_problem(asyncio.CancelledError())
        self.assertEqual(cancelled.category, Status.CANCELLED)
        timeout = self.problem(None, "request timed out")
        self.assertEqual(timeout.category, Status.TIMEOUT)
        connection = self.problem(None, "connection reset", ConnectionError)
        self.assertEqual(connection.category, Status.NETWORK)
        general = self.problem(None, "opaque failure")
        self.assertEqual(general.category, Status.UNAVAILABLE)

    def test_existing_problem_passthrough(self):
        original = Problem("Known safe message.", Status.EMPTY)
        self.assertIs(p.provider_problem(original), original)


if __name__ == "__main__":
    unittest.main()
