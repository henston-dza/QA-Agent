"""Environment loading helpers for local development."""

from __future__ import annotations

import os
from pathlib import Path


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


def load_environment(env_file: Path | None = None) -> Path | None:
    """Load a local .env file without overriding already-set environment vars."""

    candidate = env_file or Path(__file__).resolve().parent.parent.parent / ".env"
    if not candidate.exists():
        return None

    for raw_line in candidate.read_text(encoding="utf-8").splitlines():
        parsed = _parse_env_line(raw_line)
        if parsed is None:
            continue
        key, value = parsed
        os.environ.setdefault(key, value)

    return candidate
