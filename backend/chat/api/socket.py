import asyncio
import time

from fastapi import APIRouter, WebSocket
from pydantic import ValidationError
from starlette.websockets import WebSocketDisconnect

from ..repositories import accounts, chats
from ..settings import (
    CHAT_MODELS,
    COOKIE,
    DEFAULT_CHAT_MODEL,
    GUEST_GLOBAL_HOURLY_REQUESTS,
    GUEST_HOURLY_REQUESTS,
    GUEST_MAX_TOKENS,
    ORIGINS,
    USER_MAX_TOKENS,
)
from .dependencies import get_generations
from .schemas import WatchRequest, socket_payload

router = APIRouter()
guest_requests = {}


def reserve_guest_request(address):
    now = time.monotonic()
    for key, (expiry, _) in list(guest_requests.items()):
        if expiry <= now:
            del guest_requests[key]
    global_expiry, total = guest_requests.get(None, (now + 3600, 0))
    expiry, used = guest_requests.get(address, (now + 3600, 0))
    if used >= GUEST_HOURLY_REQUESTS or total >= GUEST_GLOBAL_HOURLY_REQUESTS:
        return False
    guest_requests[address] = (expiry, used + 1)
    guest_requests[None] = (global_expiry, total + 1)
    return True


async def forward_events(ws, generation):
    async for event in generation.events():
        await ws.send_json(event)


async def subscribe(ws, generation):
    forward = asyncio.create_task(forward_events(ws, generation))
    receive = asyncio.create_task(ws.receive())
    try:
        finished, _ = await asyncio.wait((forward, receive), return_when=asyncio.FIRST_COMPLETED)
        if forward in finished:
            await forward
            await ws.close()
        elif receive.result()["type"] != "websocket.disconnect":
            await ws.close(1008)
    finally:
        forward.cancel()
        receive.cancel()
        await asyncio.gather(forward, receive, return_exceptions=True)


@router.websocket("/api/chat")
async def chat_socket(ws: WebSocket):
    generations = get_generations(ws)
    account = accounts.session_account(ws.cookies.get(COOKIE))
    if ws.headers.get("origin") not in ORIGINS:
        await ws.close(1008)
        return
    await ws.accept()
    guest_generation = None
    try:
        raw = await asyncio.wait_for(ws.receive_text(), timeout=8)
        request = socket_payload.validate_json(raw)
        if isinstance(request, WatchRequest):
            if not account:
                await ws.close(1008)
                return
            generation = generations.find(account["id"], request.watch_chat_id.hex)
            if generation is None:
                await ws.send_json({"type": "done"})
                await ws.close()
            else:
                await subscribe(ws, generation)
            return
        if not request.content.strip():
            raise ValueError("empty prompt")
        model = CHAT_MODELS.get(request.model_id) if request.model_id else DEFAULT_CHAT_MODEL
        if model is None:
            await ws.send_json({"type": "error", "message": "사용할 수 없는 모델이에요. 다른 모델을 선택해 주세요."})
            await ws.close(1008)
            return
        if generations.active:
            await ws.send_json({"type": "error", "message": "다른 요청에 답변하고 있어요. 잠시 후 다시 시도해 주세요."})
            await ws.close()
            return
        if account:
            chat_id, error = chats.begin_chat(account, request.chat_id.hex if request.chat_id else None, request.content.strip())
            messages = chats.load_chat(account["id"], chat_id)["messages"] if chat_id else []
            max_tokens = USER_MAX_TOKENS if account["role"] == "user" else -1
        else:
            chat_id = None
            address = ws.client.host if ws.client else "unknown"
            error = None
            if ws.cookies.get(COOKIE) or request.chat_id:
                error = "로그인 세션이 만료됐어요. 다시 로그인해 주세요."
            elif not reserve_guest_request(address):
                error = "게스트 채팅 한도에 도달했어요. 로그인하거나 잠시 뒤 다시 시도해 주세요."
            messages = [
                *(m.model_dump() for m in request.history),
                {"role": "user", "content": request.content.strip()},
            ]
            max_tokens = GUEST_MAX_TOKENS
        if error:
            await ws.send_json({"type": "error", "message": error})
            await ws.close()
            return
        generation = generations.start(account["id"] if account else None, chat_id, messages, max_tokens, model)
        if not account:
            guest_generation = generation
        await ws.send_json({"type": "chat", "id": chat_id})
        await subscribe(ws, generation)
    except (WebSocketDisconnect, OSError):
        pass
    except (ValidationError, ValueError, TimeoutError):
        await ws.close(1008)
    finally:
        if guest_generation and guest_generation.terminal is None:
            guest_generation.stop()
