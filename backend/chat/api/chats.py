import asyncio
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request

from ..repositories import chats as chat_repository
from .dependencies import get_generations, require_account, require_origin

router = APIRouter()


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
