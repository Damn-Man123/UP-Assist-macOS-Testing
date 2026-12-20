"""HTTP adapters. Discovery never generates text. Catalog entries cannot supply URLs."""
import asyncio
import base64
import json
import re
import time

import httpx

from . import VERSION
from .catalog import catalog, mapping
from .providers_constants import OPEN, CLAUDE, GEMINI
from .registry import (CHAT, GEN, GO, LM, LOCAL, MSG, NATIVE, OLLAMA, RESP, ROUTER,
                       ZEN, identifier)
from .responses import current_diag, parse, request_options
from .status import Problem, Status


def headers(profile, key, options):
    spec = profile.spec
    result = {"User-Agent": "UP-Assist/" + VERSION}
    if key:
        result[spec.header] = ("Bearer " if spec.header == "Authorization" else "") + key
    if profile.service == CLAUDE:
        result["anthropic-version"] = "2023-06-01"
    if profile.service == GO and options.get("conversation"):
        result["x-opencode-session"] = options["conversation"]
    return result


async def checked(response, listing=False):
    from .providers import _response_error
    diag = current_diag.get()
    if diag:
        diag.record_http(response)
    if response.status_code == 200:
        return
    await response.aread()
    if 300 <= response.status_code < 400:
        raise Problem("Redirect refused. Check the exact service base URL.", Status.ENDPOINT)
    if response.status_code in (404, 405) and (listing or "model" not in response.text.lower()):
        raise Problem("Endpoint not found. Check the base URL and API version.", Status.ENDPOINT)
    raise _response_error(response.status_code, response.text, response)


async def listing(http, profile, key, manual):
    spec, service = profile.spec, profile.service
    if not spec.listing or (manual and request_options().get("manual_only")):
        if not manual or service in (ZEN, GO, OLLAMA):
            raise Problem("Enter the exact model ID from your provider.")
        return catalog(service, [], key, manual)
    url = spec.listing if service in (ZEN, GO) else spec.root + spec.listing
    # Native LM Studio metadata includes vision and reasoning. Older servers
    # expose just the compatible list. Never change origin or retry a denial.
    if service == LM and spec.root.endswith("/v1"):
        response = await http.get(spec.root[:-3] + "/api/v1/models")
        if response.status_code in (404, 405):
            response = await http.get(url)
    else:
        response = await http.get(url)
    await checked(response, True)
    data = response.json()
    if service in (ZEN, GO):
        slug = "opencode-go" if service == GO else "opencode"
        if slug not in mapping(data):
            if service == GO:
                raise Problem("No Go access listed. Check your workspace subscription and Models read access.",
                              Status.SUBSCRIPTION)
            raise Problem("No OpenCode paid catalog. Check workspace access.", Status.DENIED)
        rows = list(mapping(mapping(data[slug]).get("models")).values())
    elif isinstance(data, list):
        rows = data
    else:
        rows = mapping(data).get("data", mapping(data).get("models"))
    if not isinstance(rows, list):
        raise Problem("Expected a model list. Check the API base URL and protocol.", Status.ENDPOINT)
    if service == LM:
        for row in rows:
            if mapping(row).get("type") == "llm" and row.get("key"):
                row["id"] = row["key"]
    if service == OLLAMA:
        # Only ask for metadata, never pull models or load them for test completions.
        for row in rows[:32]:
            name = mapping(row).get("model") or mapping(row).get("name")
            if identifier(name):
                info = await http.post(spec.root + "/show", json={"model": name})
                if info.status_code == 200:
                    doc = mapping(info.json())
                    row.update({k: doc[k] for k in ("capabilities", "remote_model", "remote_host") if k in doc})
                    for k, v in mapping(doc.get("model_info")).items():
                        if k.endswith(".context_length"):
                            row["context_length"] = v
    return catalog(service, rows, key, manual)


def request(profile, model, history, prompt, image, limit, stream, options):
    from .providers import SYSTEM, payload
    spec = profile.spec
    protocol, root = spec.protocol, spec.root
    entry = options.get("entry")
    if not identifier(model) or (entry and (entry.name != model or not entry.usable)):
        raise Problem("Select an eligible model.", Status.MODEL_UNAVAILABLE)
    if entry and image and entry.vision is False:
        raise Problem("Choose a model with image input.", Status.UNSUPPORTED_IMAGE)
    if profile.service in (ZEN, GO):
        if not entry or entry.protocol not in NATIVE or entry.state == "Unverified":
            raise Problem("Refresh the Console catalog to confirm this model's protocol.", Status.API_VERSION)
        if profile.service == GO and not (options.get("coding") and options.get("conversation")):
            raise Problem("Go requires a coding conversation and an eligible plan.", Status.SUBSCRIPTION)
        protocol = entry.protocol
        root += NATIVE[protocol]
    if profile.service == GEMINI:
        root += "/v1beta"
    if protocol in (RESP, MSG):
        body = payload(OPEN if protocol == RESP else CLAUDE, model, history, prompt, image, limit)
        path = "/responses" if protocol == RESP else "/messages"
    elif protocol == GEN:
        if not re.fullmatch(r"[\w.-]+", model):
            raise Problem("Invalid Gemini model identifier.", Status.MODEL_UNAVAILABLE)
        source = payload(GEMINI, model, history, prompt, image, limit)
        parts = source["contents"][-1]["parts"]
        if image:
            parts[-1] = {"inlineData": {"mimeType": "image/png", "data": parts[-1]["inline_data"]["data"]}}
        path = "/models/" + model + (":streamGenerateContent?alt=sse" if stream else ":generateContent")
        body = dict(contents=source["contents"], systemInstruction={"parts": [{"text": SYSTEM}]},
                    generationConfig={"maxOutputTokens": limit})
    else:
        messages = [dict(role="system", content=SYSTEM)] + [dict(role=r, content=t) for r, t in history]
        user = dict(role="user", content=prompt)
        if image:
            b64 = base64.b64encode(image).decode("ascii")
            if protocol == LOCAL:
                user["images"] = [b64]
            else:
                user["content"] = [dict(type="text", text=prompt),
                                   dict(type="image_url", image_url=dict(url="data:image/png;base64," + b64))]
        body = dict(model=model, messages=messages + [user])
        if protocol == LOCAL:
            path = "/chat"
            body["options"] = {"num_predict": limit}
        else:
            path = "/chat/completions"
            body[spec.limit_field] = limit
            if profile.service == ROUTER:
                body["provider"] = {"allow_fallbacks": False}
                if entry and entry.prices:
                    body["provider"]["max_price"] = dict(prompt=float(entry.prices[0]),
                                                          completion=float(entry.prices[1]), request=0, image=0)
    if protocol != GEN:
        body["stream"] = stream
    return protocol, root + path, body


def first(data, field):
    values = data.get(field)
    return mapping(values[0]) if isinstance(values, list) and values else {}


def visible(protocol, data):
    if protocol == CHAT:
        choice = first(data, "choices")
        if choice.get("index", 0) != 0:
            return ""
        return mapping(choice.get("delta") or choice.get("message")).get("content")
    if protocol == LOCAL:
        return mapping(data.get("message")).get("content")
    if protocol == GEN:
        candidate = first(data, "candidates")
        if candidate.get("index", 0) == 0:
            return "".join(p["text"] for p in mapping(candidate.get("content")).get("parts", [])
                           if isinstance(mapping(p).get("text"), str) and not p.get("thought"))
    if protocol == MSG and data.get("type") == "content_block_delta":
        delta = mapping(data.get("delta"))
        if delta.get("type") == "text_delta":
            return delta.get("text")
    if protocol == RESP and data.get("type") in ("response.output_text.delta", "response.refusal.delta"):
        return data.get("delta")
    return ""


def completed(protocol, data):
    if protocol == CHAT:
        finish = first(data, "choices").get("finish_reason")
        usage = mapping(data.get("usage"))
        data = dict(output_text=visible(protocol, data),
                    status={"length": "incomplete", "stop": "completed"}.get(finish, "failed"),
                    usage=dict(input_tokens=usage.get("prompt_tokens"), output_tokens=usage.get("completion_tokens")))
        protocol = RESP
    if protocol == LOCAL:
        data = dict(output_text=visible(protocol, data),
                    status="incomplete" if data.get("done_reason") == "length" or not data.get("done") else "completed",
                    usage=dict(input_tokens=data.get("prompt_eval_count"), output_tokens=data.get("eval_count")))
        protocol = RESP
    return parse({GEN: "gemini", MSG: "anthropic", RESP: "openai"}[protocol], data)


def embedded_error(data):
    error = data.get("error")
    if error:
        from .providers import _response_error
        code = mapping(error).get("code")
        raise _response_error(code if type(code) is int else 400, json.dumps(error))


async def events(response, ndjson):
    pending = []
    async for line in response.aiter_lines():
        if ndjson:
            if line.strip():
                yield json.loads(line)
        elif line.startswith("data:"):
            pending.append(line[5:].lstrip())
        elif not line and pending:
            raw = "\n".join(pending)
            pending.clear()
            if raw == "[DONE]":
                return
            yield json.loads(raw)
    if pending and pending != ["[DONE]"]:
        yield json.loads("\n".join(pending))


async def streamed(response, protocol, key, options):
    chunks, usage = [], {}
    stop = final = None
    last = 0
    diag = current_diag.get()
    interrupted = False
    try:
        async for data in events(response, protocol == LOCAL):
            if not isinstance(data, dict):
                raise ValueError
            embedded_error(data)
            kind = data.get("type")
            if protocol == RESP and kind in ("response.completed", "response.incomplete", "response.failed"):
                final = mapping(data.get("response"))
                stop = final.get("status")
            elif protocol == MSG:
                usage.update(mapping(mapping(data.get("message")).get("usage")))
                usage.update(mapping(data.get("usage")))
                stop = mapping(data.get("delta")).get("stop_reason") or stop
            elif protocol == GEN:
                stop = first(data, "candidates").get("finishReason") or stop
                usage.update(mapping(data.get("usageMetadata")))
            elif protocol == CHAT:
                stop = first(data, "choices").get("finish_reason") or stop
                usage.update(mapping(data.get("usage")))
            elif protocol == LOCAL and data.get("done"):
                stop = data.get("done_reason") or "stop"
                usage = data
            part = visible(protocol, data)
            if isinstance(part, str) and part:
                chunks.append(part)
                options["received"] = True
                if options.get("progress") and time.monotonic() - last >= .08:
                    last = time.monotonic()
                    preview = "".join(chunks)
                    if key:
                        # Hold any suffix that could be a split credential until the next event.
                        preview = preview.replace(key, "[redacted]")
                        for n in range(min(len(key)-1, len(preview)), 0, -1):
                            if preview.endswith(key[:n]):
                                preview = preview[:-n]
                                break
                    options["progress"](preview[-8000:])
    except (httpx.HTTPError, ValueError, TypeError, Problem, asyncio.CancelledError):
        if not chunks:
            raise
        interrupted = True
    text = "".join(chunks)
    if protocol == RESP:
        result = final if final and final.get("output") else dict(output_text=text, status=stop, usage=mapping(final).get("usage"))
    elif protocol == MSG:
        result = dict(content=[dict(type="text", text=text)], stop_reason=stop, usage=usage)
    elif protocol == GEN:
        result = dict(candidates=[dict(content=dict(parts=[dict(text=text)]), finishReason=stop)], usageMetadata=usage)
    elif protocol == LOCAL:
        result = dict(message=dict(content=text), done=bool(stop), done_reason=stop,
                      prompt_eval_count=usage.get("prompt_eval_count"), eval_count=usage.get("eval_count"))
    else:
        result = dict(choices=[dict(message=dict(content=text), finish_reason=stop)], usage=usage)
    extraction = completed(protocol, result)
    if diag and extraction.text and (interrupted or not stop):
        diag.notice = "Stream interrupted. Partial text kept. Continue only if you want a new request."
        diag.completeness, diag.continuable, diag.outcome = "Partial", True, "Answer with notice"
    options["streamed"] = bool(stop and not interrupted)
    return extraction


async def invoke(profile, key, model, history, prompt, image, limit, transport=None):
    from .providers import _timeout, provider_problem
    options = request_options()
    diag = current_diag.get()
    try:
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=_timeout(),
                                     headers=headers(profile, key, options), transport=transport) as http:
            if not model:
                return await listing(http, profile, key, options.get("manual", ""))
            if profile.service == OLLAMA:
                # A local daemon can also proxy remote models. Recheck before sending private data.
                info = await http.post(profile.spec.root + "/show", json={"model": model})
                await checked(info)
                doc = info.json()
                if (not isinstance(doc, dict) or doc.get("remote_model") or doc.get("remote_host")
                        or re.search(r"[:\-]cloud(?:$|[-:])", model, re.I)):
                    raise Problem("Choose an installed local Ollama model. Cloud routing is disabled.", Status.DENIED)
            stream = options.get("stream", True) and getattr(options.get("entry"), "streaming", None) is not False
            protocol, url, body = request(profile, model, history, prompt, image, limit, stream, options)
            async with http.stream("POST", url, json=body) as response:
                await checked(response)
                ct = response.headers.get("content-type", "")
                if "text/event-stream" in ct or ("ndjson" in ct and protocol == LOCAL):
                    extraction = await streamed(response, protocol, key, options)
                else:
                    await response.aread()
                    data = response.json()
                    if not isinstance(data, dict):
                        raise ValueError
                    embedded_error(data)
                    extraction = completed(protocol, data)
                if not extraction.text:
                    raise Problem(extraction.notice or "No visible text.", extraction.category or Status.EMPTY)
                return extraction.text.replace(key, "[redacted]") if key else extraction.text
    except httpx.ConnectError:
        if profile.spec.local:
            raise Problem("Local server offline. Start it and check the loopback port.", Status.LOCAL) from None
        raise Problem("Connection failed. Check internet access, the address and TLS certificate.", Status.NETWORK) from None
    except (ValueError, TypeError, KeyError, AttributeError):
        raise Problem("Unexpected API response. Check the base URL and supported protocol.", Status.API_VERSION) from None
    except httpx.HTTPError as exc:
        raise provider_problem(exc) from None
    finally:
        if diag and diag.request_id and key and key in diag.request_id:
            diag.request_id = None
