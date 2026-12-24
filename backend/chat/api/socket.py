import asyncio
import hashlib
import json
import logging
import math
import secrets
import time

from fastapi import APIRouter, HTTPException, Request, Response, WebSocket
from pydantic import ValidationError
from starlette.websockets import WebSocketDisconnect

from ..core.model_registry import MODEL_ALIASES, canonical_model_id
from ..core.model_router import ModelUnavailable, resolve_available
from ..repositories import accounts, chats
from ..settings import (
    CHAT_ALLOW_GUESTS,
    CHAT_MODELS,
    COOKIE,
    DEFAULT_CHAT_MODEL,
    GUEST_GLOBAL_HOURLY_REQUESTS,
    GUEST_HOURLY_REQUESTS,
    GUEST_MAX_TOKENS,
    ORIGINS,
)
from ..services.prompts import classify
from ..services.usage import usage_action, usage_reply
from .dependencies import get_generations, require_account, require_origin
from .schemas import WatchRequest, socket_payload

router = APIRouter()
logger = logging.getLogger(__name__)
guest_requests = {}
socket_tickets: dict[str, tuple[float, str, str]] = {}


@router.post("/api/socket-ticket")
async def issue_socket_ticket(request: Request, response: Response):
    require_origin(request)
    require_account(request)
    now = time.monotonic()
    for key, (expiry, _, _) in list(socket_tickets.items()):
        if expiry <= now:
            del socket_tickets[key]
    if len(socket_tickets) >= 1024:
        raise HTTPException(429, "잠시 후 다시 연결해 주세요.")

    ticket = secrets.token_urlsafe(32)
    socket_tickets[ticket] = (now + 30, request.cookies[COOKIE], request.headers["origin"])
    response.headers["Cache-Control"] = "no-store"
    return {"ticket": ticket}


def reserve_guest_request(address) -> tuple[bool, int]:
    now = time.monotonic()
    for key, (expiry, _) in list(guest_requests.items()):
        if expiry <= now:
            del guest_requests[key]
    global_expiry, total = guest_requests.get(None, (now + 3600, 0))
    expiry, used = guest_requests.get(address, (now + 3600, 0))
    accepted = used < GUEST_HOURLY_REQUESTS and total < GUEST_GLOBAL_HOURLY_REQUESTS
    if accepted:
        used += 1
        total += 1
        guest_requests[address] = (expiry, used)
        guest_requests[None] = (global_expiry, total)
    retry_at = max(
        expiry if used >= GUEST_HOURLY_REQUESTS else now,
        global_expiry if total >= GUEST_GLOBAL_HOURLY_REQUESTS else now,
    )
    return accepted, math.ceil(retry_at - now)


async def forward_events(ws, generation, queue_events):
    async for event in generation.events():
        if not queue_events and event["type"] in {"queued", "generating"}:
            continue
        await ws.send_json(event)


async def subscribe(ws, generation, queue_events):
    forward = asyncio.create_task(forward_events(ws, generation, queue_events))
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


async def reject(ws, message, code=1000, *, guest_retry_after=0):
    event = {"type": "error", "message": message}
    if guest_retry_after:
        event["guest_retry_after"] = guest_retry_after
    await ws.send_json(event)
    await ws.close(code)


async def replay(ws, generations, account_id, accepted, fingerprint, request_id, queue_events):
    if accepted["fingerprint"] != fingerprint:
        await reject(ws, "요청 식별자가 이미 사용됐어요.")
        return
    chat_id = accepted["chat_id"]
    if not chats.load_chat(account_id, chat_id, context_limit=0):
        await reject(ws, "대화를 찾을 수 없어요.")
        return
    generation = generations.find(account_id, chat_id)
    await ws.send_json({"type": "chat", "id": chat_id, "replayed": True})
    if generation and generation.request_id == request_id:
        await subscribe(ws, generation, queue_events)
    else:
        await ws.send_json({"type": "done"})
        await ws.close()


@router.websocket("/api/chat")
async def chat_socket(ws: WebSocket):
    generations = get_generations(ws)
    origin = ws.headers.get("origin")
    if origin not in ORIGINS:
        await ws.close(1008)
        return
    await ws.accept()
    started = None
    try:
        raw = await asyncio.wait_for(ws.receive_text(), timeout=8)
        request = socket_payload.validate_json(raw)
        token = ws.cookies.get(COOKIE)
        if request.socket_ticket:
            issued = socket_tickets.pop(request.socket_ticket, None)
            token = issued[1] if issued and issued[0] > time.monotonic() and issued[2] == origin else None
        account = accounts.session_account(token)
        if request.socket_ticket and not account:
            await ws.send_json({"type": "error", "message": "로그인 세션이 만료됐어요. 다시 로그인해 주세요."})
            await ws.close(1008)
            return
        if isinstance(request, WatchRequest):
            if not account:
                await ws.close(1008)
                return
            generation = generations.find(account["id"], request.watch_chat_id.hex)
            if generation is None:
                await ws.send_json({"type": "done"})
                await ws.close()
            else:
                await subscribe(ws, generation, request.queue_events)
            return
        content = request.content.strip()
        if not content:
            raise ValueError("empty prompt")
        if not account and (not CHAT_ALLOW_GUESTS or request.chat_id or request.regenerate):
            await reject(ws, "로그인이 필요해요.", 1008)
            return
        account_id = account["id"] if account else None
        chat_id = request.chat_id.hex if request.chat_id else None
        chat = chats.load_chat(account_id, chat_id, context_limit=256) if chat_id else None
        if chat_id and not chat:
            await reject(ws, "대화를 찾을 수 없어요.")
            return
        selected_id = canonical_model_id(request.model_id or (chat or {}).get("model_id"))
        model = CHAT_MODELS.get(selected_id) if selected_id else DEFAULT_CHAT_MODEL
        if model is None or not model.allowed(account["role"] if account else None):
            await reject(ws, "사용할 수 없는 모델이에요.", 1008)
            return

        address = ws.client.host if ws.client else "unknown"
        request_id = request.request_id.hex if request.request_id else None
        fingerprint = hashlib.sha256(json.dumps(
            [chat_id, content, model.id, request.mode, request.regenerate], ensure_ascii=False
        ).encode()).hexdigest() if request_id and account else None
        if fingerprint:
            accepted = chats.accepted_request(account_id, request_id)
            if accepted:
                # A request accepted before the rename may have an old model ID in its fingerprint.
                aliases = [old for old, new in MODEL_ALIASES.items() if new == model.id]
                for alias in aliases:
                    legacy = hashlib.sha256(json.dumps([chat_id, content, alias, request.mode, request.regenerate], ensure_ascii=False).encode()).hexdigest()
                    if accepted["fingerprint"] == legacy:
                        fingerprint = legacy
                        break
                await replay(ws, generations, account_id, accepted, fingerprint, request_id, request.queue_events)
                return

        messages = []
        if chat:
            messages = chat["messages"]
        elif not account:
            messages = [message.model_dump() for message in request.history]
        if request.regenerate:
            if not chat_id:
                await reject(ws, "다시 생성할 질문을 찾을 수 없어요.")
                return
            while messages and messages[-1]["role"] == "assistant":
                messages.pop()
            if not messages or messages[-1]["content"] != content:
                await reject(ws, "다시 생성할 질문을 찾을 수 없어요.")
                return
            messages.pop()

        action = usage_action(content, messages, request.mode)
        if generations.busy(account_id, address):
            await reject(ws, "이미 처리 중인 요청이 있어요.")
            return
        if not action and generations.full():
            await reject(ws, "대기열이 가득 찼어요. 잠시 후 다시 시도해 주세요.")
            return
        if not action:
            try:
                model = await resolve_available(model)
            except ModelUnavailable:
                await reject(ws, "모델이 추론 서버에 등록되어 있지 않거나 연결할 수 없어요.")
                return
            # The registry lookup awaits network I/O, so recheck admission afterwards.
            if generations.busy(account_id, address) or generations.full():
                await reject(ws, "이미 처리 중인 요청이 있거나 대기열이 가득 찼어요.")
                return
        guest_retry_after = 0
        if account:
            chat_id, error, max_tokens, duplicate = chats.begin_chat(
                account, chat_id, content, request_id, fingerprint, charge=not action, regenerate=request.regenerate, model_id=model.id
            )
            if error:
                await reject(ws, error)
                return
            if duplicate:
                await replay(ws, generations, account_id, {"chat_id": chat_id, "fingerprint": fingerprint},
                             fingerprint, request_id, request.queue_events)
                return
        else:
            max_tokens = GUEST_MAX_TOKENS
            if not action:
                accepted, guest_retry_after = reserve_guest_request(address)
                if not accepted:
                    await reject(ws, "체험 채팅을 모두 사용했어요. 로그인하면 계속할 수 있어요.",
                                 guest_retry_after=guest_retry_after)
                    return

        if action:
            reply = usage_reply(action, account)
            if chat_id:
                chats.save_reply(chat_id, reply, replace=request.regenerate)
            await ws.send_json({"type": "chat", "id": chat_id})
            await ws.send_json({"type": "delta", "text": reply})
            await ws.send_json({"type": "done"})
            await ws.close()
            return

        mode = request.mode or classify(content, messages)
        messages.append({"role": "user", "content": content})
        started = generations.start(
            account_id, chat_id, address, request_id, messages, max_tokens, model, mode, request.regenerate
        )
        event = {"type": "chat", "id": chat_id}
        if guest_retry_after:
            event["guest_retry_after"] = guest_retry_after
        await ws.send_json(event)
        await subscribe(ws, started, request.queue_events)
    except (WebSocketDisconnect, OSError, asyncio.CancelledError):
        pass
    except (ValidationError, ValueError, TimeoutError):
        await ws.close(1008)
    except Exception:
        logger.exception("Could not process the chat request")
        await reject(ws, "요청을 처리하지 못했어요. 잠시 후 다시 시도해 주세요.", 1011)
    finally:
        # Saved jobs belong to the conversation and can be watched again.
        # Guest jobs have no saved history or independent stop endpoint.
        if started and started.account_id is None:
            started.stop()
