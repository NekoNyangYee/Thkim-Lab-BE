"""Check model registration and resolve llama.cpp adapter IDs for each request."""
import asyncio

import httpx


class ModelUnavailable(Exception):
    pass


async def probe(client, model):
    try:
        root = str(model.base_url).rstrip("/")
        response = await client.get(root + "/models")
        response.raise_for_status()
        models = response.json()["data"]
        adapters = None
        if model.shared_lora or model.lora_adapter_path or model.lora_adapter_id is not None:
            response = await client.get(root.removesuffix("/v1") + "/lora-adapters")
            response.raise_for_status()
            adapters = response.json()
        return models, adapters
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        raise ModelUnavailable from exc


def resolve(model, registration):
    models, adapters = registration
    if not any(item.get("id") == model.upstream_model or model.upstream_model in (item.get("aliases") or []) for item in models):
        raise ModelUnavailable
    if adapters is None:
        return model
    try:
        # Explicitly deactivate every registered adapter on the shared base.
        scales = {int(item["id"]): 0.0 for item in adapters}
        if model.lora_adapter_path:
            matches = [item for item in adapters if item.get("path") == model.lora_adapter_path]
            if len(matches) != 1:
                raise ModelUnavailable
            adapter_id = int(matches[0]["id"])
            scales[adapter_id] = model.lora_adapter_scale
            return model.model_copy(update={"lora_adapter_id": adapter_id, "resolved_adapters": scales})
        if model.lora_adapter_id is not None and model.lora_adapter_scale > 0:
            raise ModelUnavailable
        if model.shared_lora and not scales:
            raise ModelUnavailable
        return model.model_copy(update={"resolved_adapters": scales})
    except (KeyError, TypeError, ValueError) as exc:
        raise ModelUnavailable from exc


async def require_registered(client, model):
    if model.resolved_adapters is not None:
        return model
    return resolve(model, await probe(client, model))


async def resolve_available(model):
    if not model.supported:
        raise ModelUnavailable
    async with httpx.AsyncClient(timeout=3, trust_env=False, headers=model.request_headers) as client:
        return await require_registered(client, model)


async def available(model):
    try:
        await resolve_available(model)
        return True
    except ModelUnavailable:
        return False


async def available_catalog(models, role):
    permitted = [model for model in models if model.allowed(role)]
    # A shared endpoint is probed once even when it serves several versions.
    async def group_check(group):
        representative = next((m for m in group if m.shared_lora or m.lora_adapter_path), group[0])
        try:
            async with httpx.AsyncClient(timeout=3, trust_env=False, headers=representative.request_headers) as client:
                registration = await probe(client, representative)
        except ModelUnavailable:
            return set()
        found = set()
        for model in group:
            try:
                resolve(model, registration)
                found.add(model.id)
            except ModelUnavailable:
                pass
        return found

    groups = {}
    for model in permitted:
        groups.setdefault((str(model.base_url), model.provider, model.api_key_env), []).append(model)
    found = set().union(*await asyncio.gather(*(group_check(group) for group in groups.values())))
    return [model for model in permitted if model.id in found]
