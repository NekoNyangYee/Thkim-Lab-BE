import json
import logging
import re
import time

import httpx

from ..services.prompts import CAPABILITY_INTRO, CONTINUATION_POLICY, CONTINUATION_REQUEST, GREETING, Mode, request_output_budget, prompt
from ..settings import LLM_CONNECT_TIMEOUT_MS, LLM_REQUEST_TIMEOUT_MS
from ..core.identity import identity_reply
from ..core.model_router import require_registered

logger = logging.getLogger("uvicorn.error").getChild("neko_inference")


class InputTooLong(ValueError):
    pass


class OutputLimitReached(Exception):
    pass


def request_timeout_seconds(model, messages, mode, account_limit, retries=0):
    cap = request_output_budget(model, messages, mode, None)
    total = cap * (1 + retries)
    if account_limit is not None:
        total = min(total, account_limit)
    # Pi measurements: roughly 15 prompt tokens/s and 3.8 generated tokens/s.
    # Allow a conservative prefill/generation duration for long requests.
    input_upper = min(model.context_size, 1024 + sum(16 + len(message["content"].encode("utf-8")) for message in messages))
    return max(LLM_REQUEST_TIMEOUT_MS / 1000, 30 + input_upper * (1 + retries) / 10 + total / 3)


def unique_object(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("duplicate JSON key")
    return result


def reject_constant(value):
    raise ValueError("non-JSON constant")


def parse_object(text):
    result = json.loads(text, object_pairs_hook=unique_object, parse_constant=reject_constant)
    if not isinstance(result, dict):
        raise ValueError("expected JSON object")
    if {"name", "arguments"} <= result.keys() or "tool_calls" in result:
        raise ValueError("unexpected function protocol")
    return result


def validate_json_reply(reply, request):
    obj = parse_object(reply)
    # Validate and restore the order when the request lists the keys explicitly.
    match = re.search(
        r"(?<![\w-])([A-Za-z_][\w-]*(?:\s*,\s*[A-Za-z_][\w-]*)+)\s*순서",
        request.replace("`", "").replace('"', ""),
    )
    if not match:
        return reply
    keys = [key.strip() for key in match[1].split(",")]
    if len(set(keys)) != len(keys) or set(keys) != obj.keys():
        raise ValueError("JSON keys differ from request")
    return json.dumps({key: obj[key] for key in keys}, ensure_ascii=False, allow_nan=False)


class OpenAIProvider:
    def __init__(self, client, model):
        self.client = client
        self.model = model
        self.url = str(model.base_url).rstrip("/")
        self.template = {"chat_template_kwargs": {"enable_thinking": False}} if model.disable_thinking else {}
        self.token_counts = {}
        self.supports_streaming = False

    async def count_tokens(self, messages):
        # Use an upper bound based on UTF-8 bytes for compatible servers without tokenizer endpoints.
        return 32 + sum(16 + len(message["content"].encode("utf-8")) for message in messages)

    async def context_limit(self):
        return self.model.context_size


class LlamaCppProvider(OpenAIProvider):
    async def context_limit(self):
        if not hasattr(self, "_context_limit"):
            limit = self.model.context_size
            root = self.url.removesuffix("/v1")
            response = await self.client.get(root + "/props")
            self.supports_streaming = True
            if response.is_success:
                props = response.json()
                actual = props.get("default_generation_settings", {}).get("n_ctx")
                self.supports_streaming = props.get("supports_streaming", True) is not False
                if type(actual) is int and actual > 0:
                    limit = min(limit, actual)
            elif response.status_code not in {404, 405, 501}:
                response.raise_for_status()
            self._context_limit = limit
        return self._context_limit

    async def count_tokens(self, messages):
        key = tuple((message["role"], message["content"]) for message in messages)
        if key in self.token_counts:
            return self.token_counts[key]
        root = self.url.removesuffix("/v1")
        template = await self.client.post(root + "/apply-template", json={"messages": messages, **self.template})
        template.raise_for_status()
        tokens = await self.client.post(root + "/tokenize", json={
            "content": template.json()["prompt"], "add_special": True, "parse_special": True,
        })
        tokens.raise_for_status()
        count = len(tokens.json()["tokens"]) + 16
        self.token_counts[key] = count
        return count


async def fit_context(provider, messages, system, max_tokens):
    latest = messages[-1]
    system_message = {"role": "system", "content": system}
    context_limit = await provider.context_limit()
    minimum = min(64, max_tokens)
    available = context_limit - await provider.count_tokens([system_message, latest])
    if available < minimum:
        raise InputTooLong
    history = messages[:-1]
    starts = [index for index, message in enumerate(history) if message["role"] == "user"] + [len(history)]
    newest = len(starts) - 1
    best = newest
    step = 1
    # Preserve the most recent complete turns and use the remaining space for output.
    # Grow the window gradually to avoid tokenizing an unbounded history.
    while best:
        older = max(0, newest - step)
        candidate = [system_message, *history[starts[older]:], latest]
        if await provider.count_tokens(candidate) + minimum > context_limit:
            break
        best = older
        step *= 2
    if best:
        low, high = older + 1, best
        while low < high:
            middle = (low + high) // 2
            candidate = [system_message, *history[starts[middle]:], latest]
            if await provider.count_tokens(candidate) + minimum <= context_limit:
                high = middle
            else:
                low = middle + 1
        best = low
    context = [system_message, *history[starts[best]:], latest]
    return context, min(max_tokens, context_limit - await provider.count_tokens(context))


async def sse_deltas(client, url, payload, usage=None, timings=None):
    finish = None
    has_text = False
    done = False
    async with client.stream("POST", url + "/chat/completions", json=payload) as response:
        response.raise_for_status()
        data = []
        async for line in response.aiter_lines():
            if line.startswith("data:"):
                data.append(line[5:].lstrip(" "))
                continue
            if line or not data:
                continue
            raw = "\n".join(data)
            data.clear()
            if raw == "[DONE]":
                done = True
                break
            event = json.loads(raw)
            if event.get("error"):
                raise ValueError("upstream error")
            if usage is not None and event.get("usage"):
                usage.update(event["usage"])
            if timings is not None and event.get("timings"):
                timings.update(event["timings"])
            for choice in event.get("choices", []):
                delta = choice.get("delta") or {}
                if delta.get("tool_calls") or delta.get("function_call"):
                    raise ValueError("unexpected function protocol")
                finish = choice.get("finish_reason") or finish
                if finish and finish not in {"stop", "length"}:
                    raise ValueError("unsupported finish reason")
                content = delta.get("content")
                if content:
                    has_text = has_text or bool(content.strip())
                    yield content
        if not has_text or not (done or finish):
            raise ValueError("incomplete stream")
        if finish == "length":
            yield None  # The upstream reached its output budget after yielding partial text.


async def stream_reply(messages, max_tokens, model, mode, cache_prompt=False):
    text = messages[-1]["content"]
    identity = identity_reply(text, model) if mode == Mode.GENERAL else None
    if identity:
        yield identity
        return
    policy = prompt(mode, text, compact=len(messages) == 1)
    if mode == Mode.GENERAL and len(messages) == 1:
        standalone = " ".join(text.split())
        if CAPABILITY_INTRO.fullmatch(standalone):
            policy = "THION(티온)이다. 가능한 기능: 문장 교정, 문서 정리, JSON 작성, 코드 설명. 두 가지를 한 문장으로 짧게 소개해. 인사·반복·마무리·이모지 생략."
        elif GREETING.fullmatch(standalone):
            policy = "너는 AI 어시스턴트 THION(티온)이다. 한국어로 자연스럽게 한 문장으로 인사해."
    system = "\n".join(filter(None, (policy, model.system_prompt)))
    if len(messages) > 1 and messages[-2]["role"] == "assistant" and CONTINUATION_REQUEST.fullmatch(text):
        system += "\n" + CONTINUATION_POLICY
    budget = request_output_budget(model, messages, mode, max_tokens)
    timeout = httpx.Timeout(request_timeout_seconds(model, messages, mode, max_tokens), connect=LLM_CONNECT_TIMEOUT_MS / 1000)
    async with httpx.AsyncClient(timeout=timeout, trust_env=False, headers=model.request_headers) as client:
        if model.shared_lora or model.lora_adapter_path:
            model = await require_registered(client, model)
        provider = (LlamaCppProvider if model.provider == "llamacpp" else OpenAIProvider)(client, model)
        context, budget = await fit_context(provider, messages, system, budget)
        payload = {
            "model": model.upstream_model,
            "messages": context,
            "max_tokens": budget,
            "temperature": model.temperature,
            "stream": True,
            **provider.template,
            **model.lora_parameters,
        }
        if mode == Mode.JSON and model.json_object:
            payload["response_format"] = {"type": "json_object"}
        if model.provider == "llamacpp":
            payload["cache_prompt"] = cache_prompt
            payload["ignore_eos"] = False
            payload["stream_options"] = {"include_usage": True}
        buffered = ""
        mode_checked = False
        truncated = False
        usage, timings = {}, {}
        before = time.monotonic()
        first_token_ms = None
        async for delta in sse_deltas(client, provider.url, payload, usage, timings):
            if delta is None:
                truncated = True
                continue
            if first_token_ms is None and delta.strip():
                first_token_ms = round((time.monotonic() - before) * 1000)
            if mode_checked:
                yield delta
                continue
            buffered += delta
            prefix = buffered.lstrip()
            # Hold structured replies until validated, including accidental tool envelopes.
            fence, newline, body = prefix.partition("\n")
            possible_object = (
                not prefix or prefix.startswith("{") or
                (not newline and any(opener.startswith(fence.lower()) for opener in ("```", "```json"))) or
                (newline and fence.lower() in {"```", "```json"} and (not body.strip() or body.lstrip().startswith("{")))
            )
            if mode != Mode.JSON and not possible_object:
                mode_checked = True
                yield buffered
                buffered = ""
        logger.info("neko_inference %s", json.dumps({"model": model.id, "output_budget": budget,
                     "input_tokens": usage.get("prompt_tokens"), "output_tokens": usage.get("completion_tokens"),
                     "cached_tokens": (usage.get("prompt_tokens_details") or {}).get("cached_tokens", timings.get("cache_n")),
                     "prompt_eval_ms": timings.get("prompt_ms"), "prompt_eval_tokens": timings.get("prompt_n"),
                     "first_token_ms": first_token_ms, "generation_ms": round((time.monotonic() - before) * 1000),
                     "truncated": truncated, "cache_requested": cache_prompt}, ensure_ascii=False))
        if buffered:
            candidate = buffered.strip()
            if candidate.startswith("```") and candidate.endswith("```") and "\n" in candidate:
                candidate = candidate.split("\n", 1)[1][:-3].strip()
            if mode == Mode.JSON:
                yield validate_json_reply(candidate, text)
                if truncated:
                    raise OutputLimitReached
                return
            if candidate.startswith("{"):
                parse_object(candidate)
            yield buffered
        if truncated:
            raise OutputLimitReached


# Private sentinel cannot be selected through a chat mode string.
OUTLINE = object()


async def outline_stream(messages, budget, model, usage):
    async with httpx.AsyncClient(timeout=120, trust_env=False, headers=model.request_headers) as client:
        model = await require_registered(client, model)
        provider = (LlamaCppProvider if model.provider == "llamacpp" else OpenAIProvider)(client, model)
        if await provider.count_tokens(messages) + budget > await provider.context_limit():
            raise InputTooLong
        payload = dict(model=model.upstream_model, messages=messages, temperature=0, stream=True,
                       max_tokens=budget, **provider.template, **model.lora_parameters)
        if model.provider == "llamacpp":
            payload.update(cache_prompt=False, repeat_penalty=1.05, stream_options={"include_usage": True})
        async for part in sse_deltas(client, provider.url, payload, usage):
            if part is None:
                raise OutputLimitReached
            yield part
