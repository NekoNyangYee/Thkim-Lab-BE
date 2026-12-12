import json

import httpx

from ..settings import ChatModel


def recent_messages(messages):
    # Keep recent turns within the small model's context window. The DB retains the complete chat.
    context = []
    remaining_chars = 6500
    for message in reversed(messages):
        if context and len(message["content"]) > remaining_chars:
            break
        context.append(message)
        remaining_chars -= len(message["content"])
    while context and context[-1]["role"] == "assistant":
        context.pop()
    return list(reversed(context))


async def stream_reply(messages, max_tokens, model: ChatModel):
    context = recent_messages(messages)
    if model.system_prompt:
        context.insert(0, {"role": "system", "content": model.system_prompt})
    payload = {
        "model": model.upstream_model,
        "messages": context,
        "stream": True,
    }
    if max_tokens >= 0:
        payload["max_tokens"] = max_tokens
    if model.disable_thinking:
        payload["chat_template_kwargs"] = {"enable_thinking": False}
    endpoint = str(model.base_url).rstrip("/") + "/chat/completions"
    has_text = False
    async with httpx.AsyncClient(timeout=httpx.Timeout(100, connect=5)) as client:
        async with client.stream("POST", endpoint, json=payload) as response:
            response.raise_for_status()
            async for line in response.aiter_lines():
                if line == "data: [DONE]":
                    if not has_text:
                        raise ValueError("empty model response")
                    return
                if line.startswith("data: "):
                    event = json.loads(line[6:])
                    if event.get("error"):
                        raise ValueError("llama.cpp stream error")
                    for choice in event.get("choices", []):
                        delta = choice.get("delta", {}).get("content")
                        if delta:
                            has_text = has_text or bool(delta.strip())
                            yield delta
    raise ValueError("incomplete llama.cpp stream")
