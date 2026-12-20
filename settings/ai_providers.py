"""Single source of truth for AI provider presets and request defaults."""

from __future__ import annotations

from dataclasses import dataclass

import keyring

from app_info import APP_NAME

_AI_API_KEY_ENTRY = "ai_api_key"
DEFAULT_AI_TEMPERATURE = 0.2
DEFAULT_AI_MAX_TOKENS = 2048
DEFAULT_AI_TIMEOUT_SEC = 30.0
DEFAULT_ANTHROPIC_VERSION = "2023-06-01"


@dataclass(frozen=True)
class AIProviderSpec:
    """Configuration preset for a supported AI provider."""

    name: str
    default_base_url: str
    default_model: str
    api_kind: str = "openai"  # "openai", "gemini", or "anthropic"
    model_placeholder: str = ""
    is_local: bool = False


AI_PROVIDERS: tuple[AIProviderSpec, ...] = (
    AIProviderSpec(
        name="OpenAI",
        default_base_url="https://api.openai.com/v1",
        default_model="gpt-4o-mini",
        model_placeholder="e.g. gpt-4o-mini",
    ),
    AIProviderSpec(
        name="Groq",
        default_base_url="https://api.groq.com/openai/v1",
        default_model="llama-3.3-70b-versatile",
        model_placeholder="e.g. llama-3.3-70b-versatile",
    ),
    AIProviderSpec(
        name="Google Gemini",
        default_base_url="https://generativelanguage.googleapis.com/v1beta/models",
        default_model="gemini-1.5-flash",
        api_kind="gemini",
        model_placeholder="e.g. gemini-1.5-flash",
    ),
    AIProviderSpec(
        name="Anthropic Claude",
        default_base_url="https://api.anthropic.com/v1/messages",
        default_model="claude-3-5-sonnet-20241022",
        api_kind="anthropic",
        model_placeholder="e.g. claude-3-5-sonnet-20241022",
    ),
    AIProviderSpec(
        name="Ollama (Local)",
        default_base_url="http://localhost:11434/v1",
        default_model="llama3",
        model_placeholder="e.g. qwen2.5-coder:14b",
        is_local=True,
    ),
    AIProviderSpec(
        name="Custom (OpenAI-compatible)",
        default_base_url="",
        default_model="gpt-4o-mini",
        model_placeholder="e.g. model-name",
    ),
)

_BY_NAME: dict[str, AIProviderSpec] = {p.name.lower(): p for p in AI_PROVIDERS}


def get_ai_provider(name: str | None) -> AIProviderSpec:
    """Resolve a provider preset by display name or substring; falls back to OpenAI."""
    raw = (name or "").strip().lower()
    if raw in _BY_NAME:
        return _BY_NAME[raw]
    if "gemini" in raw:
        return _BY_NAME["google gemini"]
    if "claude" in raw or "anthropic" in raw:
        return _BY_NAME["anthropic claude"]
    if "groq" in raw:
        return _BY_NAME["groq"]
    if "ollama" in raw or "local" in raw:
        return _BY_NAME["ollama (local)"]
    if "custom" in raw:
        return _BY_NAME["custom (openai-compatible)"]
    return _BY_NAME["openai"]


def get_ai_api_key() -> str:
    """Read the AI provider API key from the OS credential store."""
    try:
        return keyring.get_password(APP_NAME, _AI_API_KEY_ENTRY) or ""
    except Exception:
        return ""


def save_ai_api_key(api_key: str) -> None:
    """Persist or clear the AI provider API key in the OS credential store."""
    cleaned = (api_key or "").strip()
    try:
        if cleaned:
            keyring.set_password(APP_NAME, _AI_API_KEY_ENTRY, cleaned)
        else:
            keyring.delete_password(APP_NAME, _AI_API_KEY_ENTRY)
    except Exception:
        pass
