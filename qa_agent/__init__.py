"""HINSHO – Autonomous AI Software Testing Platform."""

import importlib
import sys

from qa_agent.core.models import RunRequest, RunResult

_ALIAS_TARGETS = {
    "agent": "qa_agent.orchestration.agent",
    "api": "qa_agent.testing.api",
    "audits": "qa_agent.testing.audits",
    "authorization": "qa_agent.testing.authorization",
    "browser": "qa_agent.browsering.browser",
    "chat": "qa_agent.exports.chat",
    "database": "qa_agent.core.database",
    "env": "qa_agent.core.env",
    "functional": "qa_agent.testing.functional",
    "functional_planner": "qa_agent.logic.functional_planner",
    "history": "qa_agent.exports.history",
    "integrations": "qa_agent.exports.integrations",
    "load": "qa_agent.testing.load",
    "models": "qa_agent.core.models",
    "performance": "qa_agent.testing.performance",
    "planner": "qa_agent.logic.planner",
    "reasoning": "qa_agent.logic.reasoning",
    "reporting": "qa_agent.exports.reporting",
    "risk": "qa_agent.logic.risk",
    "safety": "qa_agent.logic.safety",
    "scheduler": "qa_agent.exports.scheduler",
    "self_healing": "qa_agent.logic.self_healing",
    "server": "qa_agent.exports.server",
    "verification": "qa_agent.testing.verification",
    "visual": "qa_agent.testing.visual",
}

for alias, target in _ALIAS_TARGETS.items():
    sys.modules.setdefault(f"qa_agent.{alias}", importlib.import_module(target))

__all__ = ["RunRequest", "RunResult"]
