from __future__ import annotations

from urllib.parse import urlparse, urlunparse

from qa_agent.core.models import RunRequest


class SafetyError(ValueError):
    pass


def validate_scope(request: RunRequest) -> None:
    parsed = urlparse(request.url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise SafetyError("url must be an absolute http(s) URL")
    if request.environment.strip().lower() in {"prod", "production"} and not request.allow_production:
        raise SafetyError("production testing requires allow_production=true")
    if request.max_pages < 1 or request.max_pages > 100:
        raise SafetyError("max_pages must be between 1 and 100")
    if request.max_depth < 0 or request.max_depth > 5:
        raise SafetyError("max_depth must be between 0 and 5")
    if request.allow_active_security_probes and not request.security_authorized:
        raise SafetyError("active security probes require security_authorized=true")
    if request.load_test_authorized and request.environment.strip().lower() in {"prod", "production"}:
        raise SafetyError("load testing is blocked against production targets")


def same_origin(candidate: str, target: str) -> bool:
    return urlparse(candidate).netloc == urlparse(target).netloc


def canonical_url(value: str) -> str:
    """Normalize crawl keys so `/` and an empty root path are one page."""
    parsed = urlparse(value)
    path = parsed.path or "/"
    if path != "/":
        path = path.rstrip("/") or "/"
    return urlunparse((parsed.scheme.lower(), parsed.netloc.lower(), path, "", parsed.query, ""))


def safety_check(request: RunRequest) -> list[str]:
    """Validate request scope and return list of safety failure messages if any."""
    try:
        validate_scope(request)
        return []
    except SafetyError as exc:
        return [str(exc)]
