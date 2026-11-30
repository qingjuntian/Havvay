"""Configuration for chat model providers.

The provider registry keeps Agent independent from vendor-specific environment
variable names and provides one configuration shape for all OpenAI-compatible APIs.
"""

from dataclasses import dataclass
import os
from typing import Iterable, Optional, Sequence


@dataclass(frozen=True)
class ModelConfig:
    name: str
    api_key: str
    base_url: Optional[str]
    model: str
    system_prompt: str


_DEFAULT_SYSTEM_PROMPT = (
    "你是一个安全、有帮助、准确的 AI 助手。请使用用户的语言回答用户的问题。"
)

_MOONSHOT_SYSTEM_PROMPT = (
    "你是由 Moonshot AI 提供的人工智能助手，你更擅长中文和英文的对话。"
    "你会为用户提供安全、有帮助、准确的回答。Moonshot AI 为专有名词，不可翻译成其他语言。"
)


def _first_env(names: Iterable[str]) -> Optional[str]:
    for name in names:
        value = os.getenv(name)
        if value:
            return value
    return None


def resolve_model_provider(provider: Optional[str] = None) -> ModelConfig:
    """Resolve a provider name into its API key, base URL and model."""
    provider = (provider or os.getenv("MODEL_PROVIDER", "moonshot")).strip().lower()

    if provider == "local":
        return ModelConfig(
            name="local",
            api_key="",
            base_url=None,
            model=os.getenv("LOCAL_MODEL", "google/flan-t5-small"),
            system_prompt=_DEFAULT_SYSTEM_PROMPT,
        )

    if provider == "moonshot":
        api_key = _first_env(("MOONSHOT_API_KEY", "KIMI_API_KEY", "KIMIAPIKEY"))
        if not api_key:
            raise RuntimeError(
                "Missing API key for MODEL_PROVIDER=moonshot. "
                "Set MOONSHOT_API_KEY (or KIMI_API_KEY)."
            )
        return ModelConfig(
            name="moonshot",
            api_key=api_key,
            base_url=os.getenv("MOONSHOT_API_BASE", "https://api.moonshot.cn/v1"),
            model=os.getenv("MOONSHOT_MODEL", "kimi-k3"),
            system_prompt=_MOONSHOT_SYSTEM_PROMPT,
        )

    if provider == "deepseek":
        api_key = _first_env(("DEEPSEEK_API_KEY",))
        if not api_key:
            raise RuntimeError(
                "Missing API key for MODEL_PROVIDER=deepseek. Set DEEPSEEK_API_KEY."
            )
        return ModelConfig(
            name="deepseek",
            api_key=api_key,
            base_url=os.getenv("DEEPSEEK_API_BASE", "https://api.deepseek.com"),
            model=os.getenv("DEEPSEEK_MODEL", "deepseek-flash"),
            system_prompt=_DEFAULT_SYSTEM_PROMPT,
        )

    if provider in ("openai", "openai-compatible"):
        api_key = _first_env(("OPENAI_COMPATIBLE_API_KEY", "OPENAI_API_KEY") if provider == "openai-compatible" else ("OPENAI_API_KEY",))
        if not api_key:
            raise RuntimeError(
                f"Missing API key for MODEL_PROVIDER={provider}. "
                "Set OPENAI_COMPATIBLE_API_KEY or OPENAI_API_KEY."
            )
        base_url = os.getenv(
            "OPENAI_COMPATIBLE_API_BASE",
            os.getenv("OPENAI_API_BASE") if provider == "openai" else None,
        )
        model = os.getenv(
            "OPENAI_COMPATIBLE_MODEL",
            os.getenv("OPENAI_MODEL", "gpt-4o-mini") if provider == "openai" else "gpt-4o-mini",
        )
        return ModelConfig(
            name=provider,
            api_key=api_key,
            base_url=base_url,
            model=model,
            system_prompt=_DEFAULT_SYSTEM_PROMPT,
        )

    raise RuntimeError(
        f"Unknown MODEL_PROVIDER={provider!r}. "
        "Use moonshot, deepseek, openai, openai-compatible, or local."
    )
