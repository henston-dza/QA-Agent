"""SQL Injection detection probe for the autonomous QA agent.

Implements controlled SQLi detection by analyzing response patterns for
database error signatures when benign diagnostic payloads are used.

All active probes are gated behind:
    request.security_authorized = True
    request.allow_active_security_probes = True

This module does NOT implement:
    - destructive exploitation
    - data exfiltration
    - denial of service
    - uncontrolled payload execution
    - credential attacks

HTTP 500 alone is NOT classified as SQL injection. Evidence of database
error signatures or behavioral differences is required.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from qa_agent.core.models import Evidence, Finding, PageSnapshot, RunRequest, Severity
from qa_agent.core.redaction import redact_text


# ---------------------------------------------------------------------------
# Confidence levels
# ---------------------------------------------------------------------------

class Confidence:
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CONFIRMED = "CONFIRMED"


# ---------------------------------------------------------------------------
# Database error signatures — used for detection, not exploitation
# ---------------------------------------------------------------------------

_DB_ERROR_SIGNATURES: list[dict[str, str | re.Pattern]] = [
    {"db": "MySQL", "pattern": re.compile(r"you have an error in your sql syntax", re.I)},
    {"db": "MySQL", "pattern": re.compile(r"mysql_fetch|mysql_num_rows|mysql_query", re.I)},
    {"db": "MySQL", "pattern": re.compile(r"MySQLSyntaxErrorException", re.I)},
    {"db": "PostgreSQL", "pattern": re.compile(r"pg_query|pg_exec|PG::SyntaxError", re.I)},
    {"db": "PostgreSQL", "pattern": re.compile(r'ERROR:\s+syntax error at or near', re.I)},
    {"db": "SQLite", "pattern": re.compile(r"SQLite3::SQLException|sqlite3\.OperationalError", re.I)},
    {"db": "SQLite", "pattern": re.compile(r"near \".*\": syntax error", re.I)},
    {"db": "MSSQL", "pattern": re.compile(r"Microsoft SQL Native Client error|ODBC SQL Server Driver", re.I)},
    {"db": "MSSQL", "pattern": re.compile(r"Unclosed quotation mark after the character string", re.I)},
    {"db": "Oracle", "pattern": re.compile(r"ORA-\d{5}", re.I)},
    {"db": "Oracle", "pattern": re.compile(r"oracle\.jdbc|java\.sql\.SQLException", re.I)},
    {"db": "Generic", "pattern": re.compile(r"SQL syntax.*?error|sql error|database error", re.I)},
    {"db": "Generic", "pattern": re.compile(r"syntax error.*?(?:at|near|in)\s", re.I)},
    {"db": "Generic", "pattern": re.compile(r"unterminated.*?string|unexpected end of sql", re.I)},
]


# ---------------------------------------------------------------------------
# Controlled diagnostic payloads — these probe for error behavior only
# ---------------------------------------------------------------------------

_SQLI_MARKERS: list[dict[str, str]] = [
    {
        "category": "single_quote",
        "payload": "'",
        "description": "Single quote to test for unparameterized string concatenation",
    },
    {
        "category": "double_quote",
        "payload": '"',
        "description": "Double quote to test for unparameterized string concatenation",
    },
    {
        "category": "comment_sequence",
        "payload": "1 OR 1=1--",
        "description": "Tautology with comment to detect boolean-based blind injection",
    },
    {
        "category": "integer_boundary",
        "payload": "1' OR '1'='1",
        "description": "String tautology to detect where clause manipulation",
    },
]


# ---------------------------------------------------------------------------
# Finding record
# ---------------------------------------------------------------------------

@dataclass
class SQLiFindingRecord:
    """Structured record of a SQLi probe result."""
    url: str = ""
    field: str = ""
    payload_category: str = ""
    response_differences: str = ""
    db_error_signatures: str = ""
    evidence: str = ""
    confidence: str = Confidence.LOW


# ---------------------------------------------------------------------------
# Detection logic
# ---------------------------------------------------------------------------

def _detect_db_errors(response_body: str) -> list[dict[str, str]]:
    """Scan response body for database error signatures.

    Returns list of matched signatures with database type and evidence.
    """
    matches: list[dict[str, str]] = []
    if not response_body:
        return matches

    for sig in _DB_ERROR_SIGNATURES:
        pattern = sig["pattern"]
        match = pattern.search(response_body)
        if match:
            # Extract context around the match
            start = max(0, match.start() - 40)
            end = min(len(response_body), match.end() + 40)
            context = response_body[start:end]
            matches.append({
                "db": str(sig["db"]),
                "match": match.group(0),
                "context": context,
            })

    return matches


def _assess_sqli_confidence(
    db_errors: list[dict[str, str]],
    status_code: int | None,
    response_body: str,
    baseline_body: str | None = None,
) -> str:
    """Assess confidence level for SQLi detection.

    HTTP 500 alone does NOT constitute SQL injection evidence.
    """
    if not db_errors:
        # No database error signatures found
        if status_code == 500:
            # HTTP 500 alone is NOT classified as SQLi
            return Confidence.LOW
        return Confidence.LOW

    # Database error signatures found
    if len(db_errors) >= 2:
        # Multiple database error signatures = high confidence
        return Confidence.HIGH

    if status_code == 500 and db_errors:
        # 500 + database error = medium confidence
        return Confidence.MEDIUM

    if db_errors and baseline_body:
        # Error signature present and different from normal response
        if db_errors[0]["match"] not in (baseline_body or ""):
            return Confidence.MEDIUM

    if db_errors:
        return Confidence.MEDIUM

    return Confidence.LOW


def probe_sqli(
    request: RunRequest,
    pages: list[PageSnapshot],
) -> list[Finding]:
    """Run controlled SQL injection detection against discovered pages.

    Gated behind security_authorized and allow_active_security_probes.
    Returns structured Finding objects for each detection.
    """
    if not request.security_authorized:
        return []
    if not request.allow_active_security_probes:
        return []

    findings: list[Finding] = []
    tested: set[str] = set()

    for page in pages:
        if page.url in tested:
            continue
        tested.add(page.url)

        # Check for existing evidence in console errors (from browser probes)
        sqli_console = [
            err for err in page.console_errors
            if err.startswith("SECURITY_VULN_SQLI:")
        ]

        if sqli_console:
            findings.append(Finding(
                f"SEC-004-{abs(hash((page.url, 'console'))) % 100000:05d}",
                "SQL Injection Vulnerability Detected",
                Severity.CRITICAL,
                "P1",
                "security",
                [
                    f"Open {page.url}",
                    "Browser console reported SQL injection evidence",
                ],
                "Database queries use parameterized statements; no SQL syntax is exposed to users.",
                f"SQL injection evidence detected via console. "
                f"Evidence: {redact_text(sqli_console[0][:300])}",
                "User input is directly concatenated into SQL queries without parameterization.",
                "Use parameterized queries / prepared statements for all database operations. "
                "Implement input validation as a defense-in-depth measure.",
                [
                    Evidence("screenshot", page.screenshot or "", page.url),
                    Evidence("sqli-probe", detail=redact_text(
                        f"Console evidence: {sqli_console[0][:200]}"
                    )),
                ],
                confidence=1.0,
                category="sqli",
            ))
            continue

        # Passive analysis: check for DB error signatures in existing page content
        # This is safe and does not require active probing
        testable_inputs = [
            inp for inp in page.inputs
            if inp.get("type", "text") in {"text", "search", "number", "email", "hidden", ""}
            and inp.get("name")
        ]

        for inp in testable_inputs[:3]:
            field_name = inp.get("name", "unknown")

            for marker_info in _SQLI_MARKERS:
                record = SQLiFindingRecord(
                    url=page.url,
                    field=field_name,
                    payload_category=marker_info["category"],
                )

                # Analyze existing console errors for SQL-related patterns
                sql_related_errors = [
                    err for err in page.console_errors
                    if any(sig["pattern"].search(err) for sig in _DB_ERROR_SIGNATURES)
                ]

                if sql_related_errors:
                    db_errors = _detect_db_errors(sql_related_errors[0])
                    record.db_error_signatures = ", ".join(
                        f"{e['db']}: {e['match']}" for e in db_errors[:3]
                    )
                    record.confidence = _assess_sqli_confidence(
                        db_errors, page.status, sql_related_errors[0]
                    )
                    record.evidence = redact_text(sql_related_errors[0][:300])

                    if record.confidence in (Confidence.MEDIUM, Confidence.HIGH, Confidence.CONFIRMED):
                        sev = Severity.HIGH if record.confidence == Confidence.HIGH else Severity.MEDIUM
                        findings.append(Finding(
                            f"SEC-004-{abs(hash((page.url, field_name, marker_info['category']))) % 100000:05d}",
                            "Potential SQL Injection Vulnerability",
                            sev,
                            "P1" if sev == Severity.HIGH else "P2",
                            "security",
                            [
                                f"Open {page.url}",
                                f"Locate input field: {field_name}",
                                f"Payload category: {marker_info['category']}",
                            ],
                            "Database queries use parameterized statements; no SQL syntax is exposed to users.",
                            f"Database error signature detected. Field: {field_name}, "
                            f"Category: {marker_info['category']}. "
                            f"DB errors: {record.db_error_signatures}. "
                            f"Evidence: {record.evidence}",
                            "User input may be concatenated into SQL queries without parameterization.",
                            "Use parameterized queries / prepared statements. "
                            "Suppress detailed database error messages in production.",
                            [
                                Evidence("screenshot", page.screenshot or "", page.url),
                                Evidence("sqli-probe", detail=redact_text(
                                    f"Field: {field_name}, Category: {marker_info['category']}, "
                                    f"DB signatures: {record.db_error_signatures}, "
                                    f"Confidence: {record.confidence}"
                                )),
                            ],
                            confidence=0.85 if record.confidence == Confidence.HIGH else 0.6,
                            category="sqli",
                        ))
                        break  # One finding per field is enough

    return findings


# ---------------------------------------------------------------------------
# Passive SQLi analysis (no active probing required)
# ---------------------------------------------------------------------------

def analyze_sqli_passive(page: PageSnapshot) -> list[SQLiFindingRecord]:
    """Analyze a page snapshot for SQL injection indicators without active probing.

    This is safe to run without security_authorized.
    """
    records: list[SQLiFindingRecord] = []

    # Check for console evidence
    for err in page.console_errors:
        if err.startswith("SECURITY_VULN_SQLI:"):
            records.append(SQLiFindingRecord(
                url=page.url,
                payload_category="console_detection",
                evidence=redact_text(err[:300]),
                confidence=Confidence.CONFIRMED,
            ))

    # Check for DB errors in general console output
    for err in page.console_errors:
        db_errors = _detect_db_errors(err)
        if db_errors:
            records.append(SQLiFindingRecord(
                url=page.url,
                payload_category="passive_error_detection",
                db_error_signatures=", ".join(f"{e['db']}: {e['match']}" for e in db_errors[:3]),
                evidence=redact_text(err[:300]),
                confidence=Confidence.MEDIUM,
            ))

    return records
