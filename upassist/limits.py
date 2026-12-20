"""Response length profiles and provider/model output-limit compatibility."""
import re

from .providers_constants import CLAUDE, GEMINI, OPEN

RESPONSE_LIMITS = {
    "Economy": 4096,
    "Balanced": 8192,
    "Advanced": 16384,
    "Extended": 32768,
}
DEFAULT_LIMIT = "Balanced"
LIMIT_ORDER = tuple(RESPONSE_LIMITS)


def limit_label(name):
    return f"{name} — {RESPONSE_LIMITS[name]:,} tokens"


def limit_name(value):
    if isinstance(value, str):
        for name in RESPONSE_LIMITS:
            if name.lower() == value.strip().lower():
                return name
    return DEFAULT_LIMIT


def requested_tokens(value=None):
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return RESPONSE_LIMITS[limit_name(value)]


def model_output_cap(provider, model, advertised=None):
    """Conservative provider/model cap. Advertised metadata wins when present."""
    if isinstance(advertised, int) and not isinstance(advertised, bool) and advertised > 0:
        return advertised
    name = re.sub(r"^models/", "", str(model or "").lower())
    if provider == CLAUDE:
        if "opus-4" in name:
            return 32000
        if "sonnet-4" in name or "haiku-4" in name or "3-7" in name or "3.7" in name:
            return 64000
        if "3-5" in name or "3.5" in name:
            return 8192
        if name.startswith("claude-3-") or "claude-3-" in name:
            return 4096
        return 8192
    if provider == OPEN:
        if name.startswith("gpt-5") or "gpt-5-" in name:
            return 128000
        if name.startswith("gpt-4.1") or "gpt-4.1" in name:
            return 32768
        if "gpt-4o" in name or "chatgpt-4o" in name:
            return 16384
        if re.match(r"o[134](?:-|$)", name) or re.search(r"/o[134](?:-|$)", name):
            return 100000
        if "gpt-4-turbo" in name:
            return 4096
        if name.startswith("gpt-3.5"):
            return 4096
        return 16384
    if provider == GEMINI:
        if "gemini-3" in name or "gemini-2.5" in name:
            return 65536
        if "gemini-2.0" in name or "gemini-1.5" in name:
            return 8192
        return 8192
    return 8192


def effective_limit(provider, model, requested=None, advertised=None):
    """Return (tokens, clamped, cap). Never exceeds the user's selected profile."""
    wanted = requested_tokens(requested)
    cap = model_output_cap(provider, model, advertised)
    return min(wanted, cap), wanted > cap, cap


def shares_reasoning_budget(provider, model):
    """Providers that count hidden reasoning against the visible output allowance."""
    name = str(model or "").lower()
    if provider == OPEN and (re.match(r"o[134](?:-|$)", name) or "gpt-5" in name):
        return True
    if provider == GEMINI and ("gemini-2.5" in name or "gemini-3" in name or "thinking" in name):
        return True
    if provider == "Anthropic Claude" and "thinking" in name:
        return True
    return False
