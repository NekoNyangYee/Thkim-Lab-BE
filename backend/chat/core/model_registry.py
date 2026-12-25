"""THION Core model identities, configuration and compatibility."""
import os
from typing import Literal

from pydantic import AliasChoices, AnyHttpUrl, BaseModel, Field, TypeAdapter, model_validator

LUMEN = "thion-lumen-1.0"
QUILL = "thion-quill-1.1"
QUILL_RAW = "thion-quill-1.1-raw"
QUILL_LEGACY = "thion-quill-1.0"
DOCS_ENGINE_VERSION = "03.2"
MODEL_ALIASES = {"neko-4b": LUMEN, "neko-1": LUMEN, "neko-docs": QUILL, "neko-docs-raw": QUILL_RAW}
PRODUCTS = {
    LUMEN: ("THION 1.0 Lumen", "lumen", "1.0", "빠르고 자연스러운 일상 대화와 정보 정리", "chat"),
    QUILL: ("THION 1.1 Quill", "quill", "1.1", "한국어 업무 문서 작성, 교정 및 구조화", "docs"),
    QUILL_RAW: ("THION 1.1 Quill Raw", "quill", "1.1", "문서 엔진 없이 Docs08 비교", "raw"),
    QUILL_LEGACY: ("THION 1.0 Quill", "quill", "1.0", "이전 버전 문서 모델 (Docs06-S25)", "docs"),
}


def env(name, default=None, *legacy_names):
    for key in (name, *legacy_names):
        if key in os.environ:
            return os.environ[key]
    return default


def thion_env(suffix, default=None):
    return env("THION_" + suffix, default, "NEKO_" + suffix)


def enabled_env(suffix, default=True):
    return str(thion_env(suffix, str(default))).lower() in {"1", "true", "yes", "on"}


def canonical_model_id(model_id):
    return MODEL_ALIASES.get(model_id, model_id)


class ChatModel(BaseModel):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9._-]{0,63}$")
    name: str = Field(min_length=1, max_length=80, validation_alias=AliasChoices("display_name", "name"))
    family: str = "custom"
    version: str = "1.0"
    description: str | None = Field(default=None, max_length=160)
    base_url: AnyHttpUrl
    upstream_model: str = Field(min_length=1)
    base_model: str | None = None
    system_prompt: str = ""
    disable_thinking: bool = False
    provider: Literal["llamacpp", "openai-compatible"] = "openai-compatible"
    api_key_env: str | None = None
    context_size: int = Field(default=4096, ge=512)
    max_output_tokens: int = Field(default=2048, gt=0)
    temperature: float = Field(default=0.2, ge=0, le=2)
    json_object: bool = False
    engine: Literal["chat", "docs", "raw", "code", "design", "vision"] = "chat"
    engine_version: str | None = None
    capabilities: tuple[str, ...] = ("text",)
    enabled: bool = True
    visibility: Literal["public", "admin", "internal"] = "public"
    internal: bool = False  # compatibility with earlier LLM_MODELS JSON
    is_default: bool = False
    is_legacy: bool = False
    lora_adapter_id: int | None = Field(default=None, ge=0, validation_alias=AliasChoices("adapter_id", "lora_adapter_id"))
    lora_adapter_path: str | None = Field(default=None, validation_alias=AliasChoices("adapter_path", "lora_adapter_path"))
    lora_adapter_scale: float = Field(default=0, ge=0, le=2, validation_alias=AliasChoices("adapter_scale", "lora_adapter_scale"))
    shared_lora: bool = False
    resolved_adapters: dict[int, float] | None = Field(default=None, exclude=True)

    @model_validator(mode="before")
    @classmethod
    def normalize(cls, data):
        if not isinstance(data, dict):
            return data
        data = dict(data)
        old_id = data.get("id")
        model_id = canonical_model_id(old_id)
        data["id"] = model_id
        if model_id in PRODUCTS:
            name, family, version, description, engine = PRODUCTS[model_id]
            data.update(name=name, family=family, version=version, description=description, engine=engine)
            data.setdefault("base_model", "Qwen3-4B-Instruct-2507" if model_id != QUILL_LEGACY else "Qwen3-4B + Docs06-S25")
            data.pop("display_name", None)
            if model_id == QUILL_RAW:
                data["visibility"] = "admin"
                data["internal"] = True
            if model_id == QUILL_LEGACY:
                data["is_legacy"] = True
        elif data.get("internal"):
            data.setdefault("visibility", "admin")
        return data

    @property
    def lora_parameters(self):
        if self.resolved_adapters is not None:
            return {"lora": [{"id": aid, "scale": scale} for aid, scale in self.resolved_adapters.items()]}
        if self.lora_adapter_id is None:
            return {}
        return {"lora": [{"id": self.lora_adapter_id, "scale": self.lora_adapter_scale}]}

    @property
    def request_headers(self):
        token = os.getenv(self.api_key_env) if self.api_key_env else None
        return {"Authorization": f"Bearer {token}"} if token else {}

    @property
    def document_engine(self):
        return self.engine == "docs"

    @property
    def buffered_document(self):
        return self.engine in {"docs", "raw"}

    @property
    def supported(self):
        return self.enabled and self.engine in {"chat", "docs", "raw", "code"} and "text" in self.capabilities and (not self.api_key_env or bool(os.getenv(self.api_key_env)))

    def allowed(self, role=None):
        return self.supported and (self.visibility == "public" and not self.internal or self.visibility == "admin" and role == "admin")

    def public_metadata(self, *, default=False, available=True):
        return {"id": self.id, "name": self.name, "display_name": self.name, "family": self.family, "version": self.version,
                "description": self.description, "engine": self.engine, "engine_version": self.engine_version,
                "capabilities": self.capabilities, "context_size": self.context_size, "max_output_tokens": self.max_output_tokens,
                "visibility": self.visibility, "is_default": default, "is_legacy": self.is_legacy,
                "availability": "available" if available else "unavailable"}


def load_models():
    configured = env("THION_MODELS", None, "LLM_MODELS")
    if configured:
        models = TypeAdapter(list[ChatModel]).validate_json(configured)
    else:
        models = [ChatModel.model_validate({
            "id": env("THION_PUBLIC_ID", LUMEN, "LLM_PUBLIC_ID"), "name": "THION 1.0 Lumen",
            "base_url": env("THION_MODEL_URL", "http://127.0.0.1:18184/v1", "LLM_URL"),
            "upstream_model": env("THION_UPSTREAM_MODEL", "neko-4b", "LLM_MODEL"),
            "provider": env("THION_MODEL_PROVIDER", "llamacpp", "LLM_PROVIDER"),
            "context_size": env("THION_CONTEXT_SIZE", "4096", "LLM_CONTEXT_SIZE"),
            "max_output_tokens": env("THION_MAX_OUTPUT_TOKENS", "2048", "LLM_MAX_OUTPUT_TOKENS"),
            "temperature": env("THION_TEMPERATURE", "0.2", "LLM_TEMPERATURE"),
            "json_object": env("THION_JSON_OBJECT", "1", "LLM_JSON_OBJECT"),
        })]
    by_id = {m.id: m for m in models}
    if not by_id or len(by_id) != len(models):
        raise ValueError("THION_MODELS must contain unique canonical model IDs")
    docs_url = thion_env("DOCS_URL")
    if docs_url and QUILL not in by_id:
        docs = ChatModel(id=QUILL, name=PRODUCTS[QUILL][0], base_url=docs_url,
                         upstream_model=thion_env("DOCS_MODEL", "docs08"), provider=thion_env("DOCS_PROVIDER", "openai-compatible"),
                         context_size=int(thion_env("DOCS_CONTEXT_SIZE", "4096")), max_output_tokens=int(thion_env("DOCS_MAX_OUTPUT_TOKENS", "2048")),
                         temperature=0, disable_thinking=enabled_env("ENGINE_DISABLE_THINKING"),
                         lora_adapter_id=thion_env("DOCS_LORA_ID"), lora_adapter_path=thion_env("DOCS_LORA_PATH"),
                         lora_adapter_scale=float(thion_env("DOCS_LORA_SCALE", "1")))
        by_id[QUILL] = docs
    if QUILL in by_id and QUILL_RAW not in by_id:
        docs = by_id[QUILL]
        by_id[QUILL_RAW] = docs.model_copy(update={"id": QUILL_RAW, "name": PRODUCTS[QUILL_RAW][0], "description": PRODUCTS[QUILL_RAW][3], "engine": "raw", "engine_version": None, "internal": True, "visibility": "admin", "is_default": False})
    # An additional adapter on the existing Quill base. Registration still
    # requires the exact adapter path in llama.cpp on every availability check.
    guide_path = os.getenv("THION_QUILL12_LORA_PATH")
    guide_id = os.getenv("THION_GUIDE_MODEL")
    source = by_id.get(QUILL)
    if (guide_id and guide_id not in by_id and guide_path and source and source.enabled
            and source.provider == "llamacpp" and source.lora_adapter_path
            and all(m.lora_adapter_path != guide_path for m in by_id.values())):
        by_id[guide_id] = ChatModel.model_validate({
            **source.model_dump(), "id": guide_id, "name": "THION 1.2 Quill",
            "family": "quill", "version": "1.2", "description": "GuideStudio manual outlines",
            "engine": "raw", "is_default": False, "lora_adapter_id": None,
            "lora_adapter_path": guide_path, "lora_adapter_scale": 1.0,
            "disable_thinking": True, "temperature": 0,
        })
    adapters = [m for m in by_id.values() if m.lora_adapter_path or m.lora_adapter_id is not None]
    for model_id, model in tuple(by_id.items()):
        if model.lora_adapter_id is not None and not model.lora_adapter_path:
            raise ValueError(f"{model_id}: adapter_path is required")
        if model.lora_adapter_path and (model.provider != "llamacpp" or model.lora_adapter_scale <= 0):
            raise ValueError(f"{model_id}: a positive llama.cpp adapter scale is required")
        if model_id == QUILL_LEGACY and (not model.lora_adapter_path or (QUILL in by_id and model.lora_adapter_path == by_id[QUILL].lora_adapter_path)):
            by_id[model_id] = model.model_copy(update={"enabled": False})
            continue
        shared = model.provider == "llamacpp" and any(adapter.base_url == model.base_url for adapter in adapters)
        requested_engine = model.engine_version or thion_env("ENGINE_VERSION", DOCS_ENGINE_VERSION)
        update = {"shared_lora": shared, "engine_version": None}
        if model.document_engine and enabled_env("ENGINE_ENABLED"):
            if requested_engine != DOCS_ENGINE_VERSION:
                update["enabled"] = False
            else:
                update["engine_version"] = DOCS_ENGINE_VERSION
        if shared and not model.lora_adapter_path and model.lora_adapter_id is None:
            update["lora_adapter_id"] = next((a.lora_adapter_id for a in adapters if a.base_url == model.base_url and a.lora_adapter_id is not None), None)
        by_id[model_id] = model.model_copy(update=update)
    default_id = canonical_model_id(env("THION_DEFAULT_MODEL", ""))
    if default_id and default_id not in by_id:
        raise ValueError("THION_DEFAULT_MODEL is not registered")
    default = by_id.get(default_id) if default_id else next((m for m in by_id.values() if m.is_default), None)
    default = default or next((m for m in by_id.values() if m.allowed()), None)
    if not default or not default.allowed():
        raise ValueError("THION_DEFAULT_MODEL must name an enabled public text model")
    return {key: model.model_copy(update={"is_default": key == default.id}) for key, model in by_id.items()}
