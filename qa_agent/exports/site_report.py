"""Sections of the HTML report for autonomous site tests."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from qa_agent.core.models import RunResult
from qa_agent.exports.report_page import Figure, Section, entry, items, label, table, tag, text

_SEVERITIES = ("critical", "high", "medium", "low")


def site_test_of(result: RunResult) -> dict[str, Any] | None:
    """The record of the site test, which only autonomous runs have."""
    return (result.adaptive_telemetry or {}).get("site_test") or None if isinstance(result.adaptive_telemetry, dict) else None


def _shot(path: str, artifact_dir: Path, width: int = 220) -> str:
    """Link a screenshot relative to the report, so the folder can be moved or shared."""
    if not path:
        return ""
    try:
        relative = os.path.relpath(path, artifact_dir).replace("\\", "/")
    except ValueError:
        return ""
    if relative.startswith(".."):
        return ""
    source = text(relative)
    return f"<a href='{source}'><img src='{source}' width='{width}' alt='Screenshot'></a>"


def site_figures(data: dict[str, Any]) -> list[Figure]:
    counts, recovery, site = data["scenario_counts"], data["recovery"], data["site"]
    confirmed = sum(1 for d in data["defects"] if d["classification"] == "confirmed_defect")
    rate = f"{recovery['recovered']} of {recovery['attempted']}" if recovery["attempted"] else "none carried out" if recovery["attempts"] else "none needed"
    return [
        (confirmed, "Confirmed defects"), (len(data["defects"]) - confirmed, "Suspected defects"), (len(site["pages"]), "Pages explored"), (len(site["capabilities"]), "Capabilities"), (len(data["scenarios"]), "Scenarios"),
        (counts["passed"], "Passed"), (counts["failed"], "Failed"), (counts["blocked"], "Blocked by policy"), (counts["inconclusive"] + counts["not_run"], "No verdict"), (rate, "Recoveries"),
    ]


def _defects(data: dict[str, Any], artifact_dir: Path) -> str:
    if not data["defects"]:
        return "<p>No defects were observed in what was tested.</p>"
    severities: dict[str, int] = {}
    blocks = []
    for d in data["defects"]:
        severities[d["severity"]] = severities.get(d["severity"], 0) + 1
        evidence = [f"{label(e.get('type', ''))}: {e.get('detail', '')}" + (f" ({e['source']})" if e.get("source") else "") for e in d["evidence"]]
        elsewhere = [u for u in d.get("affected_urls", []) if u != d["url"]]
        blocks.append(entry(
            f"<code>{text(d['defect_id'])}</code><span>{text(d['title'])}</span>{tag(d['severity'])}{tag(d['classification'])}",
            f"<p>{text(d['description'])}</p>"
            f"<p class='facts'><span>{text(label(d['category']))}</span><span>{text(d['url'])}</span><span>First seen {text(d['timestamp'][:19].replace('T', ' '))} UTC</span><span>Observations: {d['observations']}</span></p>"
            + (f"<p><strong>Also on:</strong> {text(', '.join(elsewhere))}</p>" if elsewhere else "")
            + f"<p><strong>Why this verdict:</strong> {text(d['reason'])}</p><p><strong>Steps to reproduce</strong></p>{items(d['steps_to_reproduce'], ordered=True)}"
            f"<p><strong>Expected:</strong> {text(d['expected'])}</p><p><strong>Actual:</strong> {text(d['actual'])}</p><p><strong>Evidence</strong></p>{items(evidence)}{_shot(d['screenshot'], artifact_dir, 420)}",
            opened=True,
        ))
    return f"<p>Severity distribution: {', '.join(f'{severities[s]} {s}' for s in _SEVERITIES if s in severities)}.</p>" + "".join(blocks)


def _scenarios(data: dict[str, Any]) -> str:
    return table(["ID", "Scenario", "Kind", "Outcome", "Result", "Duration"], [[
        f"<code>{text(s['scenario_id'])}</code>",
        f"<details><summary>{text(s['name'])}</summary><p>{text(s['objective'])}</p>" + (f"<p><strong>Preconditions:</strong> {text('; '.join(s['preconditions']))}</p>" if s["preconditions"] else "")
        + f"{items(s['steps'], ordered=True)}<p><strong>Expected:</strong> {text('; '.join(s['expected_results']))}</p><p><strong>Risk:</strong> {text(label(s['risk']['level']))}. {text(label(s['risk']['reason']))}.</p></details>",
        f"{text(label(s['category']))}<small>{text(label(s['polarity']))}</small>", tag(s["outcome"]) + ("<small>after recovery</small>" if s["recovered"] else ""), text(s["outcome_reason"]),
        f"{s['duration_ms'] / 1000:.1f} s" if s["duration_ms"] else "",
    ] for s in data["scenarios"]], "No scenarios were derived.", wide=(1, 4), numbers=(5,))


def _pages(data: dict[str, Any], artifact_dir: Path) -> str:
    return table(["Page", "Kind", "Elements", "Forms", "Screenshot"], [[
        f"<strong>{text(p['title'] or p['url'])}</strong><small>{text(p['url'])}</small>" + ("<small>Visited while signed in</small>" if p["requires_auth"] else ""),
        text(label(p["type"])) + (f"<small>Certainty {p['type_confidence']:.0%}</small>" if p["type_confidence"] else ""), str(p["element_count"]),
        "<br>".join(f"{text(label(f['purpose']))}: {text(', '.join(f['fields']))}" for f in p["forms"]), _shot(p["screenshot"], artifact_dir, 140),
    ] for p in data["site"]["pages"]], "No page could be explored.", wide=(0, 3), numbers=(2,))


def _capabilities(data: dict[str, Any]) -> str:
    return table(["Capability", "Seen", "Examples", "Scenarios"], [
        [f"<strong>{text(label(name))}</strong>", str(found["count"]), text(", ".join(found["examples"][:4])), str(len(found["scenario_ids"])) if found["scenario_ids"] else "none"] for name, found in data["site"]["capabilities"].items()
    ], "No functionality was recognised.", wide=(2,), numbers=(1, 3))


_VERDICTS = {"recovered": "Recovery successful", "did_not_help": "Recovery unsuccessful", "refused": "Refused for safety", "not_attempted": "Not attempted"}


def recovery_attempts(data: dict[str, Any]) -> list[dict[str, str]]:
    """The attempts in words: scenario, failed step, cause, strategy, detail, verdict and its state."""
    # The engine names steps by their number; a reader knows them by their name.
    names = {(s["scenario_id"], f"'{step['step_id']}'"): f"“{step['name']}”" for s in data["scenarios"] for step in s.get("workflow_steps", [])}
    attempts = []
    for a in data["recovery"]["attempts"]:
        detail = a.get("detail") or ""
        for (scenario, number), name in names.items():
            if scenario == a["scenario_id"]:
                detail = detail.replace(number, name)
        analysis = a["analysis"]
        # As in the dashboard: a refusal is told apart from an attempt that was not made for another reason.
        verdict = a["outcome"] if a["outcome"] in ("recovered", "did_not_help") else "refused" if analysis.get("safe_to_retry") is False else "not_attempted"
        attempts.append({
            "scenario": a["scenario"], "step": analysis.get("what_failed", ""), "cause": analysis.get("why", ""), "strategy": label(a["strategy"] or "none"), "detail": detail,
            "verdict": _VERDICTS[verdict], "state": "blocked" if verdict == "refused" else verdict,
        })
    return attempts


def _recovery(data: dict[str, Any]) -> str:
    rows = [[
        text(a["scenario"]), f"{text(a['step'])}<small>{text(a['cause'])}</small>", text(a["strategy"]) + (f"<small>{text(a['detail'])}</small>" if a["detail"] else ""), tag(a["state"], a["verdict"]),
    ] for a in recovery_attempts(data)]
    return table(["Scenario", "Failed step and cause", "Strategy", "Outcome"], rows, "No step needed recovery.", wide=(0, 1, 2))


def site_sections(result: RunResult, data: dict[str, Any]) -> list[Section]:
    folder = result.artifact_dir
    gaps = result.coverage.get("not_tested", []) if isinstance(result.coverage, dict) else []
    observations = table(["Kind", "Observation", "Address"], [[text(label(o["class"])), text(o["message"]), text(o["url"])] for o in data["other_issues"][:40]], "None.", wide=(1,))
    open_items = table(["Item", "Reason"], [[text(g["item"]), text(g["reason"])] for g in gaps[:80]], "Everything that was discovered was tested.", wide=(0, 1))
    return [
        Section("Defects", _defects(data, folder)), Section("Scenarios", _scenarios(data)), Section("Pages", _pages(data, folder)), Section("Capabilities", _capabilities(data)), Section("Recovery Attempts", _recovery(data), short="Recovery"),
        Section("Not Tested", "<p>This run covers what was discovered within its limits. It does not prove that the website is free of defects.</p>" + open_items),
        Section("Environment and Third-Party Observations", observations, short="Environment"),
    ]
