import os
from pathlib import Path

from pydantic import AnyHttpUrl, BaseModel, Field, TypeAdapter

LLM_URL = os.getenv("LLM_URL", "http://127.0.0.1:18090/v1").rstrip("/")
LLM_MODEL = os.getenv("LLM_MODEL", "qwen3-1.7b")
ORIGINS = set(os.getenv("CHAT_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173").split(","))
SECURE_COOKIE = os.getenv("SECURE_COOKIE", "1") == "1"
COOKIE = "neko_session"
SYSTEM_PROMPT = (
    "Your name is Neko 1 (네코 1), a local AI based on Qwen3-1.7B. "
    "When asked who you are, identify yourself as Neko 1. "
    "Reply in the user's language. /no_think"
)


class ChatModel(BaseModel):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9._-]{0,63}$")
    name: str = Field(min_length=1, max_length=80)
    description: str | None = Field(default=None, max_length=160)
    base_url: AnyHttpUrl
    upstream_model: str = Field(min_length=1)
    system_prompt: str = ""
    disable_thinking: bool = False


def load_models() -> dict[str, ChatModel]:
    configured = os.getenv("LLM_MODELS")
    if configured:
        models = TypeAdapter(list[ChatModel]).validate_json(configured)
    else:
        models = [ChatModel.model_validate({
            "id": "neko-1",
            "name": "Neko 1",
            "description": "빠르고 가볍게 대화할 수 있어요.",
            "base_url": LLM_URL,
            "upstream_model": LLM_MODEL,
            "system_prompt": SYSTEM_PROMPT,
            "disable_thinking": True,
        })]
    by_id = {model.id: model for model in models}
    if not by_id or len(by_id) != len(models):
        raise ValueError("LLM_MODELS must contain models with unique IDs")
    return by_id


CHAT_MODELS = load_models()
DEFAULT_CHAT_MODEL = next(iter(CHAT_MODELS.values()))

GUEST_HOURLY_REQUESTS = int(os.getenv("GUEST_HOURLY_REQUESTS", "10"))
GUEST_GLOBAL_HOURLY_REQUESTS = int(os.getenv("GUEST_GLOBAL_HOURLY_REQUESTS", "60"))
GUEST_MAX_TOKENS = int(os.getenv("GUEST_MAX_TOKENS", "384"))
STATIC_DIR = Path(os.getenv("STATIC_DIR", "/web"))
MYSQL_HOST = os.getenv("MYSQL_HOST", "127.0.0.1")
MYSQL_PORT = int(os.getenv("MYSQL_PORT", "3306"))
MYSQL_DATABASE = os.getenv("MYSQL_DATABASE", "neko")
MYSQL_USER = os.getenv("MYSQL_USER", "neko")
MYSQL_PASSWORD = os.getenv("MYSQL_PASSWORD", "")
SESSION_SECONDS = 7 * 24 * 3600
DAILY_REQUESTS = int(os.getenv("USER_DAILY_REQUESTS", "30"))
USER_MAX_TOKENS = int(os.getenv("USER_MAX_TOKENS", "768"))
