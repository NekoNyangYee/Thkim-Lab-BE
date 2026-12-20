import asyncio
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from ..repositories import chats as chat_repository
from ..core.model_registry import canonical_model_id
from ..core.model_router import ModelUnavailable, resolve_available
from ..settings import CHAT_MODELS
from .dependencies import get_generations, require_account, require_origin

router = APIRouter()


class ModelSelection(BaseModel):
    model_id: str = Field(min_length=1, max_length=64)


@router.patch("/api/chats/{chat_id}/model")
async def change_model(chat_id: UUID, data: ModelSelection, request: Request):
    require_origin(request)
    account = require_account(request)
    model = CHAT_MODELS.get(canonical_model_id(data.model_id))
    if not model or not model.allowed(account["role"]):
        raise HTTPException(403, "사용할 수 없는 모델이에요.")
    try:
        await resolve_available(model)
    except ModelUnavailable:
        raise HTTPException(503, "모델을 사용할 수 없어요.") from None
    if not chat_repository.select_model(account["id"], chat_id.hex, model.id):
        raise HTTPException(404, "대화를 찾을 수 없어요.")
    return {"model_id": model.id}


@router.get("/api/chats")
async def chats(request: Request):
    account_id = require_account(request)["id"]
    generations = get_generations(request)
    return [
        {**chat, "generating": bool(generations.find(account_id, chat["id"]))}
        for chat in chat_repository.list_chats(account_id)
    ]


@router.get("/api/chats/{chat_id}")
async def chat_detail(chat_id: UUID, request: Request):
    account_id = require_account(request)["id"]
    result = chat_repository.load_chat(account_id, chat_id.hex)
    if result is None:
        raise HTTPException(404, "대화를 찾을 수 없어요.")
    return {**result, "generating": bool(get_generations(request).find(account_id, chat_id.hex))}


@router.delete("/api/chats/{chat_id}")
async def remove_chat(chat_id: UUID, request: Request):
    require_origin(request)
    account_id = require_account(request)["id"]
    if not chat_repository.delete_chat(account_id, chat_id.hex):
        raise HTTPException(404, "대화를 찾을 수 없어요.")
    generation = get_generations(request).find(account_id, chat_id.hex)
    if generation:
        generation.stop()
    return {"ok": True}


@router.post("/api/chats/{chat_id}/stop")
async def stop_chat(chat_id: UUID, request: Request):
    require_origin(request)
    account_id = require_account(request)["id"]
    generation = get_generations(request).find(account_id, chat_id.hex)
    if generation:
        generation.stop()
        if generation.task:
            await asyncio.shield(generation.task)
    return {"ok": True}
