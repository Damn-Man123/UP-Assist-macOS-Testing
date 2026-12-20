"""Rank within a single profile. Recover only after definitive pre-generation rejection."""
import asyncio
from decimal import Decimal
import time

from .catalog import BEST, FAST, FREE, LOW
from .model_selection import scored_models
from .providers import provider_problem
from .responses import current_diag, request_options
from .status import Status


def within_budget(model, mode, ceiling):
    if mode == FREE and not model.free:
        return False
    if mode == LOW and not model.prices:
        return False
    return ceiling is None or bool(model.prices and max(model.prices) <= Decimal(str(ceiling)))


def fits(model, inputs, output):
    return ((not model.input_limit or inputs <= model.input_limit)
            and (not model.context_limit or inputs + min(model.output_limit or output, output) <= model.context_limit))


def rank(identity, models, health, mode, ceiling, image, complexity, inputs, output):
    candidates = [m for m in models if m.usable and m.state != "Temporarily unavailable"
                  and within_budget(m, mode, ceiling) and fits(m, inputs, output)]
    scores = scored_models(identity, candidates, health, image, complexity)
    for item in scores:
        model = item["model"]
        previous = health.get(identity, {}).get(model.name, {})
        # Quality is a heuristic, never a claimed benchmark.
        score = item["score"]
        if mode == BEST:
            score += 4 * bool(model.reasoning) + min(3, (model.context_limit or 0) / 100000)
        if not image and model.vision and model.prices:
            score -= .2
        if model.prices:
            score += 1 / (1 + float(sum(model.prices)))
        primary = 0
        if mode == FAST:
            primary = previous.get("latency") or float("inf")
        if mode == LOW:
            primary = model.prices[0] * inputs + model.prices[1] * min(output, model.output_limit or output)
        item["order"] = (bool(item["cooldown_left"]), primary, -score, model.name)
    return [item["model"] for item in sorted(scores, key=lambda i: i["order"])]


def alternatives(current, ranked, health, image, count):
    if not current.prices or not count:
        return []
    # Token rates alone cannot bound extra image charges or differing tokenization.
    # Automatic replays are confined to explicitly zero-priced routes.
    return [m for m in ranked if m.name != current.name and m.free
            and m.text is True and (not image or m.vision is True)
            and health.get(m.name, {}).get("cooldown_until", 0) <= time.time()][:count]


async def execute(fn, args):
    options = request_options()
    choices = list(options.get("alternatives", ()))[:2]
    diag = current_diag.get()
    while True:
        try:
            return await fn(*args)
        except Exception as exc:
            issue = provider_problem(exc)
            if (not choices or options.get("received") or (diag and (diag.visible or diag.output_tokens))
                    or issue.retry_after or issue.scope != "model"
                    or issue.category not in (Status.MODEL_UNAVAILABLE, Status.UNSUPPORTED_IMAGE,
                                              Status.DENIED, Status.RATE, Status.API_VERSION)
                    or not diag or diag.http_status not in (400, 403, 404, 410, 422, 429)):
                raise
            target = choices.pop(0)
            attempts = options.setdefault("attempts", [])
            attempts.append((args[2], issue.category))
            await asyncio.sleep(.4 * 2 ** (len(attempts) - 1))
            args = (*args[:2], target.name, *args[3:])
            options.update(entry=target, advertised=target.output_limit)
            diag.model = target.name
            diag.http_status = diag.request_id = None
            diag.notice = ""
