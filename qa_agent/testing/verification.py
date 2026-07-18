"""Safe, read-only database verification for explicitly authorised QA workflows."""
from __future__ import annotations

import sqlite3
from urllib.parse import urlparse

from qa_agent.core.models import DatabaseVerification, Evidence, Finding, RunRequest, Severity


def verify_database(request: RunRequest) -> list[Finding]:
    """Run configured SELECT-only assertions; never infer or mutate a target database."""
    findings: list[Finding] = []
    for index, check in enumerate(request.database_verifications, start=1):
        query = check.query.strip()
        if not query.lower().startswith("select"):
            findings.append(_finding(index, "Database verification rejected", "Only read-only SELECT queries are permitted."))
            continue
        url = check.connection_url or request.db_url
        if not url or url.startswith("postgresql"):
            findings.append(_finding(index, "Database verification not configured", "Provide an authorised SQLite connection URL; PostgreSQL requires the optional driver."))
            continue
        try:
            path = url.removeprefix("sqlite:///")
            with sqlite3.connect(path) as connection:
                row = connection.execute(query).fetchone()
            actual = "" if row is None else str(row[0])
            if check.expected_value and actual != check.expected_value:
                findings.append(_finding(index, "Database verification failed", f"Expected '{check.expected_value}', received '{actual}'."))
        except Exception as exc:
            findings.append(_finding(index, "Database verification failed", str(exc)[:300]))
    return findings


def _finding(index: int, title: str, actual: str) -> Finding:
    return Finding(f"DB-{index:03}", title, Severity.HIGH, "P1", "database",
        ["Run the configured read-only verification query"], "Database outcome matches the approved assertion.", actual,
        "The persisted state differs from the expected workflow outcome or the verification connection is unavailable.",
        "Correct the workflow or database configuration, then rerun the approved verification.", [Evidence("database", detail=actual)])
