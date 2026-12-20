import os
from pathlib import Path

from .core.model_registry import ChatModel, enabled_env, env, load_models, thion_env

LLM_URL = env("THION_MODEL_URL", "http://127.0.0.1:18184/v1", "LLM_URL").rstrip("/")
LLM_MODEL = env("THION_UPSTREAM_MODEL", "neko-4b", "LLM_MODEL")
ORIGINS = set(os.getenv("CHAT_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173").split(","))
SECURE_COOKIE = os.getenv("SECURE_COOKIE", "1") == "1"
COOKIE = "neko_session"  # Existing login cookies remain valid.

THION_ENGINE_ENABLED = enabled_env("ENGINE_ENABLED")
THION_ENGINE_VERSION = thion_env("ENGINE_VERSION", "03.2")
THION_ENGINE_MAX_RETRIES = min(1, max(0, int(thion_env("ENGINE_MAX_RETRIES", "1"))))
THION_ENGINE_VALIDATION_ENABLED = enabled_env("ENGINE_VALIDATION_ENABLED")
THION_ENGINE_POSTPROCESS_ENABLED = enabled_env("ENGINE_POSTPROCESS_ENABLED")
THION_ENGINE_DEBUG = enabled_env("ENGINE_DEBUG", False)
THION_ENGINE_DO_SAMPLE = enabled_env("ENGINE_DO_SAMPLE", False)
THION_ENGINE_REPETITION_PENALTY = float(thion_env("ENGINE_REPETITION_PENALTY", "1.05"))

CHAT_MODELS = load_models()
DEFAULT_CHAT_MODEL = next(model for model in CHAT_MODELS.values() if model.is_default)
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
