"""Read-only questions about the stored runs: a searchable list, totals and trends, defects across runs.

Everything is computed from what was saved with the runs. A value that an older run did not record
is ``None``; it is never replaced by an estimate.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
from collections import Counter, defaultdict
from collections.abc import Iterable
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlparse

from qa_agent.core.database import DatabaseQueryError, _init, _open, _safe_json_load, sanitize_database_error

SEVERITIES = ("critical", "high", "medium", "low", "informational")
FAILED_STATUSES = ("failed", "error")
_JUDGED = ("completed", "failed")  # runs that got through and therefore say something about the website
SORT_KEYS = ("created_at", "started_at", "duration_s", "findings_count", "pages_count", "application_name", "status")
UNCLASSIFIED = "unclassified"
_PAGE_COVERAGE = re.compile(r'"page_coverage_pct":\s*([0-9.]+)')
_RUN_COLUMNS = "run_id,application_name,status,pages_count,findings_count,accessibility_score,created_at,metrics_json,request_json,SUBSTR(coverage_json,1,400)"
_IN_LIMIT = 400  # SQLite accepts a limited number of parameters per statement


def _select(sql: str, values: Iterable[Any] = (), db_url: str | None = None) -> list[tuple]:
    conn, ph = _open(db_url)
    try:
        _init(conn, ph)
        cursor = conn.cursor()
        cursor.execute(sql.replace("?", ph), tuple(values))
        return cursor.fetchall()
    except Exception as exc:
        raise DatabaseQueryError(f"The run history could not be read: {sanitize_database_error(exc)}") from exc
    finally:
        conn.close()


def _select_for(run_ids: list[str], sql: str, db_url: str | None) -> list[tuple]:
    """Run ``sql`` for many runs; ``{ids}`` stands for the list of their ids."""
    rows: list[tuple] = []
    for start in range(0, len(run_ids), _IN_LIMIT):
        chunk = run_ids[start:start + _IN_LIMIT]
        rows.extend(_select(sql.format(ids=",".join("?" * len(chunk))), chunk, db_url))
    return rows


def _finished_at(created_at: Any) -> datetime | None:
    """A run is stored when it ends, in UTC but without saying so."""
    if isinstance(created_at, datetime):
        value = created_at
    else:
        try:
            value = datetime.fromisoformat(str(created_at).replace("Z", "+00:00"))
        except ValueError:
            return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat(timespec="seconds").replace("+00:00", "Z") if value else None


def site_of(url: str) -> str:
    """Host and port: what a person would call "the website"."""
    return urlparse(url or "").netloc.lower()


def _number(metrics: dict[str, Any], name: str) -> int | None:
    value = metrics.get(name)
    return int(value) if isinstance(value, (int, float)) else None


def _summary(row: tuple) -> dict[str, Any]:
    run_id, name, status, pages, findings, score, created_at, metrics_json, request_json, coverage = row
    metrics, request = _safe_json_load(metrics_json, {}), _safe_json_load(request_json, {})
    duration, finished = metrics.get("run_duration_s"), _finished_at(created_at)
    covered = _PAGE_COVERAGE.search(coverage or "")
    recoveries = _number(metrics, "recoveries_attempted")
    return {
        "run_id": run_id, "application_name": name, "status": status, "pages_count": pages, "findings_count": findings, "accessibility_score": score, "created_at": created_at,
        "workflow_mode": request.get("workflow_mode", "exploratory"), "execution_id": request.get("execution_id", ""), "url": request.get("url", ""), "site": site_of(request.get("url", "")),
        "environment": request.get("environment", ""), "finished_at": _iso(finished), "started_at": _iso(finished - timedelta(seconds=duration)) if finished and duration else None, "duration_s": duration,
        "page_coverage_pct": float(covered.group(1)) if covered else None, "confirmed_defects": _number(metrics, "confirmed_defects"), "suspected_defects": _number(metrics, "suspected_defects"),
        "recoveries": {"attempted": recoveries, "succeeded": _number(metrics, "recoveries_succeeded")} if recoveries is not None else None,
    }


def _summaries(db_url: str | None) -> list[dict[str, Any]]:
    return [_summary(row) for row in _select(f"SELECT {_RUN_COLUMNS} FROM runs ORDER BY created_at DESC", db_url=db_url)]


def _matches(text: str, *fields: Any) -> bool:
    needle = text.strip().lower()
    return not needle or any(needle in str(field or "").lower() for field in fields)


def _page(items: list[Any], limit: int, offset: int) -> list[Any]:
    return items[max(0, offset):max(0, offset) + max(1, limit)]


# ----------------------------------------------------------------------
# List of runs
# ----------------------------------------------------------------------

def list_run_summaries(
    db_url: str | None = None, *, limit: int = 50, offset: int = 0, q: str = "", status: str = "", mode: str = "", site: str = "", sort: str = "created_at", order: str = "desc",
) -> tuple[list[dict[str, Any]], int]:
    """One page of the matching runs and the number of all matching runs."""
    runs = [
        r for r in _summaries(db_url)
        if (not status or r["status"] in status.split(",")) and (not mode or r["workflow_mode"] == mode) and (not site or r["site"] == site.lower()) and _matches(q, r["run_id"], r["application_name"], r["url"], r["status"])
    ]
    if sort == "started_at":
        # Older records have no duration, so only the time they were stored is known.
        runs = sorted(runs, key=lambda r: r["started_at"] or r["finished_at"] or "", reverse=order != "asc")
    elif sort in SORT_KEYS and (sort, order) != ("created_at", "desc"):
        # Runs without a value come last in either direction.
        known, unknown = [r for r in runs if r[sort] is not None], [r for r in runs if r[sort] is None]
        runs = sorted(known, key=lambda r: str(r[sort]).lower() if isinstance(r[sort], (str, datetime)) else r[sort], reverse=order != "asc") + unknown
    page = _page(runs, limit, offset)
    ids = [r["run_id"] for r in page]
    tests, severities = defaultdict(Counter), defaultdict(Counter)
    for run_id, outcome, count in _select_for(ids, "SELECT run_id,status,COUNT(*) FROM test_cases WHERE run_id IN ({ids}) GROUP BY run_id,status", db_url):
        tests[run_id][str(outcome or "pending")] += count
    for run_id, severity, count in _select_for(ids, "SELECT run_id,severity,COUNT(*) FROM findings WHERE run_id IN ({ids}) GROUP BY run_id,severity", db_url):
        severities[run_id][str(severity or "").lower()] += count
    for run in page:
        run["tests"], run["severities"] = dict(tests[run["run_id"]]), dict(severities[run["run_id"]])
    return page, len(runs)


# ----------------------------------------------------------------------
# Totals and trends
# ----------------------------------------------------------------------

def _average(values: Iterable[float | None]) -> float | None:
    known = [v for v in values if v is not None]
    return round(sum(known) / len(known), 1) if known else None


def _status_counts(runs: list[dict[str, Any]]) -> dict[str, int]:
    counts = Counter("failed" if r["status"] in FAILED_STATUSES else r["status"] for r in runs)
    return {name: counts.get(name, 0) for name in ("completed", "blocked", "failed", "cancelled")}


def _totals(runs: list[dict[str, Any]]) -> dict[str, Any]:
    statuses = _status_counts(runs)
    judged = [r for r in runs if r["confirmed_defects"] is not None]
    recovered = [r["recoveries"] for r in runs if r["recoveries"]]
    covered = [r["page_coverage_pct"] for r in runs if r["page_coverage_pct"] is not None]
    scored = [r["accessibility_score"] for r in runs if r["accessibility_score"] is not None]
    return {
        "runs": len(runs), **statuses, "success_rate_pct": round(100 * statuses["completed"] / len(runs), 1) if runs else None, "findings": sum(r["findings_count"] or 0 for r in runs),
        "websites": len({r["site"] for r in runs if r["site"]}), "pages": sum(r["pages_count"] or 0 for r in runs), "average_duration_s": _average(r["duration_s"] for r in runs),
        "average_page_coverage_pct": _average(covered), "runs_with_coverage": len(covered), "average_accessibility_score": _average(scored), "runs_with_accessibility": len(scored), "runs_with_verdicts": len(judged),
        "confirmed_defects": sum(r["confirmed_defects"] for r in judged) if judged else None, "suspected_defects": sum(r["suspected_defects"] or 0 for r in judged) if judged else None,
        "recoveries": {"attempted": sum(r["attempted"] for r in recovered), "succeeded": sum(r["succeeded"] or 0 for r in recovered)} if recovered else None,
    }


def _periods(start: datetime, end: datetime) -> tuple[str, list[datetime]]:
    """Days for up to six weeks, then weeks, then months, so a trend never has more than a readable number of points."""
    first = start.replace(hour=0, minute=0, second=0, microsecond=0)
    days = (end - first).days + 1
    if days <= 45:
        return "day", [first + timedelta(days=n) for n in range(days)]
    if days <= 300:
        monday = first - timedelta(days=first.weekday())
        return "week", [monday + timedelta(weeks=n) for n in range((end - monday).days // 7 + 1)]
    month, months = first.replace(day=1), []
    while month <= end:
        months.append(month)
        month = (month + timedelta(days=32)).replace(day=1)
    return "month", months


def _trend(runs: list[dict[str, Any]], start: datetime, end: datetime) -> dict[str, Any]:
    unit, starts = _periods(start, end)
    buckets: list[list[dict[str, Any]]] = [[] for _ in starts]
    for run in runs:
        finished = _finished_at(run["created_at"])
        if finished is None:
            continue
        index = next((i for i in range(len(starts) - 1, -1, -1) if starts[i] <= finished), None)
        if index is not None:
            buckets[index].append(run)
    return {"unit": unit, "points": [
        {"start": _iso(begin), **_status_counts(bucket), "findings": sum(r["findings_count"] or 0 for r in bucket), "average_duration_s": _average(r["duration_s"] for r in bucket)}
        for begin, bucket in zip(starts, buckets)
    ]}


def _websites(runs: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for run in runs:  # newest first
        if run["site"]:
            groups[run["site"]].append(run)
    sites = [
        {
            "site": site, "runs": len(group), "last_run_id": group[0]["run_id"], "last_run_at": group[0]["finished_at"], "last_status": group[0]["status"], "last_findings": group[0]["findings_count"],
            "page_coverage_pct": next((r["page_coverage_pct"] for r in group if r["page_coverage_pct"] is not None), None),
        }
        for site, group in groups.items()
    ]
    return sorted(sites, key=lambda s: (-s["runs"], s["site"]))[:limit]


def overview(db_url: str | None = None, days: int = 0, now: datetime | None = None) -> dict[str, Any]:
    """Totals, trends and the most tested websites of the last ``days`` days; ``0`` means the whole history."""
    now = now or datetime.now(timezone.utc)
    every = _summaries(db_url)
    dated = [(run, _finished_at(run["created_at"])) for run in every]
    since = now - timedelta(days=days) if days else None
    runs = [run for run, finished in dated if since is None or (finished is not None and finished >= since)]
    known = [finished for _, finished in dated if finished is not None]
    start = since or (min(known) if known else now)
    severities: Counter[str] = Counter()
    for _, severity, count in _select_for([r["run_id"] for r in runs], "SELECT run_id,severity,COUNT(*) FROM findings WHERE run_id IN ({ids}) GROUP BY run_id,severity", db_url):
        severities[str(severity or "").lower()] += count
    previous = [run for run, finished in dated if since is not None and finished is not None and since - timedelta(days=days) <= finished < since]
    return {
        "generated_at": _iso(now), "days": days, "from": _iso(start), "stored_runs": len(every), "totals": _totals(runs), "previous": _totals(previous) if previous else None,
        "trend": _trend(runs, start, now), "severities": {name: severities.get(name, 0) for name in SEVERITIES}, "websites": _websites(runs, 6),
    }


# ----------------------------------------------------------------------
# Defects across runs
# ----------------------------------------------------------------------

class _VerdictCache:
    """Findings with their classification, read once per run. Stored runs do not change."""

    def __init__(self, size: int = 3000) -> None:
        self._lock = threading.Lock()
        self._entries: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
        self._size = size

    def load(self, runs: list[dict[str, Any]], db_url: str | None) -> dict[str, list[dict[str, Any]]]:
        keys = {r["run_id"]: (str(db_url or ""), r["run_id"], str(r["created_at"])) for r in runs}
        with self._lock:
            missing = [run_id for run_id, key in keys.items() if key not in self._entries]
        loaded = {run_id: _verdicts(_safe_json_load(text, {}).get("site_test")) for run_id, text in _select_for(missing, "SELECT run_id,adaptive_telemetry_json FROM runs WHERE run_id IN ({ids})", db_url)}
        with self._lock:
            if len(self._entries) + len(loaded) > self._size:
                self._entries.clear()
            self._entries.update({keys[run_id]: entries for run_id, entries in loaded.items()})
            return {run_id: loaded[run_id] if run_id in loaded else self._entries.get(key, []) for run_id, key in keys.items()}


def _verdicts(site_test: Any) -> list[dict[str, Any]]:
    """Defects and inconclusive observations from the record of a site test."""
    if not isinstance(site_test, dict):
        return []
    names = {s.get("scenario_id"): s.get("name", "") for s in site_test.get("scenarios", [])}
    entries = [
        {
            "defect_id": d.get("defect_id"), "title": d.get("title", ""), "severity": str(d.get("severity", "")).lower(), "category": d.get("category", ""), "classification": d.get("classification", ""),
            "url": d.get("url", ""), "scenario_id": d.get("scenario_id") or "", "scenario": names.get(d.get("scenario_id"), ""), "evidence_count": len(d.get("evidence", [])) + bool(d.get("screenshot")),
            "reason": d.get("reason", ""), "detected_at": d.get("timestamp"),
        }
        for d in site_test.get("defects", [])
    ]
    for scenario in site_test.get("scenarios", []):
        if scenario.get("outcome") == "inconclusive":
            entries.append({
                "defect_id": "", "title": scenario.get("name", ""), "severity": "", "category": scenario.get("category", ""), "classification": "inconclusive", "url": scenario.get("page_url", ""),
                "scenario_id": scenario.get("scenario_id", ""), "scenario": scenario.get("name", ""), "evidence_count": int(bool(scenario.get("screenshot"))), "reason": scenario.get("outcome_reason", ""), "detected_at": None,
            })
    return entries


_cache = _VerdictCache()


def _occurrences(runs: list[dict[str, Any]], db_url: str | None) -> list[dict[str, Any]]:
    """Every defect of every run, newest run first."""
    recorded = _cache.load([r for r in runs if r["workflow_mode"] == "autonomous"], db_url)
    plain: dict[str, list[dict[str, Any]]] = defaultdict(list)
    others = [r["run_id"] for r in runs if not recorded.get(r["run_id"]) and r["findings_count"]]
    for run_id, finding_id, title, severity, module, actual in _select_for(others, "SELECT run_id,id,title,severity,module,actual FROM findings WHERE run_id IN ({ids})", db_url):
        plain[run_id].append({
            "defect_id": finding_id, "title": title or "", "severity": str(severity or "").lower(), "category": module or "", "classification": UNCLASSIFIED, "url": "", "scenario_id": "", "scenario": "",
            "evidence_count": None, "reason": actual or "", "detected_at": None,
        })
    return [
        {**entry, "url": entry["url"] or run["url"], "detected_at": entry["detected_at"] or run["finished_at"], "run_id": run["run_id"], "site": run["site"], "application_name": run["application_name"], "workflow_mode": run["workflow_mode"], "finished_at": run["finished_at"]}
        for run in runs for entry in recorded.get(run["run_id"]) or plain.get(run["run_id"], [])
    ]


def _issue_key(entry: dict[str, Any]) -> str:
    """The same problem in another run: same website, kind and title. Measured values in a title may differ."""
    parts = (entry["site"], entry["workflow_mode"], entry["category"], entry["classification"] == "inconclusive", re.sub(r"\d+(?:[.,]\d+)*", "#", entry["title"].lower()))
    return hashlib.sha256(repr(parts).encode()).hexdigest()[:16]


def compare_with_earlier(run_id: str, db_url: str | None = None) -> dict[str, Any] | None:
    """What changed since the previous run of the same website in the same mode. ``None`` for an unknown run."""
    runs = _summaries(db_url)
    position = next((i for i, r in enumerate(runs) if r["run_id"] == run_id), None)
    if position is None:
        return None
    run = runs[position]
    comparable = (r for r in runs[position + 1:] if (r["site"], r["workflow_mode"]) == (run["site"], run["workflow_mode"]) and r["status"] in _JUDGED)
    earlier = next(comparable, None) if run["status"] in _JUDGED else None
    if earlier is None:
        return {"previous": None, "new": [], "persisting": [], "gone": []}
    found = {
        r["run_id"]: {_issue_key(e): {k: e[k] for k in ("title", "severity", "category", "classification")} for e in _occurrences([r], db_url) if e["classification"] != "inconclusive"} for r in (run, earlier)
    }
    now, before = found[run_id], found[earlier["run_id"]]
    return {
        "previous": {k: earlier[k] for k in ("run_id", "finished_at", "duration_s", "pages_count", "page_coverage_pct", "findings_count")},
        "new": [now[k] for k in now if k not in before], "persisting": [now[k] for k in now if k in before], "gone": [before[k] for k in before if k not in now],
    }


def _issues(runs: list[dict[str, Any]], db_url: str | None) -> list[dict[str, Any]]:
    age = {run["run_id"]: position for position, run in enumerate(runs)}  # newest first
    latest: dict[tuple[str, str], int] = {}
    for run in runs:  # a run that did not get through says nothing about what is still there
        if run["status"] in _JUDGED:
            latest.setdefault((run["site"], run["workflow_mode"]), age[run["run_id"]])
    groups: dict[str, dict[str, Any]] = {}
    for entry in _occurrences(runs, db_url):
        key = _issue_key(entry)
        issue = groups.get(key)
        if issue is None:
            groups[key] = {**entry, "key": key, "first_seen": entry["finished_at"], "last_seen": entry["finished_at"], "runs": {entry["run_id"]}, "in_latest_run": age[entry["run_id"]] <= latest.get((entry["site"], entry["workflow_mode"]), len(runs))}
        else:
            issue["first_seen"] = entry["finished_at"]
            issue["runs"].add(entry["run_id"])
    return [{**{k: v for k, v in issue.items() if k not in ("runs", "finished_at")}, "occurrences": len(issue["runs"])} for issue in groups.values()]


def list_defects(
    db_url: str | None = None, *, limit: int = 25, offset: int = 0, q: str = "", classification: str = "", severity: str = "", site: str = "", state: str = "", sort: str = "severity",
) -> dict[str, Any]:
    """Defects of all runs, the same problem listed once with the runs it was seen in.

    ``state`` is ``gone`` when a later run of the website got through without finding it, otherwise ``current``.
    The counts say how many entries every other choice of the same filter would show.
    """
    issues = [i for i in _issues(_summaries(db_url), db_url) if (not site or i["site"] == site.lower()) and _matches(q, i["title"], i["url"], i["category"], i["scenario"], i["application_name"], i["run_id"])]
    tests = {
        "classification": lambda i: not classification or i["classification"] == classification,
        "severity": lambda i: not severity or i["severity"] == severity,
        "state": lambda i: not state or i["in_latest_run"] == (state == "current"),
    }
    values = {"classification": lambda i: i["classification"], "severity": lambda i: i["severity"] or "none", "state": lambda i: "current" if i["in_latest_run"] else "gone"}
    counts = {name: dict(Counter(value(i) for i in issues if all(test(i) for other, test in tests.items() if other != name))) for name, value in values.items()}
    found = [i for i in issues if all(test(i) for test in tests.values())]
    if sort == "severity":
        certainty = {"confirmed_defect": 0, "suspected_defect": 1, UNCLASSIFIED: 2}
        rank = {name: n for n, name in enumerate(SEVERITIES)}
        found.sort(key=lambda i: (certainty.get(i["classification"], 3), rank.get(i["severity"], 9)))  # stable: newest first within a group
    return {"total": len(found), "counts": counts, "items": _page(found, limit, offset)}
