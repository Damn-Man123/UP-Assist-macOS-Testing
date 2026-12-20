"""Untrusted listing metadata is descriptive. Only completed requests verify capability."""
from dataclasses import dataclass
from decimal import Decimal, DecimalException
import re
import time

from .registry import GO, ZEN, ROUTER, OLLAMA, NATIVE, REGISTRY, identifier
from .status import Status, Problem

TTL = 3600
MAX_MODELS = 1024
FREE = "Free Models Only"
LOW = "Lowest Cost"
FAST = "Fastest Response"
BEST = "Best Quality"
MODES = ("Auto (Recommended)", BEST, FAST, LOW, FREE, "Manual Selection")
STATES = {
    Status.INVALID: "Authentication failed", Status.AUTH: "Authentication failed",
    Status.DENIED: "Restricted", Status.RATE: "Rate limited", Status.BILLING: "Quota exhausted",
    Status.QUOTA: "Quota exhausted", Status.QUOTA_EXHAUSTED: "Quota exhausted",
    Status.MODEL_UNAVAILABLE: "Unsupported", Status.API_VERSION: "Unsupported",
    Status.UNSUPPORTED_IMAGE: "Text only", Status.SUBSCRIPTION: "Restricted",
}


def mapping(value):
    return value if isinstance(value, dict) else {}


def positive(value):
    return value if type(value) is int and 0 < value <= 100_000_000 else None


def flag(value):
    if isinstance(value, dict):
        value = value.get("supported")
    return value if type(value) is bool else None


def rates(a, b, factor=1):
    try:
        if any(not re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,18})?(?:[Ee][+-]?[0-9]{1,2})?", str(v)) for v in (a,b)):
            return None
        pair = tuple(Decimal(str(v)) * factor for v in (a, b))
        if all(x.is_finite() and 0 <= x <= 10_000_000 and -18 <= x.as_tuple().exponent <= 8 for x in pair):
            return pair
    except (DecimalException, ValueError, OverflowError):
        pass
    return None


@dataclass(frozen=True)
class Model:
    name: str
    vision: bool | None
    text: bool | None = None
    output_limit: int | None = None
    context_limit: int | None = None
    deprecated: bool = False
    reasoning: bool | None = None
    cost: float | None = None
    protocol: str = ""
    streaming: bool | None = None
    effort: tuple = ()
    prices: tuple | None = None
    state: str = "Available"
    verified: float = 0
    image_verified: bool = False
    stream_verified: bool = False
    input_limit: int | None = None

    @property
    def label(self):
        if self.text is True and self.vision is True:
            return "Text + images"
        return {True: "Images supported", False: "No images", None: "Images unconfirmed"}[self.vision]

    @property
    def free(self):
        return self.prices == (0, 0)

    @property
    def usable(self):
        return not self.deprecated and self.text is not False and self.state not in {
            "Restricted", "Unsupported", "Deprecated"}

    def description(self):
        verified = time.strftime("%Y-%m-%d %H:%M", time.localtime(self.verified)) if self.verified else ""
        status = [self.state, "Verified " + verified if verified else "Unverified",
                  "Vision supported" if self.vision else "Text only" if self.vision is False else "Vision unknown"]
        if self.image_verified:
            status.append("Image verified")
        status.append("Stream verified" if self.stream_verified else
                      {True: "Streaming advertised", False: "No streaming", None: "Streaming unknown"}[self.streaming])
        if self.reasoning:
            status.append(("Reasoning " + ", ".join(self.effort)).strip())
        for label, value in (("Context", self.context_limit), ("Input", self.input_limit), ("Output", self.output_limit)):
            if value:
                status.append(f"{label} {value:,}")
        status.append(f"USD per 1M tokens (in / out) {self.prices[0]:f} / {self.prices[1]:f}"
                      if self.prices else "Price unknown")
        return " · ".join(status)


def metadata(service, row):
    """Normalize only explicit fields. Never follow catalog-supplied URLs."""
    name = row.get("id") or row.get("model") or row.get("name")
    if not identifier(name):
        return None
    caps, limits = mapping(row.get("capabilities")), mapping(row.get("limit"))
    modes = mapping(row.get("modalities") or row.get("architecture"))
    inputs = row.get("input_modalities") or modes.get("input_modalities") or modes.get("input")
    outputs = row.get("output_modalities") or modes.get("output_modalities") or modes.get("output")
    text, vision = flag(caps.get("text_input")), flag(caps.get("image_input", caps.get("vision")))
    if isinstance(inputs, list) and inputs:
        modes_in = {str(x).lower() for x in inputs}
        text = "text" in modes_in
        vision = bool(modes_in & {"image", "image/png"})
    if isinstance(outputs, list) and outputs and "text" not in [str(x).lower() for x in outputs]:
        return None
    kind = row.get("type")
    if (text is False or flag(caps.get("completion_chat")) is False or
            kind in ("embedding", "image", "video", "audio", "moderation", "rerank", "decision", "speech", "transcription") or
            re.search(r"(^|[-/_.])(embeddings?|embed|rerank|whisper|tts|moderation|transcribe|asr)([-/_.:]|$)", name, re.I)):
        return None
    if kind in ("chat", "llm") or flag(caps.get("completion_chat")):
        text = True
    state = "Available"
    if row.get("accessible") is False or row.get("restricted") is True:
        state = "Restricted"
    if row.get("available") is False or row.get("active") is False or row.get("state") in ("unavailable", "disabled"):
        state = "Temporarily unavailable"
    if (row.get("deprecated") is True or row.get("retired") is True or
            row.get("state") in ("deprecated", "retired") or row.get("lifecycle") in ("deprecated", "retired")):
        state = "Deprecated"
    protocol = REGISTRY[service].protocol
    prices = None
    if service in (ZEN, GO):
        if kind != "chat":
            return None
        api = mapping(row.get("api"))
        protocol = next(iter(api), "") if len(api) == 1 else ""
        if (protocol not in NATIVE or mapping(api[protocol]).get("base_url") !=
                REGISTRY[service].root + NATIVE[protocol]):
            state = "Unsupported"
        cost = mapping(row.get("cost"))
        price = mapping(cost.get("text"))
        pair = rates(mapping(price.get("input")).get("price"), mapping(price.get("output")).get("price"))
        if service == ZEN:
            if not pair or pair == (0, 0) or name.endswith("-free") or row.get("free") is True:
                state = "Restricted"
            elif not cost.get("multipliers") and set(cost) == {"text"}:
                prices = pair
    if service == ROUTER:
        pricing = mapping(row.get("pricing"))
        # Do not assume zero token rates cover request, image or reasoning charges.
        if all(k in ("prompt", "completion") or (k == "overrides" and v == [])
               or rates(v, 0) == (0, 0) for k, v in pricing.items()):
            prices = rates(pricing.get("prompt"), pricing.get("completion"), 1_000_000)
        endpoints = row.get("endpoints")
        if isinstance(endpoints, list) and endpoints and not any(str(e).endswith("/chat/completions") for e in endpoints):
            state = "Unsupported"
    if service == OLLAMA:
        if row.get("remote_host") or row.get("remote_model") or re.search(r"[:\-]cloud(?:$|[-:])", name, re.I):
            return None
        flags = row.get("capabilities")
        if isinstance(flags, list) and flags:
            if "completion" not in flags:
                return None
            text, vision = True, "vision" in flags
    reasoning = caps.get("reasoning")
    efforts = mapping(reasoning).get("effort") or mapping(reasoning).get("allowed_options")
    effort = tuple(x for x in efforts if x in ("none", "minimal", "low", "medium", "high", "xhigh", "max", "on", "off")) if isinstance(efforts, list) else ()
    params = row.get("supported_parameters")
    reason = True if effort else flag(reasoning)
    if isinstance(params, list) and any(x in params for x in ("reasoning", "reasoning_effort")):
        reason = True
    return Model(name, vision, text,
                 positive(limits.get("output") or row.get("max_completion_tokens") or
                          mapping(row.get("top_provider")).get("max_completion_tokens") or row.get("max_output_tokens")),
                 positive(limits.get("context") or row.get("context_length") or row.get("context_window") or
                          row.get("max_context_length")), state == "Deprecated", reason,
                 float(sum(prices)) if prices else None, protocol,
                 flag(caps.get("streaming", row.get("streaming"))), effort, prices, state,
                 input_limit=positive(limits.get("input")))


def catalog(service, rows, key="", manual=""):
    found = {}
    for row in rows:
        if not isinstance(row, dict) or (key and key in str(row)):
            continue
        model = metadata(service, row)
        if model:
            found[model.name] = model
        if len(found) >= MAX_MODELS:
            break
    if manual and manual in found and not found[manual].usable:
        raise Problem("That model is restricted, deprecated or unsupported. Choose an eligible ID.", Status.DENIED)
    if manual and manual not in found:
        if service in (ZEN, GO, OLLAMA):
            raise Problem("That ID is absent from the eligible catalog. Refresh or select a listed model.", Status.DENIED)
        if not identifier(manual) or (key and key in manual):
            raise Problem("Enter a valid model ID without credentials.")
        found[manual] = Model(manual, None, protocol=REGISTRY[service].protocol, state="Unverified")
    if not any(m.usable and m.state != "Temporarily unavailable" for m in found.values()):
        if any(m.state == "Temporarily unavailable" for m in found.values()):
            raise Problem("No chat models currently available. Refresh later.", Status.UNAVAILABLE)
        if any(m.state == "Unsupported" for m in found.values()):
            raise Problem("This catalog requires an unsupported API protocol.", Status.API_VERSION)
        raise Problem("No eligible chat models. Check access or enter a supported model ID.", Status.DENIED)
    return list(found.values())
