"""QA target URL resolution and validation helpers."""

from __future__ import annotations

from urllib.parse import urlparse


class TargetUrlConfigurationError(ValueError):
    """Raised when a QA target URL is missing or invalid."""


def validate_target_url(url: str | None, *, source: str = "QA target URL") -> str:
    """Validate that a target URL is present and uses HTTP/HTTPS."""

    candidate = str(url or "").strip()
    if not candidate:
        raise TargetUrlConfigurationError(f"{source} is required.")

    parsed = urlparse(candidate)
    if parsed.scheme not in {"http", "https"}:
        raise TargetUrlConfigurationError(f"{source} must start with http:// or https://.")
    if not parsed.netloc:
        raise TargetUrlConfigurationError(f"{source} must include a hostname.")

    return candidate


def resolve_target_url(dispatch_target_url: str | None, secret_target_url: str | None) -> str:
    """Resolve workflow target URL with precedence: dispatch input, then secret."""

    dispatch_value = str(dispatch_target_url or "").strip()
    secret_value = str(secret_target_url or "").strip()
    selected = dispatch_value or secret_value
    if not selected:
        raise TargetUrlConfigurationError(
            "Missing QA target URL. Provide workflow_dispatch input 'target_url' "
            "or configure the QA_TARGET_URL secret."
        )
    return validate_target_url(selected)
