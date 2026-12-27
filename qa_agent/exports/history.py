"""File-backed run history and regression comparison."""
from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import urlparse

from qa_agent.core.models import RunResult


_MAX_REPORTS_READ = 100


def _same_target(result: RunResult, previous: dict) -> bool:
    """Only runs of the same website in the same mode can be compared; another site has other findings."""
    url = str((previous.get("request") or {}).get("url") or "")
    return urlparse(url).netloc.lower() == urlparse(result.request.url).netloc.lower() and (previous.get("workflow_mode") or "exploratory") == result.workflow_mode


def compare_with_previous(result: RunResult) -> dict[str, str]:
    """Compare with the most recent prior run of the same website in the same output directory."""
    root = Path(result.output_dir)
    prior = sorted(
        (p for p in root.glob("*/report.json") if p.parent.name != result.run_id),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for report in prior[:_MAX_REPORTS_READ]:
        try:
            previous = json.loads(report.read_text(encoding="utf-8"))
            if not _same_target(result, previous):
                continue
            old = {item["title"] for item in previous.get("findings", [])}
            new = {finding.title for finding in result.findings}
            return {
                "previous_run": report.parent.name,
                "new_findings": str(len(new - old)),
                "resolved_findings": str(len(old - new)),
            }
        except Exception:
            return {"status": "previous run could not be compared"}
    return {"status": "no prior run"}


# ---------------------------------------------------------------------------
# Aliases used by agent.py
# ---------------------------------------------------------------------------

def load_history(output_dir: str) -> list[dict]:
    """Return a list of previous run summaries from report.json files."""
    root = Path(output_dir)
    runs: list[dict] = []
    if not root.exists():
        return runs
    for report in sorted(root.glob("*/report.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:50]:
        try:
            data = json.loads(report.read_text(encoding="utf-8"))
            runs.append({
                "run_id": data.get("run_id"),
                "findings_count": len(data.get("findings", [])),
                "status": data.get("status"),
                "accessibility_score": data.get("accessibility_score", 0),
                "mtime": report.stat().st_mtime,
            })
        except Exception:
            pass
    return runs


def compare_with_history(result: RunResult, history: list[dict]) -> dict[str, str]:
    """Compare current result against history list (wrapper around compare_with_previous)."""
    # history list is informational; delegate to the file-based comparison for accuracy
    return compare_with_previous(result)
