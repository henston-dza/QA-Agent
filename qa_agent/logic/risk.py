"""Transparent, deterministic risk assessment for QA run reporting."""
from __future__ import annotations

from qa_agent.core.models import Finding, Severity


def assess_risk(findings: list[Finding], planned_checks: int) -> dict[str, object]:
    weights = {Severity.CRITICAL: 10, Severity.HIGH: 5, Severity.MEDIUM: 2, Severity.LOW: 1, Severity.INFORMATIONAL: 0}
    score = sum(weights[f.severity] for f in findings)
    level = "Critical" if score >= 25 else "High" if score >= 12 else "Medium" if score >= 5 else "Low"
    modules = sorted({f.module for f in findings if f.severity in {Severity.CRITICAL, Severity.HIGH}})
    return {
        "score": score, "level": level,
        "critical_high_findings": sum(f.severity in {Severity.CRITICAL, Severity.HIGH} for f in findings),
        "coverage_percent": round((len({f.module for f in findings}) / max(planned_checks, 1)) * 100, 1),
        "priority_modules": modules,
    }
