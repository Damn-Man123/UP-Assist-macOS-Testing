"""Provider-independent model ranking, health history and failure diagnosis."""
import math
import re
import time
from dataclasses import dataclass

from .status import Status

AUTO_LABEL = "Auto (Recommended)"
MAX_ENTRIES = 100
MAX_COUNTER = 1_000_000
MODEL_NAME = re.compile(r"^[A-Za-z0-9._:/-]{1,200}$")
HEALTH_KEYS = frozenset({"successes", "failures", "consecutive_failures", "last_success",
                         "last_failure", "cooldown_until", "no_image", "reason"})
COOLDOWN_REASONS = frozenset({"API Compatibility Error", "Service Overloaded", "MODEL_UNAVAILABLE", "DENIED", "UNSUPPORTED_IMAGE", "UNAVAILABLE",
                              "RATE", "TIMEOUT", "EMPTY", "OUTPUT_LIMIT", "FAILED",
                              "Request Failed", "Model Unavailable", "Model Access Denied",
                              "Unsupported Image Input", "Provider Temporarily Unavailable",
                              "Rate Limit Exceeded", "Output Limit Reached", "Empty Response"})

CHEAP = ("flash-lite", "lite", "nano", "mini", "haiku", "small")
MID = ("flash", "sonnet", "instant", "turbo")
PREMIUM = ("pro", "opus", "max", "ultra", "heavy", "large")
PREVIEW = ("preview", "experimental", "exp-", "beta", "alpha", "rc-", "-rc")
UNSTABLE = ("deprecated", "legacy", "sunset", "retired")
SPECIALIZED = ("codex", "instruct", "coder", "embedding", "embed", "tts", "audio", "image-gen",
               "dall-e", "sora", "veo", "realtime", "moderation", "whisper", "search")


def version_key(name):
    matches = re.findall(r"(?<![a-z0-9])(\d{1,2})(?:[.-](\d{1,2}))?(?![0-9])", name.lower())
    values = []
    for major, minor in matches[:2]:
        values.extend((int(major), int(minor or 0)))
    return tuple(values)


def clean_name(value):
    if not isinstance(value, str):
        return None
    value = re.sub(r"^(?:models/)+", "", value.strip())
    return value if MODEL_NAME.fullmatch(value) else None


def _finite_number(value, default=0.0, maximum=None):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    if not math.isfinite(value) or value < 0:
        return default
    if maximum is not None and value > maximum:
        return maximum
    return value


def empty_health():
    return {}


def sanitize_health(raw, providers=None):
    """Allow only small, non-sensitive per-model counters and timestamps."""
    result = {}
    if not isinstance(raw, dict):
        return result
    for provider, models in raw.items():
        if not isinstance(provider, str) or (providers is not None and provider not in providers):
            continue
        if not isinstance(models, dict):
            continue
        clean = {}
        for name, entry in list(models.items())[:MAX_ENTRIES]:
            name = clean_name(name)
            if not name or not isinstance(entry, dict):
                continue
            item = {}
            for key in ("successes", "failures", "consecutive_failures"):
                value = entry.get(key)
                item[key] = int(value) if (type(value) is int and 0 <= value <= MAX_COUNTER) else 0
            for key in ("last_success", "last_failure", "cooldown_until"):
                value = entry.get(key)
                item[key] = _finite_number(value, 0.0, 10_000_000_000.0)
            item["latency"] = _finite_number(entry.get("latency"), 0, 180)
            item["no_image"] = entry.get("no_image") is True
            reason = entry.get("reason")
            item["reason"] = reason if isinstance(reason, str) and reason in COOLDOWN_REASONS else ""
            if any(item.values()):
                clean[name] = item
        if clean:
            result[provider] = clean
    return result


def health_entry(health, provider, model):
    return ((health or {}).get(provider) or {}).get(model) or {}


def _write_entry(health, provider, model, entry):
    # Drop idle zero entries so preferences stay compact.
    if any(v for k, v in entry.items() if k not in ("no_image", "reason")):
        health.setdefault(provider, {})[model] = entry


def record_success(health, provider, model, now=None, image=False, duration=None):
    now = time.time() if now is None else now
    entry = dict(health_entry(health, provider, model))
    if duration is not None and 0 < duration <= 180:
        last = entry.get("latency") or duration
        entry["latency"] = round(0.6 * last + 0.4 * duration, 3)
    entry["successes"] = min(MAX_COUNTER, int(entry.get("successes", 0)) + 1)
    entry["consecutive_failures"] = 0
    entry["last_success"] = float(now)
    entry["cooldown_until"] = 0.0
    if image:
        entry["no_image"] = False
    entry["reason"] = ""
    _write_entry(health, provider, model, entry)
    return entry


def cooldown_seconds(category, consecutive=1):
    name = category.value if isinstance(category, Status) else str(category)
    base = {
        Status.MODEL_UNAVAILABLE.value: 6 * 3600,
        Status.DENIED.value: 30 * 60,
        Status.UNSUPPORTED_IMAGE.value: 15 * 60,
        Status.API_VERSION.value: 1800,
        Status.OVERLOAD.value: 90,
        Status.UNAVAILABLE.value: 60,
        Status.TIMEOUT.value: 30,
        Status.RATE.value: 30,
        Status.EMPTY.value: 300,
        Status.FAILED.value: 60,
        "MODEL_UNAVAILABLE": 6 * 3600,
        "DENIED": 30 * 60,
        "UNSUPPORTED_IMAGE": 15 * 60,
        "UNAVAILABLE": 60,
        "TIMEOUT": 30,
        "RATE": 30,
        "EMPTY": 300,
        "FAILED": 60,
    }.get(name, 0)
    if not base:
        return 0
    return base * max(1, min(int(consecutive), 3))


def record_failure(health, provider, model, category, now=None, image=False, retry_after=None):
    now = time.time() if now is None else now
    entry = dict(health_entry(health, provider, model))
    entry["failures"] = min(MAX_COUNTER, int(entry.get("failures", 0)) + 1)
    consecutive = min(MAX_COUNTER, int(entry.get("consecutive_failures", 0)) + 1)
    entry["consecutive_failures"] = consecutive
    entry["last_failure"] = float(now)
    name = category.value if isinstance(category, Status) else str(category)
    entry["reason"] = name if name in COOLDOWN_REASONS else ""
    if image and name in (Status.UNSUPPORTED_IMAGE.value, "UNSUPPORTED_IMAGE"):
        entry["no_image"] = True
    seconds = max(cooldown_seconds(category, consecutive), retry_after or 0)
    if seconds:
        entry["cooldown_until"] = max(float(entry.get("cooldown_until", 0.0)), now + seconds)
    _write_entry(health, provider, model, entry)
    return entry


def _family(name):
    lower = name.lower()
    cheap = any(word in lower for word in CHEAP)
    premium = any(word in lower for word in PREMIUM)
    mid = any(word in lower for word in MID)
    if cheap:
        return "cheap"
    if premium:
        return "premium"
    if mid:
        return "mid"
    return "unknown"


def _economy_score(name):
    lower = name.lower()
    if "flash-lite" in lower or "lite" in lower:
        return 3.6
    if any(word in lower for word in ("nano", "mini", "haiku", "small")):
        return 3.0
    if "flash" in lower or "sonnet" in lower or "instant" in lower or "turbo" in lower:
        return 2.0
    if any(word in lower for word in PREMIUM):
        return 0.0
    return 1.2


def _latency_score(name):
    family = _family(name)
    lower = name.lower()
    score = {"cheap": 1.6, "mid": 0.9, "premium": 0.2, "unknown": 0.7}[family]
    if re.search(r"\bo[134](?:-|$)", lower) or "thinking" in lower or "reasoner" in lower:
        score -= 0.6
    return score


def _quality_score(name):
    family = _family(name)
    return {"cheap": 0.5, "mid": 1.0, "premium": 1.6, "unknown": 0.8}[family]


def _stability_penalty(name):
    lower = name.lower()
    penalty = 0.0
    if any(word in lower for word in PREVIEW):
        penalty -= 4.0
    if any(word in lower for word in UNSTABLE):
        penalty -= 8.0
    if any(word in lower for word in SPECIALIZED):
        penalty -= 2.5
    if any(word in lower for word in ("ft:", "fine-tun", "dated", "snapshot")):
        penalty -= 1.0
    return penalty


def scored_models(provider, models, health=None, needs_image=False, complexity=1, now=None):
    """Return scored compatible models. Incompatible/deprecated models are removed."""
    now = time.time() if now is None else now
    health = health or {}
    previous = health.get(provider) or {}
    scored = []
    for model in models:
        if getattr(model, "deprecated", False):
            continue
        if model.text is False:
            continue
        if needs_image and model.vision is False:
            continue
        entry = previous.get(model.name) or {}
        cooling = float(entry.get("cooldown_until", 0.0) or 0.0)
        if needs_image and entry.get("no_image") is True:
            continue
        lower = model.name.lower()
        score = 0.0
        score += _economy_score(model.name)
        score += _latency_score(model.name)
        score += _quality_score(model.name) * (0.5 + 0.75 * max(0, min(complexity, 2)))
        score += _stability_penalty(model.name)
        # Reliability and remembered successful requests.
        successes = int(entry.get("successes", 0))
        failures = int(entry.get("failures", 0))
        score += min(successes, 3) * 1.0
        score -= min(int(entry.get("consecutive_failures", 0)), 3) * 1.2
        score -= min(failures, 4) * 0.3
        if entry.get("last_success"):
            age = max(0, now - entry["last_success"])
            score += 2.5 / (1 + age / 86400)
        if entry.get("latency"):
            score += 1.5 / (1 + entry["latency"] / 4)
        if needs_image:
            score += 4.0 if model.vision is True else 0.4
        if model.text is True:
            score += 0.3
        if model.vision is True and not needs_image:
            score += 0.2
        # Capability hints from discovery metadata.
        advertised = getattr(model, "context_limit", None)
        if needs_image and advertised is not None and advertised < 32000:
            score -= 0.5
        # Mild preference for newer stable versions; never overrides stability.
        version = version_key(lower)
        if version:
            score += min(version[0] * 0.25 + (version[1] / 100.0 if len(version) > 1 else 0.0), 1.5)
        cooldown_left = cooling - now if cooling > now else 0.0
        if cooldown_left > 0:
            score -= 8.0
        scored.append({
            "model": model,
            "score": round(score, 4),
            "cooling_until": cooling if cooldown_left > 0 else 0.0,
            "cooldown_left": cooldown_left,
            "reasons": {
                "family": _family(model.name),
                "successes": successes,
                "failures": failures,
                "previously_successful": bool(entry.get("last_success")),
                "vision": model.vision,
            },
        })
    if scored and all(item["model"].cost is not None for item in scored):
        for item in scored:
            model = item["model"]
            item["score"] -= _economy_score(model.name)
            item["score"] += 4 / (1 + model.cost)
    scored.sort(key=lambda item: (
        item["cooldown_left"] > 0,
        -item["score"],
        item["model"].name,
    ))
    return scored


def choose_model(provider, models, health=None, needs_image=False, complexity=1, now=None):
    """Pick the best compatible model. Returns (model, cooling_fallback) or (None, False)."""
    scored = scored_models(provider, models, health, needs_image, complexity, now)
    if not scored:
        return None, False
    best = scored[0]
    cooling_fallback = best["cooldown_left"] > 0
    return best["model"], cooling_fallback


def recommend_model(provider, models, health=None, exclude=(), needs_image=False,
                    complexity=1, now=None):
    """Suggest the next suitable model without sending any request."""
    excluded = {exclude} if isinstance(exclude, str) else set(exclude or ())
    pool = [model for model in models if model.name not in excluded]
    scored = scored_models(provider, pool, health, needs_image, complexity, now)
    # Prefer models that are not cooling; if all are cooling, suggest the best one.
    return scored[0]["model"] if scored else None


@dataclass(frozen=True)
class Diagnosis:
    category: Status
    cause: str
    action: str
    recommended: str | None = None


def is_model_scoped(category):
    return category in (Status.MODEL_UNAVAILABLE, Status.DENIED, Status.UNSUPPORTED_IMAGE,
                        Status.EMPTY, Status.UNAVAILABLE, Status.OVERLOAD, Status.RATE, Status.API_VERSION)


def diagnose(category, provider, model, models, health=None, needs_image=False, complexity=1,
             now=None):
    texts = {
        Status.INVALID: ("The provider rejected the saved API key.",
                         "Paste a valid key and connect again. The draft and attachment were kept."),
        Status.AUTH: ("Authentication with the provider failed.",
                      "Check the account and key permissions, then reconnect."),
        Status.BILLING: ("The provider reports insufficient credits, quota or billing access.",
                         "Check billing and credits with your provider. Retrying will not fix billing."),
        Status.MODEL_UNAVAILABLE: ("The selected model is unavailable or deprecated.",
                                   "Choose another model; the question and screenshot were kept."),
        Status.DENIED: ("The provider denied access to this model.",
                        "Choose an accessible model or refresh the model list."),
        Status.UNSUPPORTED_IMAGE: ("The selected model does not accept image input.",
                                   "Choose an image-capable model or remove the screenshot."),
        Status.RATE: ("The provider rate limit or temporary quota was reached.",
                      "Wait for the limit window to reset before sending again."),
        Status.QUOTA: ("The provider daily quota was reached.",
                       "Wait for the quota to reset or check your provider plan."),
        Status.TIMEOUT: ("The provider did not answer before the request timeout.",
                         "Try again, use a narrower question, or choose a faster model."),
        Status.NETWORK: ("The network connection to the provider failed.",
                         "Check your network connection and retry."),
        Status.UNAVAILABLE: ("The provider is temporarily unavailable or overloaded.",
                             "Wait briefly and retry, or choose another model."),
        Status.OUTPUT_LIMIT: ("The output token budget was exhausted before a visible answer.",
                              "Increase the response limit in Settings or ask a narrower question."),
        Status.EMPTY: ("The provider returned no usable visible text.",
                       "Try another model or a simpler question. The draft was kept."),
        Status.CANCELLED: ("The request was cancelled locally.",
                           "Press Send to try again when ready."),
        Status.STORAGE: ("The operating-system credential store could not be accessed.",
                         "Check credential permissions and reconnect."),
        Status.FAILED: ("The request failed with a provider or request error.",
                        "Review the message, the response limit and the attachment."),
    }
    cause, action = texts.get(category, ("The request failed.", "Review the notice and retry."))
    recommended = None
    if is_model_scoped(category):
        candidate = recommend_model(provider, models, health, exclude=(model,),
                                    needs_image=needs_image, complexity=complexity, now=now)
        if candidate is not None:
            recommended = candidate.name
    return Diagnosis(category, cause, action, recommended)
