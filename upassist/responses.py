"""Provider-specific response parsing, safe diagnostics and session usage."""
import re
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timezone

from . import VERSION
from .status import Status

# Complex image requests can legitimately take longer than a simple prompt.
CONNECT_TIMEOUT = 15.0
READ_TIMEOUT = 120.0
WRITE_TIMEOUT = 30.0
POOL_TIMEOUT = 15.0
OVERALL_TIMEOUT = 180.0

current_diag = ContextVar("request_diagnostics", default=None)
current_options = ContextVar("request_options", default=None)

BLOCKS = frozenset("""
text thinking redacted_thinking tool_use tool_result server_tool_use web_search_tool_result
web_fetch_tool_result code_execution_tool_result container_upload compaction refusal
message output_text reasoning function_call web_search_call file_search_call computer_call
custom_tool_call code_interpreter_call mcp_call mcp_list_tools mcp_approval_request
thought functionCall functionResponse inlineData executableCode codeExecutionResult unknown
""".split())
STOPS = frozenset("""
end_turn max_tokens stop_sequence refusal tool_use pause_turn model_context_window_exceeded
completed incomplete failed cancelled in_progress queued max_output_tokens content_filter
STOP MAX_TOKENS SAFETY RECITATION LANGUAGE OTHER BLOCKLIST PROHIBITED_CONTENT SPII
MALFORMED_FUNCTION_CALL UNEXPECTED_TOOL_CALL FINISH_REASON_UNSPECIFIED IMAGE_SAFETY
IMAGE_PROHIBITED_CONTENT IMAGE_RECITATION IMAGE_OTHER NO_IMAGE MODEL_ARMOR
""".split())


def number(value):
    return value if type(value) is int and value >= 0 else None


def mapping(value):
    return value if isinstance(value, dict) else {}


def safe_id(value, pattern=r"[A-Za-z0-9._:-]{1,160}"):
    return value if isinstance(value, str) and re.fullmatch(pattern, value) else None


@dataclass(slots=True)
class Diagnostics:
    provider: str
    model: str = ""
    operation: str = "Request"
    timestamp: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat(
        timespec="seconds").replace("+00:00", "Z"))
    duration: float | None = None
    images: int = 0
    dimensions: str | None = None
    size: int = 0
    budget: int | None = None
    requested_budget: int | None = None
    http_status: int | None = None
    request_id: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    thinking_tokens: int | None = None
    stop: str | None = None
    blocks: list[str] = field(default_factory=list)
    visible: int | None = None
    completeness: str | None = None
    classification: str | None = None
    provider_code: str | None = None
    retry_after: int | None = None
    scope: str | None = None
    continuable: bool = False
    notice: str = ""
    outcome: str = "Pending"

    def identify(self, value):
        value = safe_id(value)
        pattern = r"(?:req[_-]|request[_-]|[a-z]{2,5}-(?=\d+$)|[0-9a-f]{8}-)[A-Za-z0-9._:-]+"
        if value and re.fullmatch(pattern, value, re.I) and not re.search(r"sk-|AIza|AQ\.", value):
            self.request_id = value

    def record_http(self, response):
        status = getattr(response, "status_code", None)
        if type(status) is int and 100 <= status <= 599:
            self.http_status = status
        headers = getattr(response, "headers", None)
        if headers is not None and hasattr(headers, "get"):
            for name in ("request-id", "x-request-id", "x-goog-request-id",
                         "x-ms-request-id", "x-amzn-requestid"):
                value = headers.get(name)
                if value:
                    self.identify(str(value))
                    break

    def record_exception(self, exc):
        status = getattr(exc, "status_code", None) or getattr(exc, "code", None)
        if type(status) is int and 100 <= status <= 599:
            self.http_status = status
        for attr in ("request_id", "_request_id"):
            self.identify(getattr(exc, attr, None))
        response = getattr(exc, "response", None)
        if response is not None:
            self.record_http(response)

    def report(self):
        fields = [
            ("Application version", VERSION),
            ("Provider", safe_id(self.provider, r"[A-Za-z0-9 ._-]{1,60}")),
            ("Operation", self.operation),
            ("Model identifier", safe_id(self.model, r"[A-Za-z0-9._:/-]{1,200}")),
            ("Request timestamp", self.timestamp),
            ("HTTP response status", self.http_status),
            ("Provider request ID", self.request_id),
            ("Processing duration", f"{self.duration:.2f} s" if self.duration is not None else None),
            ("Attachment count", self.images),
            ("Image dimensions", self.dimensions),
            ("Image byte size", self.size),
            ("Configured output limit", self.requested_budget if self.requested_budget is not None else self.budget),
            ("Effective output limit", self.budget),
            ("Error classification", self.classification),
            ("Provider error code", self.provider_code),
            ("Failure scope", self.scope),
            ("Retry after (seconds)", self.retry_after),
            ("Response completeness", self.completeness),
            ("Response block types", ", ".join(self.blocks[:48]) or None),
            ("Extracted visible text length", self.visible),
            ("Stop reason", self.stop),
            ("Input tokens", self.input_tokens),
            ("Output tokens", self.output_tokens),
            ("Reasoning tokens (reported separately)", self.thinking_tokens),
            ("Outcome", self.outcome),
            ("Notice", self.notice or None),
        ]
        return "\n".join(f"{key}: {value if value is not None else 'Unavailable'}"
                         for key, value in fields)


def image_metadata(data):
    """Return (dimensions, byte_size) for an attached PNG without retaining it."""
    if not data:
        return None, 0
    try:
        from PIL import Image
        import io
        with Image.open(io.BytesIO(data)) as image:
            width, height = image.size
        return f"{width} x {height}", len(data)
    except Exception:
        return None, len(data)


@contextmanager
def request_scope(diag, options):
    diag_token = current_diag.set(diag)
    option_token = current_options.set(options or {})
    try:
        yield
    finally:
        current_diag.reset(diag_token)
        current_options.reset(option_token)


class Extraction:
    def __init__(self):
        self.text = ""
        self.notice = ""
        self.category = None
        self.stop = None
        self.refusal = False
        self.tool = False
        self.malformed = False
        self.thought = False
        self.failed = False
        self.blocked = False


class Visible:
    """Extract only visible provider text while collecting safe metadata."""
    def __init__(self, details):
        self.details = details

    def stop(self, reason):
        if reason is None:
            return
        reason = getattr(reason, "value", reason)
        if isinstance(reason, str) and reason in STOPS:
            self.details.stop = reason
        elif isinstance(reason, str) and reason:
            self.details.stop = "unknown"

    def items(self, value, state):
        if not isinstance(value, list):
            if value is not None:
                state.malformed = True
            return []
        result = []
        for item in value:
            if isinstance(item, dict):
                result.append(item)
            else:
                state.malformed = True
        return result

    def tag(self, kind, state):
        if not isinstance(kind, str) or kind not in BLOCKS:
            kind = "unknown"
            state.malformed = True
        if len(self.details.blocks) < 48:
            self.details.blocks.append(kind)
        return kind

    def add(self, fragments, value, state):
        if isinstance(value, str):
            if value:
                fragments.append(value)
        else:
            state.malformed = True

    def anthropic(self, data, state):
        self.stop(data.get("stop_reason") or data.get("stopReason"))
        if self.details.stop == "refusal":
            state.refusal = True
        if self.details.stop == "tool_use":
            state.tool = True
        fragments = []
        blocks = self.items(data.get("content"), state)
        if "content" not in data:
            state.malformed = True
        for block in blocks:
            kind = self.tag(block.get("type"), state)
            if kind == "text":
                self.add(fragments, block.get("text"), state)
            elif kind in ("thinking", "redacted_thinking", "reasoning"):
                state.thought = True
            elif kind == "tool_use":
                state.tool = True
            elif kind == "refusal":
                state.refusal = True
                self.add(fragments, block.get("refusal") or block.get("text"), state)
        return fragments

    def openai(self, data, state):
        reason = mapping(data.get("incomplete_details")).get("reason") or data.get("incomplete_details")
        if isinstance(reason, dict):
            reason = reason.get("reason")
        status = data.get("status")
        if reason:
            self.stop(reason)
        elif status in ("completed",):
            self.stop("completed")
        elif status in ("incomplete",):
            self.stop("incomplete")
        elif status in ("failed", "cancelled") and isinstance(status, str):
            self.stop(status)
            state.failed = status == "failed"
        elif status is not None:
            self.stop(status)
        if isinstance(data.get("error"), dict) and data["error"]:
            state.failed = True
        fragments = []
        blocks = self.items(data.get("output"), state)
        if "output" not in data and isinstance(data.get("output_text"), str):
            if len(self.details.blocks) < 48:
                self.details.blocks.append("output_text")
            self.add(fragments, data["output_text"], state)
        for item in blocks:
            kind = self.tag(item.get("type"), state)
            if kind in ("function_call", "custom_tool_call", "computer_call", "mcp_call",
                        "mcp_approval_request", "web_search_call", "file_search_call",
                        "code_interpreter_call"):
                state.tool = True
            if kind == "reasoning":
                state.thought = True
            if kind == "refusal":
                state.refusal = True
                self.add(fragments, item.get("refusal") or item.get("text"), state)
            if kind == "output_text" and item.get("role", "assistant") == "assistant":
                self.add(fragments, item.get("text"), state)
            if kind != "message":
                continue
            if item.get("role", "assistant") != "assistant" or item.get("phase") == "commentary":
                continue
            if item.get("status") in ("incomplete", "in_progress", "cancelled") and self.details.stop in (None, "completed"):
                self.stop("incomplete")
            for part in self.items(item.get("content"), state):
                part_type = self.tag(part.get("type"), state)
                if part_type in ("output_text", "text"):
                    self.add(fragments, part.get("text"), state)
                elif part_type == "refusal":
                    state.refusal = True
                    self.add(fragments, part.get("refusal") or part.get("text"), state)
                elif part_type in ("reasoning", "thinking", "redacted_thinking"):
                    state.thought = True
        if not blocks and "output" in data and isinstance(data.get("output_text"), str):
            self.add(fragments, data["output_text"], state)
        return fragments

    def gemini(self, data, state):
        feedback = mapping(data.get("promptFeedback") or data.get("prompt_feedback"))
        blocked = feedback.get("blockReason") or feedback.get("block_reason")
        if blocked:
            self.stop(blocked)
            state.refusal = True
            state.blocked = True
        parsed = []
        candidates = self.items(data.get("candidates"), state)
        for candidate in candidates:
            finish = candidate.get("finishReason") or candidate.get("finish_reason")
            content = mapping(candidate.get("content"))
            fragments, tool, malformed_before = [], False, state.malformed
            if "parts" in content and not isinstance(content.get("parts"), list):
                state.malformed = True
            for part in self.items(content.get("parts", []), state):
                if part.get("thought") or part.get("type") in ("thought", "reasoning", "thinking"):
                    self.tag("thought", state)
                    state.thought = True
                    continue
                if "text" in part:
                    self.tag("text", state)
                    self.add(fragments, part.get("text"), state)
                elif "functionCall" in part or "function_call" in part:
                    self.tag("functionCall", state)
                    tool = True
                elif "inlineData" in part or "inline_data" in part:
                    self.tag("inlineData", state)
                elif "executableCode" in part or "executable_code" in part:
                    self.tag("executableCode", state)
                elif "codeExecutionResult" in part or "code_execution_result" in part:
                    self.tag("codeExecutionResult", state)
                elif "functionResponse" in part or "function_response" in part:
                    self.tag("functionResponse", state)
                else:
                    self.tag("unknown", state)
            parsed.append((fragments, tool, finish, state.malformed and not malformed_before))
        if not parsed:
            if "candidates" not in data and not blocked:
                state.malformed = True
            return []
        if state.blocked:
            return []
        # Candidates are alternatives. Never concatenate separate answers.
        chosen = next((entry for entry in parsed if any(s.strip() for s in entry[0])), parsed[0])
        fragments, tool, finish, malformed_here = chosen
        self.stop(finish)
        state.tool = state.tool or tool
        state.malformed = state.malformed or malformed_here
        return fragments

    def extract(self, protocol, result):
        data = mapping(result)
        extraction = Extraction()
        d = self.details
        if not data:
            extraction.malformed = True
            files = []
        elif protocol == "gemini":
            usage = mapping(data.get("usageMetadata") or data.get("usage_metadata"))
            d.input_tokens = number(usage.get("promptTokenCount", usage.get("prompt_token_count")))
            d.output_tokens = number(usage.get("candidatesTokenCount", usage.get("candidates_token_count")))
            d.thinking_tokens = number(usage.get("thoughtsTokenCount", usage.get("thoughts_token_count")))
            files = self.gemini(data, extraction)
        else:
            usage = mapping(data.get("usage"))
            d.input_tokens = number(usage.get("input_tokens"))
            d.output_tokens = number(usage.get("output_tokens"))
            d.thinking_tokens = number(mapping(usage.get("output_tokens_details")).get("reasoning_tokens"))
            if protocol == "anthropic":
                files = self.anthropic(data, extraction)
            else:
                files = self.openai(data, extraction)
        # Parts can split a word, a Markdown fence or whitespace inside code.
        extraction.text = "".join(files)
        if not extraction.text.strip():
            extraction.text = ""
        extraction.stop = d.stop
        d.visible = len(extraction.text)
        extraction.notice, extraction.category = self.explain(extraction)
        d.continuable = bool(extraction.text and d.stop in {
            "max_tokens", "max_output_tokens", "MAX_TOKENS", "incomplete", "pause_turn"
        } and not (extraction.refusal or extraction.blocked or extraction.tool))
        if not extraction.text:
            d.completeness = "No visible answer"
        elif d.continuable:
            d.completeness = "Partial"
        elif extraction.notice:
            d.completeness = "Unconfirmed / see notice"
        elif d.stop in ("STOP", "completed", "end_turn"):
            d.completeness = "Normal provider stop"
        else:
            d.completeness = "Stop reason unavailable"
        d.notice = extraction.notice
        d.outcome = (("Answer with notice" if extraction.notice else "Answered")
                     if extraction.text else "No visible answer")
        return extraction

    def explain(self, state):
        reason = self.details.stop
        visible = bool(state.text)
        if reason in ("max_tokens", "max_output_tokens", "MAX_TOKENS"):
            if visible:
                return ("Output limit reached. The partial answer is shown above. Increase the "
                        "response limit in Settings or ask a narrower question.", None)
            return ("Output limit reached before visible text. Reasoning may have used the "
                    "budget. Increase the response limit in Settings or ask a narrower question.",
                    Status.OUTPUT_LIMIT)
        if state.refusal or state.blocked or reason in (
                "refusal", "content_filter", "SAFETY", "RECITATION", "LANGUAGE", "BLOCKLIST",
                "PROHIBITED_CONTENT", "SPII", "IMAGE_SAFETY", "IMAGE_PROHIBITED_CONTENT",
                "IMAGE_RECITATION", "IMAGE_OTHER", "NO_IMAGE", "MODEL_ARMOR"):
            if visible:
                return "The provider declined or filtered part of this request. Available text is shown.", None
            return "The provider declined or filtered this request.", Status.FAILED
        if state.tool or reason in ("tool_use", "MALFORMED_FUNCTION_CALL", "UNEXPECTED_TOOL_CALL"):
            if visible:
                return "The model requested a tool. UP Assist did not run it. Available text is shown.", None
            return "The model requested a tool or function call. UP Assist does not run tools.", Status.FAILED
        if reason == "stop_sequence":
            if visible:
                return "Generation ended at a stop sequence.", None
            return "The stop sequence was reached before visible text.", Status.EMPTY
        if reason == "model_context_window_exceeded":
            if visible:
                return "The context limit was reached. The partial answer is shown above.", None
            return "The context limit was reached. Start a shorter chat.", Status.FAILED
        if reason == "pause_turn":
            if visible:
                return "The provider paused generation. The partial answer is shown above.", None
            return "The provider paused generation. No continuation was requested.", Status.FAILED
        if reason == "failed" or state.failed:
            if visible:
                return "The provider reported an error after returning partial text.", None
            return "The provider reported that the request failed. Please retry.", Status.UNAVAILABLE
        if state.malformed or reason == "unknown":
            if visible:
                return "Some response blocks were unreadable. The available text is shown.", None
            return "Unexpected provider response format. Check Diagnostics for request metadata.", Status.EMPTY
        if visible and reason in ("incomplete", "FINISH_REASON_UNSPECIFIED"):
            return "The provider did not confirm completion. The available text is shown.", None
        if reason not in (None, "end_turn", "STOP", "completed", "incomplete"):
            if visible:
                return "Generation stopped early. The available text is shown.", None
            return "Generation stopped without visible text. Check Diagnostics for details.", Status.EMPTY
        if visible:
            return "", None
        if state.thought:
            return "The model returned reasoning without a visible answer. Try another question or model.", Status.EMPTY
        if reason == "end_turn":
            return "The model ended its turn without visible text.", Status.EMPTY
        if reason == "incomplete":
            return "The provider returned an incomplete response without text.", Status.EMPTY
        return "The provider returned an empty response.", Status.EMPTY


def parse(protocol, result, details=None):
    details = details or current_diag.get() or Diagnostics("", "")
    extraction = Visible(details).extract(protocol, result)
    return extraction


def request_options():
    return current_options.get() or {}


@dataclass
class UsageTracker:
    active_provider: str | None = None
    active_model: str | None = None
    last_provider: str | None = None
    last_model: str | None = None
    last_duration: float | None = None
    last_input_tokens: int | None = None
    last_output_tokens: int | None = None
    total_input_tokens: int | None = None
    total_output_tokens: int | None = None
    successful_requests: int = 0
    failed_requests: int = 0
    last_status: int | None = None
    last_stop_reason: str | None = None
    last_outcome: str | None = None
    last_request_at: str | None = None

    by_provider: dict = field(default_factory=dict)
    latest: dict = field(default_factory=dict)

    def set_active(self, provider, model=None):
        self.active_provider = provider
        self.active_model = model

    def record(self, details, ok):
        if details is None or details.operation != "Request":
            return
        self.latest[details.provider] = details
        totals = self.by_provider.setdefault(details.provider, [0, 0, None, None])
        totals[0 if ok else 1] += 1
        for i, value in enumerate((details.input_tokens, details.output_tokens), 2):
            if value is not None:
                totals[i] = (totals[i] or 0) + value
        if ok:
            self.successful_requests += 1
        else:
            self.failed_requests += 1
        self.last_provider = details.provider
        self.last_model = details.model
        self.last_duration = details.duration
        self.last_status, self.last_stop_reason = details.http_status, details.stop
        self.last_input_tokens, self.last_output_tokens = details.input_tokens, details.output_tokens
        if details.input_tokens is not None:
            self.total_input_tokens = (self.total_input_tokens or 0) + details.input_tokens
        if details.output_tokens is not None:
            self.total_output_tokens = (self.total_output_tokens or 0) + details.output_tokens
        self.last_outcome = details.outcome
        self.last_request_at = details.timestamp

    @staticmethod
    def text(value):
        return "Unavailable" if value is None else str(value)

    def summary_items(self):
        active = self.latest.get(self.active_provider)
        status = active.http_status if active else self.last_status
        duration = active.duration if active else self.last_duration
        return [
            ("Active AI provider", self.text(self.active_provider)),
            ("Active model", self.text(self.active_model)),
            ("Last request duration",
             f"{duration:.2f} s" if duration is not None else "Unavailable"),
            ("Last input tokens", self.text(active.input_tokens if active else self.last_input_tokens)),
            ("Last output tokens", self.text(active.output_tokens if active else self.last_output_tokens)),
            ("Total session input tokens", self.text(self.total_input_tokens)),
            ("Total session output tokens", self.text(self.total_output_tokens)),
            ("Successful requests", str(self.successful_requests)),
            ("Failed requests", str(self.failed_requests)),
            ("Last response status", self.text(status)),
            ("Last stop reason", self.text(active.stop if active else self.last_stop_reason)),
        ]

    def summary_text(self):
        lines = [f"{label}: {value}" for label, value in self.summary_items()]
        for provider, (ok, failed, inputs, outputs) in self.by_provider.items():
            lines.append(f"{provider} · {ok} succeeded, {failed} failed\n"
                         f"Reported tokens · in {self.text(inputs)} / out {self.text(outputs)}")
        return "\n".join(lines)
