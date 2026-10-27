"""Environment loading helpers for local development and AI provider configuration."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

try:
    from dotenv import load_dotenv as _load_dotenv
except ImportError:
    _load_dotenv = None


@dataclass(slots=True)
class AIConfig:
    provider: str = ""
    model: str = ""
    api_key: str = ""
    base_url: str = ""

    @property
    def has_provider(self) -> bool:
        return bool(self.provider)

    @property
    def has_key(self) -> bool:
        return bool(self.api_key)


def _parse_env_line(line: str) -> tuple[str, str] | None:
    stripped = line.strip()
    if not stripped or stripped.startswith("#") or "=" not in stripped:
        return None
    key, value = stripped.split("=", 1)
    key = key.strip()
    value = value.strip().strip('"').strip("'")
    if not key:
        return None
    return key, value


def _manual_load_env(candidate: Path) -> None:
    for raw_line in candidate.read_text(encoding="utf-8").splitlines():
        parsed = _parse_env_line(raw_line)
        if parsed is None:
            continue
        key, value = parsed
        os.environ.setdefault(key, value)


def _first_non_empty(*values: Iterable[str]) -> str:
    for value in values:
        if value is not None:
            candidate = str(value).strip()
            if candidate:
                return candidate
    return ""


def load_environment(env_file: Path | None = None) -> Path | None:
    """Load a local .env file without overriding already-set environment vars."""

    candidate = env_file or Path(__file__).resolve().parent.parent.parent / ".env"
    if not candidate.exists():
        return None

    if _load_dotenv is not None:
        _load_dotenv(dotenv_path=str(candidate), override=False)
    else:
        _manual_load_env(candidate)

    log_ai_configuration()
    return candidate


def _normalize_provider(provider: str) -> str:
    return str(provider or "").strip().lower()


def _get_env(name: str) -> str:
    return str(os.environ.get(name, "") or "").strip()


def _resolve_provider_from_fallbacks(provider: str) -> str:
    if provider:
        return provider
    if _get_env("AI_API_KEY") or _get_env("OPENAI_API_KEY"):
        return "openai"
    if _get_env("ANTHROPIC_API_KEY"):
        return "anthropic"
    if _get_env("GOOGLE_API_KEY"):
        return "google"
    if _get_env("AI_BASE_URL") and _get_env("AI_API_KEY"):
        return "openai_compatible"
    return ""


def _resolve_api_key(provider: str) -> str:
    if provider == "openai":
        return _first_non_empty(_get_env("AI_API_KEY"), _get_env("OPENAI_API_KEY"))
    if provider == "anthropic":
        return _first_non_empty(_get_env("AI_API_KEY"), _get_env("ANTHROPIC_API_KEY"))
    if provider == "google":
        return _first_non_empty(_get_env("AI_API_KEY"), _get_env("GOOGLE_API_KEY"))
    if provider == "openai_compatible":
        return _first_non_empty(_get_env("AI_API_KEY"), _get_env("OPENROUTER_API_KEY"), _get_env("OPENAI_API_KEY"))
    return ""


def _resolve_model(provider: str) -> str:
    if provider == "openai":
        return _first_non_empty(_get_env("AI_MODEL"), _get_env("OPENAI_MODEL"), "gpt-5.5")
    if provider == "openai_compatible":
        return _first_non_empty(_get_env("AI_MODEL"), _get_env("OPENAI_MODEL"), "gpt-5.5")
    if provider == "anthropic":
        return _first_non_empty(_get_env("AI_MODEL"), "claude-3.1")
    if provider == "google":
        return _first_non_empty(_get_env("AI_MODEL"), "gemini-3-flash-preview")
    return _first_non_empty(_get_env("AI_MODEL"), _get_env("OPENAI_MODEL"), "")


def _validate_ai_config(config: AIConfig) -> list[str]:
    diagnostics: list[str] = []
    if not config.provider:
        return diagnostics
    if config.provider not in {"openai", "anthropic", "google", "openai_compatible"}:
        diagnostics.append(f"Unsupported AI_PROVIDER '{config.provider}'. Supported providers: openai, anthropic, google, openai_compatible.")
        return diagnostics
    if config.provider == "openai" and not config.api_key:
        diagnostics.append("AI_PROVIDER=openai requires AI_API_KEY or OPENAI_API_KEY.")
    if config.provider == "anthropic" and not config.api_key:
        diagnostics.append("AI_PROVIDER=anthropic requires AI_API_KEY or ANTHROPIC_API_KEY.")
    if config.provider == "google" and not config.api_key:
        diagnostics.append("AI_PROVIDER=google requires AI_API_KEY or GOOGLE_API_KEY.")
    if config.provider == "openai_compatible":
        if not config.base_url:
            diagnostics.append("AI_PROVIDER=openai_compatible requires AI_BASE_URL.")
        if not config.api_key:
            diagnostics.append("AI_PROVIDER=openai_compatible requires AI_API_KEY or OPENROUTER_API_KEY.")
    return diagnostics


def read_ai_config() -> AIConfig:
    provider = _normalize_provider(_get_env("AI_PROVIDER"))
    provider = _resolve_provider_from_fallbacks(provider)
    model = _resolve_model(provider)
    api_key = _resolve_api_key(provider)
    base_url = _get_env("AI_BASE_URL")
    return AIConfig(provider=provider, model=model, api_key=api_key, base_url=base_url)


def log_ai_configuration() -> None:
    config = read_ai_config()
    key_status = "configured" if config.has_key else "NOT CONFIGURED"
    base_url = config.base_url or "default"
    reasoning_mode = "AI" if config.has_provider and config.has_key else "HEURISTIC FALLBACK"
    print("AI Configuration")
    print("----------------")
    print(f"Provider: {config.provider or 'none'}")
    print(f"Model: {config.model or 'none'}")
    print(f"API Key: {key_status}")
    print(f"Base URL: {base_url}")
    print(f"Reasoning Mode: {reasoning_mode}")
    for message in _validate_ai_config(config):
        print(f"Warning: {message}")
