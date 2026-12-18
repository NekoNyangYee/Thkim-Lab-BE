"""Buffered Docs08 inference over the configured OpenAI-compatible endpoint."""
import json
import logging
import time
from dataclasses import dataclass
from uuid import uuid4

import httpx

from .llm import InputTooLong, LlamaCppProvider, OpenAIProvider, fit_context
from .. import settings
from ..services import neko_engine as engine

logger = logging.getLogger("uvicorn.error").getChild("neko_engine")


class ModelUnavailable(Exception):
    pass


async def require_registered(client, model):
    try:
        response = await client.get(str(model.base_url).rstrip("/") + "/models")
        response.raise_for_status()
        if not any(item.get("id") == model.upstream_model or model.upstream_model in (item.get("aliases") or [])
                   for item in response.json()["data"]):
            raise ModelUnavailable
        if model.lora_adapter_id is not None:
            root = str(model.base_url).rstrip("/").removesuffix("/v1")
            adapters = await client.get(root + "/lora-adapters")
            adapters.raise_for_status()
            if not any(item.get("id") == model.lora_adapter_id and item.get("path") == model.lora_adapter_path
                       for item in adapters.json()):
                raise ModelUnavailable
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        raise ModelUnavailable from exc


async def available(model):
    async with httpx.AsyncClient(timeout=3, trust_env=False) as client:
        try:
            await require_registered(client, model)
            return True
        except ModelUnavailable:
            return False


@dataclass
class Candidate:
    text: str
    truncated: bool
    issues: list


async def generate_docs(messages, max_tokens, model, mode, request_id=None):
    start = time.monotonic()
    request = messages[-1]["content"]
    kinds = engine.route(request, mode)
    enabled = settings.NEKO_ENGINE_ENABLED and model.id == "neko-docs"
    remaining = max_tokens if max_tokens is not None else (
        model.max_output_tokens * (1 + settings.NEKO_ENGINE_MAX_RETRIES)
    )
    cap = min(model.max_output_tokens, engine.CAPS[kinds[0]]) if enabled else model.max_output_tokens
    stats = {"request_id": request_id or uuid4().hex, "model": model.upstream_model,
             "engine_version": settings.NEKO_ENGINE_VERSION if enabled else None,
             "document_type": kinds[0], "attempts": [], "selected": None, "review": False}
    if model.lora_adapter_id is not None:
        stats["lora_adapter_id"] = model.lora_adapter_id
        stats["lora_adapter_scale"] = model.lora_adapter_scale
    timeout = httpx.Timeout(settings.LLM_REQUEST_TIMEOUT_MS / 1000,
                            connect=settings.LLM_CONNECT_TIMEOUT_MS / 1000)
    candidates = []
    try:
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            await require_registered(client, model)
            provider = (LlamaCppProvider if model.provider == "llamacpp" else OpenAIProvider)(client, model)
            if enabled and kinds[0] == "arithmetic":
                stats["selected"] = 1
                return Candidate(engine.calculate(request), False, [])
            retry_limit = settings.NEKO_ENGINE_MAX_RETRIES if enabled else 0
            for attempt in range(1 + retry_limit):
                if remaining < min(64, cap):
                    break
                previous = candidates[-1].issues if candidates else []
                system = engine.system_prompt(request, kinds, previous) if enabled else model.system_prompt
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
                if settings.NEKO_ENGINE_DEBUG:
                    metrics["output_budget"] = budget
                    metrics["remaining_before"] = remaining
                stats["attempts"].append(metrics)
                payload = {"model": model.upstream_model, "messages": context, "max_tokens": budget,
                           "temperature": (model.temperature or 0.2) if settings.NEKO_ENGINE_DO_SAMPLE else 0,
                           "stream": False, **provider.template, **model.lora_parameters}
                payload["repetition_penalty"] = settings.NEKO_ENGINE_REPETITION_PENALTY
                before = time.monotonic()
                try:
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
                    metrics["input_tokens"] = usage.get("prompt_tokens", input_tokens)
                    metrics["output_tokens"] = usage.get("completion_tokens", budget if finish == "length" else min(budget, len(text.encode("utf-8"))))
                    metrics["usage_estimated"] = "completion_tokens" not in usage or "prompt_tokens" not in usage
                except (httpx.HTTPError, ModelUnavailable, ValueError, KeyError, IndexError):
                    metrics["errors"] = ["upstream_failure"]
                    if candidates:
                        break
                    raise
                finally:
                    metrics["generation_ms"] = round((time.monotonic() - before) * 1000)
                remaining -= metrics["output_tokens"]
                truncated = finish == "length"
                metrics["truncated"] = truncated
                before = time.monotonic()
                if enabled and settings.NEKO_ENGINE_POSTPROCESS_ENABLED:
                    text = engine.cleanup(text, kinds)
                issues = engine.validate(request, kinds, text, truncated) if enabled and settings.NEKO_ENGINE_VALIDATION_ENABLED else []
                metrics["validation_ms"] = round((time.monotonic() - before) * 1000)
                metrics["errors"] = [issue.code for issue in issues]
                candidates.append(Candidate(text, truncated, issues))
                if not any(issue.priority < 4 for issue in issues):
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
