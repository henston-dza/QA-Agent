"""How this server is set up, as far as its dashboard may know. Never contains a secret."""
from __future__ import annotations

import os
from typing import Any

from qa_agent.core.env import read_ai_config
from qa_agent.exports.background_runs import LIMITS, max_concurrent_runs, max_queued_runs


def _list(name: str) -> list[str]:
    return [entry.strip() for entry in os.environ.get(name, "").split(",") if entry.strip()]


def system_info(version: str) -> dict[str, Any]:
    """The settings an operator made through environment variables, with secrets reduced to "is set"."""
    ai = read_ai_config()
    uses_model = bool(ai.has_provider and ai.has_key)
    return {
        "version": version,
        "access_key_required": bool(os.environ.get("QA_API_KEY")),
        "storage": "PostgreSQL" if os.environ.get("QA_AGENT_DB_URL", "").startswith("postgresql") else "SQLite",
        "max_concurrent_runs": max_concurrent_runs(),
        "max_queued_runs": max_queued_runs(),
        "limits": {name: {"min": low, "max": high} for name, (low, high) in LIMITS.items()},
        "allowed_host_targets": _list("QA_ALLOWED_HOST_TARGETS"),
        "mutation_targets": _list("QA_MUTATION_TARGETS"),
        # Exploratory runs may consult a model if the operator configured one; autonomous runs never do.
        "reasoning": {"mode": "model" if uses_model else "rules", "provider": ai.provider if uses_model else "", "model": ai.model if uses_model else ""},
    }
