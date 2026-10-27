"""Centralized redaction utility for sensitive data.

All sensitive values MUST pass through this module before reaching:
logs, telemetry, action history, decision events, reports, JSON,
database, artifacts, or GitHub Actions logs.
"""
from __future__ import annotations

import json
import re
from typing import Any


# ---------------------------------------------------------------------------
# Pattern definitions
# ---------------------------------------------------------------------------

_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    # JWTs  (header.payload.signature – base64url segments)
    ("JWT", re.compile(
        r'eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{2,}'
    )),
    # Bearer tokens  (Authorization: Bearer …)
    ("BEARER_TOKEN", re.compile(
        r'(?i)(bearer\s+)[A-Za-z0-9_\-./+]{8,}'
    )),
    # Authorization header values  (Basic …, Token …, etc.)
    ("AUTH_HEADER", re.compile(
        r'(?i)((?:authorization|x-api-key|x-auth-token)\s*[:=]\s*)\S+'
    )),
    # API keys  (common env-var patterns and inline assignments)
    ("API_KEY", re.compile(
        r'(?i)(?:api[_-]?key|apikey|api[_-]?secret|secret[_-]?key)\s*[:=]\s*\S+'
    )),
    # Webhook secrets / URLs with tokens
    ("WEBHOOK_SECRET", re.compile(
        r'(?i)(?:webhook[_-]?secret|webhook[_-]?token)\s*[:=]\s*\S+'
    )),
    # Session IDs  (common cookie names)
    ("SESSION_ID", re.compile(
        r'(?i)(?:session[_-]?id|sid|jsessionid|phpsessid|asp\.net_sessionid)\s*=\s*[A-Za-z0-9_\-./+]{8,}'
    )),
    # Generic cookie values  (name=value in Set-Cookie / Cookie headers)
    ("COOKIE", re.compile(
        r'(?i)(?:set-cookie|cookie)\s*:\s*.+'
    )),
    # Passwords  (password=… or "password": "…")
    ("PASSWORD", re.compile(
        r'(?i)(password\s*[:=]\s*)("[^"]*"|\'[^\']*\'|\S+)'
    )),
    # Password JSON  ("password": "value")
    ("PASSWORD_JSON", re.compile(
        r'(?i)("password"\s*:\s*)"[^"]*"'
    )),
]

_REDACTED = "[REDACTED]"

# Non-sensitive authentication and browser configuration keys preserved intact
_NON_SENSITIVE_CONFIG_KEYS = frozenset({
    "username_selector",
    "password_selector",
    "submit_selector",
    "authenticated_selector",
    "authenticated_url",
    "session_cookie_name",
    "auth_token_key",
})

# Keys considered sensitive in dicts/JSON
_SENSITIVE_KEYS = frozenset({
    "password", "api_key", "apikey", "api_secret", "secret_key",
    "secret", "token", "access_token", "refresh_token",
    "authorization", "bearer", "cookie", "session_id", "sid",
    "webhook_secret", "webhook_token",
    "x_api_key", "x_auth_token", "proxy_authorization",
    "set_cookie", "jwt", "auth_token",
})

# Header names considered sensitive
_SENSITIVE_HEADER_NAMES = frozenset({
    "authorization", "cookie", "set-cookie", "x-api-key",
    "x-auth-token", "proxy-authorization",
})


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def redact_text(text: str) -> str:
    """Redact all sensitive patterns from a plain-text string."""
    if not isinstance(text, str):
        return text
    result = text
    for name, pattern in _PATTERNS:
        if name == "PASSWORD":
            result = pattern.sub(lambda m: m.group(1) + _REDACTED, result)
        elif name == "PASSWORD_JSON":
            result = pattern.sub(lambda m: m.group(1) + f'"{_REDACTED}"', result)
        elif name in ("BEARER_TOKEN",):
            result = pattern.sub(lambda m: m.group(1) + _REDACTED, result)
        elif name in ("AUTH_HEADER", "API_KEY", "WEBHOOK_SECRET"):
            # Keep the key name, redact the value
            result = pattern.sub(
                lambda m: m.group(1) + _REDACTED if m.lastindex else _REDACTED, result
            )
        else:
            result = pattern.sub(_REDACTED, result)
    return result


def redact_dict(data: dict[str, Any]) -> dict[str, Any]:
    """Deep-redact all sensitive values in a dictionary while preserving legitimate config."""
    if not isinstance(data, dict):
        return data
    result: dict[str, Any] = {}
    for key, value in data.items():
        key_lower = key.lower().replace("-", "_")

        # 1. Non-sensitive configuration keys are preserved intact
        if key_lower in _NON_SENSITIVE_CONFIG_KEYS:
            result[key] = value

        # 2. Known sensitive keys (passwords, tokens, secrets, cookies, auth headers)
        elif key_lower in _SENSITIVE_KEYS:
            if isinstance(value, dict):
                result[key] = {k: _REDACTED for k in value}
            else:
                result[key] = _REDACTED

        # 3. Credentials container dictionary: recurse and redact secrets while preserving config
        elif key_lower in ("credentials", "credential"):
            if isinstance(value, dict):
                redacted_creds = redact_dict(value)
                if "username" in redacted_creds and redacted_creds["username"]:
                    redacted_creds["username"] = _REDACTED
                result[key] = redacted_creds
            else:
                result[key] = _REDACTED

        # 4. Nested dictionaries: recurse
        elif isinstance(value, dict):
            result[key] = redact_dict(value)

        # 5. Nested lists: process items
        elif isinstance(value, list):
            result[key] = [
                redact_dict(item) if isinstance(item, dict)
                else redact_text(item) if isinstance(item, str)
                else item
                for item in value
            ]

        # 6. String values: redact sensitive patterns
        elif isinstance(value, str):
            result[key] = redact_text(value)

        else:
            result[key] = value

    return result


def redact_json(text: str) -> str:
    """Parse a JSON string, redact sensitive values, and re-serialize.

    If text is not valid JSON, falls back to ``redact_text``.
    """
    if not isinstance(text, str):
        return text
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return redact_text(text)
    if isinstance(data, dict):
        return json.dumps(redact_dict(data))
    if isinstance(data, list):
        return json.dumps([
            redact_dict(item) if isinstance(item, dict)
            else redact_text(item) if isinstance(item, str)
            else item
            for item in data
        ])
    return redact_text(text)


def redact_for_log(message: str) -> str:
    """Convenience wrapper for log output redaction."""
    return redact_text(message)


def redact_evidence_detail(detail: str) -> str:
    """Redact sensitive content from evidence detail strings."""
    return redact_text(detail)


def redact_headers(headers: dict[str, str]) -> dict[str, str]:
    """Redact sensitive HTTP header values."""
    result: dict[str, str] = {}
    for key, value in headers.items():
        if key.lower() in _SENSITIVE_HEADER_NAMES:
            result[key] = _REDACTED
        else:
            result[key] = value
    return result
