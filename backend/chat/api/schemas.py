from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, TypeAdapter

from ..services.prompts import Mode


class Login(BaseModel):
    username: str = Field(min_length=1, max_length=40)
    password: str = Field(min_length=1, max_length=128)


class GuestMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=8000)


class SocketRequest(BaseModel):
    socket_ticket: str | None = Field(default=None, min_length=1, max_length=100)
    queue_events: bool = False


class ChatRequest(SocketRequest):
    chat_id: UUID | None = None
    model_id: str | None = Field(default=None, min_length=1, max_length=64)
    content: str = Field(min_length=1, max_length=8000)
    history: list[GuestMessage] = Field(default_factory=list, max_length=16)
    request_id: UUID | None = None
    mode: Mode | None = None
    regenerate: bool = False


class WatchRequest(SocketRequest):
    watch_chat_id: UUID


socket_payload = TypeAdapter(ChatRequest | WatchRequest)
