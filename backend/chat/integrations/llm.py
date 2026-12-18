import json
import re

import httpx

from ..services.prompts import CONTINUATION_POLICY, CONTINUATION_REQUEST, Mode, output_budget, prompt
from ..settings import LLM_CONNECT_TIMEOUT_MS, LLM_REQUEST_TIMEOUT_MS


class InputTooLong(ValueError):
    pass


class OutputLimitReached(Exception):
    pass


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

    async def count_tokens(self, messages):
        # Use an upper bound based on UTF-8 bytes for compatible servers without tokenizer endpoints.
        return 32 + sum(16 + len(message["content"].encode("utf-8")) for message in messages)


class LlamaCppProvider(OpenAIProvider):
    async def count_tokens(self, messages):
        root = self.url.removesuffix("/v1")
        template = await self.client.post(root + "/apply-template", json={"messages": messages, **self.template})
        template.raise_for_status()
        tokens = await self.client.post(root + "/tokenize", json={
            "content": template.json()["prompt"], "add_special": True, "parse_special": True,
        })
        tokens.raise_for_status()
        return len(tokens.json()["tokens"]) + 16


async def fit_context(provider, messages, system, max_tokens):
    latest = messages[-1]
    system_message = {"role": "system", "content": system}
    available = provider.model.context_size - await provider.count_tokens([system_message, latest])
    if available < min(64, max_tokens):
        raise InputTooLong
    max_tokens = min(max_tokens, available)
    history = messages[:-1]
    starts = [index for index, message in enumerate(history) if message["role"] == "user"] + [len(history)]
    newest = len(starts) - 1
    best = newest
    step = 1
    # Grow the window from the newest turn to avoid tokenizing the entire history at once.
    while best:
        older = max(0, newest - step)
        candidate = [system_message, *history[starts[older]:], latest]
        if await provider.count_tokens(candidate) + max_tokens > provider.model.context_size:
            break
        best = older
        step *= 2
    if best:
        low, high = older + 1, best
        while low < high:
            middle = (low + high) // 2
            candidate = [system_message, *history[starts[middle]:], latest]
            if await provider.count_tokens(candidate) + max_tokens <= provider.model.context_size:
                high = middle
            else:
                low = middle + 1
        best = low
    return [system_message, *history[starts[best]:], latest], max_tokens


async def sse_deltas(client, url, payload):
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


async def stream_reply(messages, max_tokens, model, mode):
    text = messages[-1]["content"]
    system = "\n".join(filter(None, (prompt(mode, text), model.system_prompt)))
    if len(messages) > 1 and messages[-2]["role"] == "assistant" and CONTINUATION_REQUEST.fullmatch(text):
        system += "\n" + CONTINUATION_POLICY
    budget = min(model.max_output_tokens, output_budget(mode, text), max_tokens or model.max_output_tokens)
    timeout = httpx.Timeout(LLM_REQUEST_TIMEOUT_MS / 1000, connect=LLM_CONNECT_TIMEOUT_MS / 1000)
    async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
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
        buffered = ""
        mode_checked = False
        truncated = False
        async for delta in sse_deltas(client, provider.url, payload):
            if delta is None:
                truncated = True
                continue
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
        if buffered:
            candidate = buffered.strip()
            if candidate.startswith("```") and candidate.endswith("```") and "\n" in candidate:
                candidate = candidate.split("\n", 1)[1][:-3].strip()
            if mode == Mode.JSON:
                yield validate_json_reply(candidate, text)
                return
            if candidate.startswith("{"):
                parse_object(candidate)
            yield buffered
        if truncated:
            raise OutputLimitReached
