import os
from pathlib import Path

from typing import Literal

from pydantic import AnyHttpUrl, BaseModel, Field, TypeAdapter

LLM_URL = os.getenv("LLM_URL", "http://127.0.0.1:18184/v1").rstrip("/")
LLM_MODEL = os.getenv("LLM_MODEL", "neko-4b")
ORIGINS = set(os.getenv("CHAT_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173").split(","))
SECURE_COOKIE = os.getenv("SECURE_COOKIE", "1") == "1"
COOKIE = "neko_session"


class ChatModel(BaseModel):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9._-]{0,63}$")
    name: str = Field(min_length=1, max_length=80)
    description: str | None = Field(default=None, max_length=160)
    base_url: AnyHttpUrl
    upstream_model: str = Field(min_length=1)
    system_prompt: str = ""
    disable_thinking: bool = False
    provider: Literal["llamacpp", "openai-compatible"] = "openai-compatible"
    context_size: int = Field(default=4096, ge=512)
    max_output_tokens: int = Field(default=1024, gt=0)
    temperature: float = Field(default=0.2, ge=0, le=2)
    json_object: bool = False
    internal: bool = False
    lora_adapter_id: int | None = Field(default=None, ge=0)
    lora_adapter_path: str | None = None
    lora_adapter_scale: float = Field(default=0, ge=0, le=2)

    @property
    def lora_parameters(self):
        if self.lora_adapter_id is None:
            return {}
        return {"lora": [{"id": self.lora_adapter_id, "scale": self.lora_adapter_scale}]}


def env_bool(name, default):
    return os.getenv(name, str(default)).lower() in {"1", "true", "yes", "on"}


NEKO_ENGINE_ENABLED = env_bool("NEKO_ENGINE_ENABLED", True)
NEKO_ENGINE_VERSION = os.getenv("NEKO_ENGINE_VERSION", "02")
NEKO_ENGINE_MAX_RETRIES = min(1, max(0, int(os.getenv("NEKO_ENGINE_MAX_RETRIES", "1"))))
NEKO_ENGINE_VALIDATION_ENABLED = env_bool("NEKO_ENGINE_VALIDATION_ENABLED", True)
NEKO_ENGINE_POSTPROCESS_ENABLED = env_bool("NEKO_ENGINE_POSTPROCESS_ENABLED", True)
NEKO_ENGINE_DEBUG = env_bool("NEKO_ENGINE_DEBUG", False)
NEKO_ENGINE_DO_SAMPLE = env_bool("NEKO_ENGINE_DO_SAMPLE", False)
NEKO_ENGINE_REPETITION_PENALTY = float(os.getenv("NEKO_ENGINE_REPETITION_PENALTY", "1.05"))


def load_models() -> dict[str, ChatModel]:
    configured = os.getenv("LLM_MODELS")
    if configured:
        models = TypeAdapter(list[ChatModel]).validate_json(configured)
    else:
        models = [ChatModel.model_validate({
            "id": os.getenv("LLM_PUBLIC_ID", "neko-4b"),
            "name": os.getenv("LLM_DISPLAY_NAME", "Neko · Qwen3-4B"),
            "base_url": LLM_URL,
            "upstream_model": LLM_MODEL,
            "provider": os.getenv("LLM_PROVIDER", "llamacpp"),
            "context_size": os.getenv("LLM_CONTEXT_SIZE", "4096"),
            "max_output_tokens": os.getenv("LLM_MAX_OUTPUT_TOKENS", "1024"),
            "temperature": os.getenv("LLM_TEMPERATURE", "0.2"),
            "json_object": os.getenv("LLM_JSON_OBJECT", "1"),
        })]
    by_id = {model.id: model for model in models}
    if not by_id or len(by_id) != len(models):
        raise ValueError("LLM_MODELS must contain models with unique IDs")
    docs_url = os.getenv("NEKO_DOCS_URL")
    if docs_url:
        adapter_id = os.getenv("NEKO_DOCS_LORA_ID")
        adapter_path = os.getenv("NEKO_DOCS_LORA_PATH")
        if adapter_id is not None and not adapter_path:
            raise ValueError("NEKO_DOCS_LORA_PATH is required with NEKO_DOCS_LORA_ID")
        docs = ChatModel(
            id="neko-docs", name="Neko Docs", description="한국어 업무 문서 작성",
            base_url=docs_url, upstream_model=os.getenv("NEKO_DOCS_MODEL", "docs08"),
            provider=os.getenv("NEKO_DOCS_PROVIDER", "openai-compatible"),
            context_size=int(os.getenv("NEKO_DOCS_CONTEXT_SIZE", "4096")),
            max_output_tokens=int(os.getenv("NEKO_DOCS_MAX_OUTPUT_TOKENS", "768")),
            temperature=0, disable_thinking=env_bool("NEKO_ENGINE_DISABLE_THINKING", True),
            lora_adapter_id=adapter_id, lora_adapter_path=adapter_path,
            lora_adapter_scale=float(os.getenv("NEKO_DOCS_LORA_SCALE", "1")),
        )
        if docs.lora_adapter_id is not None:
            if docs.provider != "llamacpp" or docs.lora_adapter_scale <= 0:
                raise ValueError("Docs08 LoRA requires llama.cpp and a positive adapter scale")
            # A shared base model must explicitly bypass the document adapter on ordinary requests.
            for model_id, model in by_id.items():
                if model.base_url == docs.base_url and model.provider == "llamacpp" and model.lora_adapter_id is None:
                    by_id[model_id] = model.model_copy(update={"lora_adapter_id": docs.lora_adapter_id,
                                                               "lora_adapter_scale": 0})
        by_id[docs.id] = docs
        by_id["neko-docs-raw"] = docs.model_copy(update={"id": "neko-docs-raw", "name": "Neko Docs Raw", "internal": True})
    return by_id


CHAT_MODELS = load_models()
DEFAULT_CHAT_MODEL = next(iter(CHAT_MODELS.values()))
LLM_CONNECT_TIMEOUT_MS = max(1, int(os.getenv("LLM_CONNECT_TIMEOUT_MS", "10000")))
LLM_REQUEST_TIMEOUT_MS = max(1, int(os.getenv("LLM_REQUEST_TIMEOUT_MS", "300000")))
LLM_MAX_QUEUE = max(0, int(os.getenv("LLM_MAX_QUEUE", "4")))
CHAT_ALLOW_GUESTS = os.getenv("CHAT_ALLOW_GUESTS", "1") == "1"

GUEST_HOURLY_REQUESTS = int(os.getenv("GUEST_HOURLY_REQUESTS", "3"))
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
