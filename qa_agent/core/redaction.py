"""Centralized redaction utility for sensitive data.

All sensitive values MUST pass through this module before reaching:
logs, telemetry, action history, decision events, reports, JSON,
database, artifacts, or GitHub Actions logs.
"""
from __future__ import annotations

import json
import re
import traceback
from collections.abc import Iterable
from dataclasses import fields, is_dataclass
from html.entities import codepoint2name
from typing import Any
from urllib.parse import quote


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
    # Authorization header values  (Basic …, Token …, etc.), also in a JSON text
    ("AUTH_HEADER", re.compile(
        r'(?i)((?:authorization|x-api-key|x-auth-token)["\']?\s*[:=]\s*["\']?)(?:(?:basic|bearer|digest|token|negotiate|apikey)\s+)?[^\s"\']+'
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
    # Passwords in addresses  (postgresql://user:password@host)
    ("ADDRESS_PASSWORD", re.compile(
        r'(?i)(\b[a-z][a-z0-9+.\-]*://[^\s:/@?#"\'\\]*:)[^\s/@?#"\'\\]+(?=@)'
    )),
    # Tokens in addresses  (/reset?token=…)
    ("ADDRESS_TOKEN", re.compile(
        r'(?i)([?&#;][\w\-]*(?:token|secret|password|passwd|pwd|signature)=)[^&\s"\'<>#\\]+'
    )),
]

REDACTED = _REDACTED = "[REDACTED]"
_ADDRESS_PASSWORD, _ADDRESS_TOKEN = (pattern for name, pattern in _PATTERNS if name.startswith("ADDRESS_"))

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
SENSITIVE_HEADER_NAMES = _SENSITIVE_HEADER_NAMES = frozenset({
    "authorization", "cookie", "set-cookie", "x-api-key",
    "x-auth-token", "proxy-authorization",
})
_SENSITIVE_HEADER_WORDS = re.compile(r"(?i)auth|key|token|secret|pass|session|cookie|signature|credential")
# Values that a website hands out are tokens from this length on. Shorter ones are settings such as "en".
_SHORTEST_TOKEN = 8
_ENTITIES = {**codepoint2name, ord("'"): "apos"}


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
        elif name in ("BEARER_TOKEN", "ADDRESS_PASSWORD", "ADDRESS_TOKEN"):
            result = pattern.sub(lambda m: m.group(1) + _REDACTED, result)
        elif name in ("AUTH_HEADER", "API_KEY", "WEBHOOK_SECRET"):
            # Keep the key name, redact the value
            result = pattern.sub(
                lambda m: m.group(1) + _REDACTED if m.lastindex else _REDACTED, result
            )
        else:
            result = pattern.sub(_REDACTED, result)
    return result


def redact_tokens(text: str) -> str:
    """Only take out signed tokens, for contents whose other words must stay as they are, such as a recorded script."""
    return _PATTERNS[0][1].sub(_REDACTED, text)


def redact_addresses(text: str) -> str:
    """Only take out what stands in addresses, for texts that a tester reads, such as "Enter the password: at least 8 characters"."""
    for pattern in (_ADDRESS_PASSWORD, _ADDRESS_TOKEN):
        text = pattern.sub(rf"\g<1>{_REDACTED}", text)
    return text


def tokens_in_addresses(text: str) -> list[str]:
    """The values behind ``?token=``, for ``Secrets.with_tokens``."""
    return [match[0].partition("=")[2] for match in _ADDRESS_TOKEN.finditer(text)]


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


class Secrets:
    """Confidential values that are known by their wording, such as the password of the test account.

    The patterns above recognise a token by its form. A password looks like any other word, so it has to be searched for
    itself, in every spelling that an address, a form, a JSON text or a page uses for it. A password that is an ordinary
    word, such as "demo", is only replaced where it stands as a value; otherwise no report could mention a demo page.
    """

    def __init__(self, values: Iterable[str] = (), tokens: Iterable[str] = ()) -> None:
        known = {str(value) for value in values if value}
        self._words = {value for value in known if len(value) < 4 or (value.isalpha() and len(value) < 12)}
        self._values = (known - self._words) | {token for token in tokens if len(token) >= _SHORTEST_TOKEN}
        self._patterns = [re.compile("".join(map(_any_spelling, value))) for value in sorted(self._values, key=len, reverse=True)]
        self._word_as_value = re.compile(rf"""(?<=["'=])(?:{"|".join(map(re.escape, self._words))})(?=["'&]|$)""") if self._words else None

    def __bool__(self) -> bool:
        return bool(self._values or self._words)

    def with_tokens(self, tokens: Iterable[str]) -> "Secrets":
        """The same and values that a website handed out, such as the cookie of a session."""
        return Secrets(self._words | self._values, tokens)

    def remove(self, text: str) -> str:
        """The same text without the values."""
        for pattern in self._patterns:
            text = pattern.sub(_REDACTED, text)
        return self._word_as_value.sub(_REDACTED, text) if self._word_as_value else text

    def remove_from_value(self, text: str) -> str:
        """Like ``remove``, for something that was typed or sent and may be the password itself."""
        return _REDACTED if text in self._words else self.remove(text)

    def remove_from_bytes(self, data: bytes) -> bytes:
        """The same content; one that is not text is only changed where a value stands in it literally."""
        try:
            return self.remove(data.decode("utf-8")).encode("utf-8")
        except UnicodeDecodeError:
            for value in self._values:
                data = data.replace(value.encode("utf-8"), _REDACTED.encode())
            return data

    def remove_within(self, record: Any) -> Any:
        """Remove the values, and the tokens in addresses, from everything that a result consists of. Its objects are changed themselves."""
        if is_dataclass(record) and not isinstance(record, type):
            for spec in fields(record):
                value = getattr(record, spec.name)
                cleaned = self.remove_within(value)
                if cleaned is not value:
                    setattr(record, spec.name, cleaned)
            return record
        if isinstance(record, list):
            record[:] = [self.remove_within(entry) for entry in record]
            return record
        if isinstance(record, dict):
            for key in list(record):  # some are addresses
                value = record.pop(key)
                record[self.remove_within(key)] = self.remove_within(value)
            return record
        if type(record) is tuple:
            return tuple(self.remove_within(entry) for entry in record)
        return redact_addresses(self.remove(record)) if type(record) is str else record


def _any_spelling(character: str) -> str:
    """A pattern for one character of a value, however an address, a form, a JSON text or a page writes it."""
    if character.isascii() and character.isalnum():
        return character
    if character == "\\":  # doubled each time a text is put into another one
        return r"(?:\\+|%5[cC]|&#92;|&#x5[cC];)"
    code, in_address = ord(character), quote(character, safe="")
    spellings = {character, in_address, in_address.lower(), json.dumps(character)[1:-1], f"\\u{code:04X}", f"&#{code};", f"&#{code:03};", f"&#x{code:x};", f"&#x{code:X};"}
    if code in _ENTITIES:
        spellings.add(f"&{_ENTITIES[code]};")
    if code < 256:
        spellings.add(f"%{code:02X}")  # in the address of a page that is not written in UTF-8
    if character == " ":
        spellings.add("+")
    return rf"\\*(?:{'|'.join(map(re.escape, sorted(spellings, key=len, reverse=True)))})"


def confidential_headers(*groups: dict[str, str] | None) -> list[str]:
    """The values of configured headers that work like a password, for ``Secrets``."""
    found: list[str] = []
    for name, value in ((str(name), str(value)) for group in groups for name, value in (group or {}).items()):
        if _SENSITIVE_HEADER_WORDS.search(name) or len(value) >= 20:
            found += [value, *value.split(" ")[1:]]  # also the token of "Bearer <token>"
    return found


def traceback_for_log(error: BaseException, secrets: Secrets | None = None) -> str:
    """Where and why something went wrong. Browser errors repeat what was typed and requested, so secrets are taken out."""
    return redact_text((secrets or Secrets()).remove("".join(traceback.format_exception(error)))).rstrip()


def without_path(url: Any) -> str:
    """The host of an address whose path works like a password, as for chat webhooks."""
    scheme, separator, rest = str(url or "").partition("://")
    return f"{scheme}://{re.split(r'[/?#]', rest)[0].rpartition('@')[2]}/{_REDACTED}" if separator else _REDACTED


def redact_headers(headers: dict[str, str]) -> dict[str, str]:
    """Redact sensitive HTTP header values."""
    result: dict[str, str] = {}
    for key, value in headers.items():
        if key.lower() in _SENSITIVE_HEADER_NAMES:
            result[key] = _REDACTED
        else:
            result[key] = value
    return result
