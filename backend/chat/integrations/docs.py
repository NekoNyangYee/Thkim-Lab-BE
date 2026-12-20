"""Buffered Docs08 inference over the configured OpenAI-compatible endpoint."""
import json
import logging
import time
from dataclasses import dataclass
from uuid import uuid4

import httpx

from .llm import InputTooLong, LlamaCppProvider, OpenAIProvider, fit_context, request_timeout_seconds, sse_deltas
from .. import settings
from ..core.model_router import ModelUnavailable, available, require_registered
from ..core.identity import identity_reply
from ..services import neko_engine as engine
from ..services.prompts import Mode, classify, request_output_budget

logger = logging.getLogger("uvicorn.error").getChild("neko_engine")


@dataclass
class Candidate:
    text: str
    truncated: bool
    issues: list
    used_upstream: bool = True


async def generate_docs(messages, max_tokens, model, mode, request_id=None, cache_prompt=False):
    start = time.monotonic()
    request = messages[-1]["content"]
    kinds = engine.route(request, mode)
    enabled = settings.THION_ENGINE_ENABLED and model.document_engine
    document02 = enabled and (model.engine_version or settings.THION_ENGINE_VERSION) == "03.2" and engine.document02_path(kinds, mode or classify(request))
    cap = request_output_budget(model, messages, mode, None, kinds)
    retry_limit = settings.THION_ENGINE_MAX_RETRIES if enabled else 0
    remaining = cap * (1 + retry_limit) if max_tokens is None else max_tokens
    stats = {"request_id": request_id or uuid4().hex, "model": model.upstream_model,
             "engine_version": (model.engine_version or settings.THION_ENGINE_VERSION) if enabled else None,
             "document_type": kinds[0], "attempts": [], "selected": None, "review": False,
             "type_output_cap": cap, "account_output_limit": max_tokens,
             "prompt_profile": "document02" if document02 else "compact" if enabled else "raw"}
    if model.lora_adapter_id is not None:
        stats["lora_adapter_id"] = model.lora_adapter_id
        stats["lora_adapter_scale"] = model.lora_adapter_scale
    timeout = httpx.Timeout(request_timeout_seconds(model, messages, mode, max_tokens, retry_limit),
                            connect=settings.LLM_CONNECT_TIMEOUT_MS / 1000)
    candidates = []
    try:
        async with httpx.AsyncClient(timeout=timeout, trust_env=False, headers=model.request_headers) as client:
            model = await require_registered(client, model)
            identity = identity_reply(request, model) if (mode or classify(request)) == Mode.GENERAL else None
            if identity:
                stats["selected"] = 1
                return Candidate(identity, False, [], used_upstream=False)
            provider = (LlamaCppProvider if model.provider == "llamacpp" else OpenAIProvider)(client, model)
            if enabled and kinds[0] == "arithmetic":
                stats["selected"] = 1
                return Candidate(engine.calculate(request), False, [], used_upstream=False)
            for attempt in range(1 + retry_limit):
                if remaining < min(64, cap):
                    break
                previous = candidates[-1].issues if candidates else []
                system = engine.system_prompt(request, kinds, previous, compact=len(messages) == 1,
                                              short_requested=(mode or classify(request)) == Mode.SHORT,
                                              document02=document02) if enabled else model.system_prompt
                if enabled and model.system_prompt:
                    system += "\n" + model.system_prompt
                try:
                    context, budget = await fit_context(provider, messages, system, min(cap, remaining))
                except InputTooLong:
                    if candidates:
                        break
                    raise
                input_tokens = await provider.count_tokens(context)
                metrics = {"attempt": attempt + 1, "input_tokens": input_tokens, "output_tokens": budget,
                           "usage_estimated": True, "truncated": False, "errors": []}
                metrics["output_budget"] = budget
                metrics["context_limit"] = await provider.context_limit()
                if settings.THION_ENGINE_DEBUG:
                    metrics["remaining_before"] = remaining
                stats["attempts"].append(metrics)
                payload = {"model": model.upstream_model, "messages": context, "max_tokens": budget,
                           "temperature": (model.temperature or 0.2) if settings.THION_ENGINE_DO_SAMPLE else 0,
                           "stream": False, **provider.template, **model.lora_parameters}
                payload["repetition_penalty"] = settings.THION_ENGINE_REPETITION_PENALTY
                if model.provider == "llamacpp":
                    # First attempts reuse only an authenticated conversation's slot.
                    # Retries reuse the prefix from this same request.
                    payload["cache_prompt"] = cache_prompt or attempt > 0
                    payload["ignore_eos"] = False
                before = time.monotonic()
                metrics["first_token_ms"] = None
                try:
                    if provider.supports_streaming:
                        # Keep the upstream stream cancellable and buffer drafts for validation.
                        payload.update(stream=True, stream_options={"include_usage": True})
                        parts, usage, timings, finish = [], {}, {}, "stop"
                        async for delta in sse_deltas(client, provider.url, payload, usage, timings):
                            if delta is None:
                                finish = "length"
                            else:
                                if metrics["first_token_ms"] is None and delta.strip():
                                    metrics["first_token_ms"] = round((time.monotonic() - before) * 1000)
                                parts.append(delta)
                        text = "".join(parts)
                    else:
                        response = await client.post(provider.url + "/chat/completions", json=payload)
                        if response.status_code == 404:
                            raise ModelUnavailable
                        response.raise_for_status()
                        result = response.json()
                        choice = result["choices"][0]
                        text = choice["message"]["content"] or ""
                        finish = choice["finish_reason"]
                        if finish not in {"stop", "length"} or choice["message"].get("tool_calls"):
                            raise ValueError("unsupported finish reason")
                        usage = result.get("usage") or {}
                        timings = result.get("timings") or {}
                    metrics["input_tokens"] = usage.get("prompt_tokens", input_tokens)
                    metrics["output_tokens"] = usage.get("completion_tokens", budget if finish == "length" else min(budget, len(text.encode("utf-8"))))
                    metrics["usage_estimated"] = "completion_tokens" not in usage or "prompt_tokens" not in usage
                    metrics["cached_tokens"] = (usage.get("prompt_tokens_details") or {}).get("cached_tokens", timings.get("cache_n"))
                    metrics["prompt_eval_ms"] = timings.get("prompt_ms")
                    metrics["prompt_eval_tokens"] = timings.get("prompt_n")
                except (httpx.HTTPError, ModelUnavailable, ValueError, KeyError, IndexError) as exc:
                    metrics["errors"] = ["upstream_failure"]
                    if candidates:
                        break
                    if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 404:
                        raise ModelUnavailable from exc
                    raise
                finally:
                    metrics["generation_ms"] = round((time.monotonic() - before) * 1000)
                remaining -= metrics["output_tokens"]
                truncated = finish == "length"
                metrics["truncated"] = truncated
                before = time.monotonic()
                if enabled and settings.THION_ENGINE_POSTPROCESS_ENABLED:
                    text = engine.cleanup(text, kinds, request)
                issues = engine.validate(request, kinds, text, truncated) if enabled and settings.THION_ENGINE_VALIDATION_ENABLED else []
                metrics["validation_ms"] = round((time.monotonic() - before) * 1000)
                metrics["errors"] = [issue.code for issue in issues]
                metrics["error_details"] = [issue.message for issue in issues]
                candidates.append(Candidate(text, truncated, issues))
                # A length-only termination is reported to the caller; regenerating
                # under the same cap would spend the quota again without fixing facts.
                severe = [issue for issue in issues if issue.priority < 4 and issue.code != "length"]
                if not severe:
                    break
                if remaining < max(min(64, cap), metrics["output_tokens"]):
                    break
        if not candidates:
            raise InputTooLong
        selected = min(range(len(candidates)), key=lambda index: (
            not bool(candidates[index].text.strip()), engine.risk(candidates[index].issues), index
        ))
        stats["selected"] = selected + 1
        stats["review"] = bool(candidates[selected].issues)
        return candidates[selected]
    finally:
        stats["regenerated"] = len(stats["attempts"]) > 1
        stats["input_tokens"] = sum(attempt["input_tokens"] for attempt in stats["attempts"])
        stats["output_tokens"] = sum(attempt["output_tokens"] for attempt in stats["attempts"])
        stats["truncated"] = any(attempt["truncated"] for attempt in stats["attempts"])
        stats["total_ms"] = round((time.monotonic() - start) * 1000)
        logger.info("neko_engine %s", json.dumps(stats, ensure_ascii=False))
