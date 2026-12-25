"""Authenticated, stateless GuideStudio adapter on the shared generation queue."""
import json
import os
import secrets
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from ..core.model_router import available
from ..repositories.chats import charge_daily
from ..repositories.database import connection
from ..repositories.accounts import effective_limits
from ..settings import CHAT_MODELS
from ..integrations.llm import OUTLINE


def authenticate(authorization: str = Header("")):
    key = os.getenv("THION_GUIDE_API_KEY")
    if not key or not os.getenv("THION_GUIDE_ACCOUNT") or not secrets.compare_digest(authorization.encode(), ("Bearer " + key).encode()):
        raise HTTPException(401)


router = APIRouter(prefix="/api/guide/v1", dependencies=[Depends(authenticate)])


def account(db, lock=False):
    row = db.execute(
        "SELECT id, role, daily_request_limit, output_token_limit FROM accounts "
        "WHERE username=%s AND enabled=1" + (" FOR UPDATE" if lock else ""),
        (os.getenv("THION_GUIDE_ACCOUNT", ""),),
    ).fetchone()
    if not row or row["role"] == "admin":
        raise HTTPException(403)
    return row


async def quill():
    model = CHAT_MODELS.get(os.getenv("THION_GUIDE_MODEL", ""))
    if model and model.allowed() and model.family == "quill" and await available(model):
        return model


@router.get("/models")
async def models():
    with connection() as db:
        account(db)
    model = await quill()
    return {"data": [model.public_metadata()] if model else []}


class Body(BaseModel):
    model: str
    messages: list[dict[str, str]] = Field(min_length=2, max_length=2)
    max_tokens: int = Field(gt=0, le=512)


async def events(job):
    try:
        async for update in job.events():
            if update["type"] == "delta":
                choice = {"delta": {"content": update["text"]}}
            elif update["type"] == "done" and not job.stopping:
                choice = {"delta": {}, "finish_reason": "length" if update.get("truncated") else "stop"}
            elif update["type"] == "error":
                break
            else:
                continue
            yield "data: " + json.dumps({"choices": [choice], "usage": job.usage}) + "\n\n"
        yield "data: [DONE]\n\n"
    finally:
        job.stop()


@router.post("/chat/completions")
async def completion(body: Body, request: Request):
    for message, role in zip(body.messages, ("system", "user")):
        if (set(message) != {"role", "content"} or message["role"] != role
                or not 0 < len(message["content"]) <= 1500):
            raise HTTPException(422)
    model = await quill()
    if not model or body.model != model.id:
        raise HTTPException(503)
    manager = request.app.state.generations
    with connection() as db:
        owner = account(db, True)
        daily, limit = effective_limits(owner)
        if manager.full() or manager.busy(owner["id"], None) or not charge_daily(db, owner, daily):
            raise HTTPException(429)
    job = manager.start(owner["id"], None, None, uuid4().hex, body.messages,
                        min(body.max_tokens, limit, model.max_output_tokens), model, OUTLINE, False)
    return StreamingResponse(events(job), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no",
                                      "X-THION-Engine": "outline-v1"})
