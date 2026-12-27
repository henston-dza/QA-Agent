"""Takes confidential values out of the recordings of a browser session.

The browser records every request with its form data, headers and cookies, and every action with the text it typed.
Whoever may open a report could read the password of the test account there, or continue its session.
"""
from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from zipfile import ZIP_DEFLATED, ZipFile, is_zipfile

from qa_agent.core.redaction import REDACTED, SENSITIVE_HEADER_NAMES, Secrets, redact_addresses, redact_tokens, tokens_in_addresses

logger = logging.getLogger(__name__)


def clean_recording(path: Path, secrets: Secrets) -> bool:
    """Rewrite a HAR file or a trace without passwords, cookies and tokens.

    A recording that cannot be read is removed, because nobody knows what it contains. Returns whether there is one to show.
    """
    if not path.is_file():
        return False
    cleaned = path.with_name(f"{path.name}.cleaned")
    try:
        if is_zipfile(path):
            _clean_trace(path, cleaned, secrets)
        else:
            log = json.loads(path.read_text(encoding="utf-8"))
            cleaned.write_text(json.dumps(_without(log, secrets.with_tokens(_session_values(log))), ensure_ascii=False), encoding="utf-8")
        cleaned.replace(path)
        return True
    except Exception as exc:
        logger.warning("The recording %s could not be cleaned (%s) and is not kept.", path.name, type(exc).__name__)
        for file in (path, cleaned):
            file.unlink(missing_ok=True)
        return False


def _clean_trace(path: Path, cleaned: Path, secrets: Secrets) -> None:
    """A trace is an archive with lists of events, one JSON object per line, and the contents they refer to."""
    with ZipFile(path) as trace, ZipFile(cleaned, "w", ZIP_DEFLATED) as target:
        events = {entry: [json.loads(line) for line in trace.read(entry).decode("utf-8").splitlines() if line.strip()] for entry in trace.namelist() if entry.endswith((".trace", ".network"))}
        secrets = secrets.with_tokens(value for lines in events.values() for value in _session_values(lines))
        for entry in trace.namelist():
            if entry in events:
                target.writestr(entry, "".join(json.dumps(_without(line, secrets), ensure_ascii=False) + "\n" for line in events[entry]))
            else:
                target.writestr(entry, secrets.remove_from_bytes(trace.read(entry)))


def _session_values(node: Any) -> Iterator[str]:
    """What the website handed out in cookies, authorization headers and addresses. It also occurs elsewhere, for example in log lines."""
    if isinstance(node, str):
        yield from tokens_in_addresses(node)
    elif isinstance(node, list):
        for entry in node:
            yield from _session_values(entry)
    elif isinstance(node, dict):
        name, value = str(node.get("name", "")).lower(), node.get("value")
        if isinstance(value, str) and name in SENSITIVE_HEADER_NAMES:
            if name == "set-cookie":  # the attributes behind the first part, such as Path, are no secrets
                pairs = [line.split(";")[0] for line in value.splitlines()]
            else:
                pairs = value.split(";") if name == "cookie" else [f"={value}", *(f"={part}" for part in value.split(" ")[1:])]
            yield from (pair.partition("=")[2].strip() for pair in pairs)
        for key, entry in node.items():
            if key == "cookies" and isinstance(entry, list):
                yield from (str(cookie.get("value", "")) for cookie in entry if isinstance(cookie, dict))
            if key != "text":
                yield from _session_values(entry)


def _without(node: Any, secrets: Secrets, *, is_content: bool = False) -> Any:
    """A copy without secrets. Contents, such as a whole script, are only changed where a known value stands in them."""
    if isinstance(node, str):
        text = redact_tokens(secrets.remove_from_value(node))
        return text if is_content else redact_addresses(text)
    if isinstance(node, list):
        return [_without(entry, secrets) for entry in node]
    if not isinstance(node, dict):
        return node
    cleaned = {key: _without(entry, secrets, is_content=key == "text") for key, entry in node.items()}
    if isinstance(node.get("value"), str) and str(node.get("name", "")).lower() in SENSITIVE_HEADER_NAMES:
        cleaned["value"] = REDACTED
    for cookie in cleaned["cookies"] if isinstance(cleaned.get("cookies"), list) else []:
        if isinstance(cookie, dict) and "value" in cookie:
            cookie["value"] = REDACTED
    return cleaned
