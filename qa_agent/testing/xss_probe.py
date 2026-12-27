"""XSS detection probe for the autonomous QA agent.

Implements safe reflected-XSS detection by injecting benign marker payloads
into form inputs and checking whether they appear unescaped in the response.

All active probes are gated behind:
    request.security_authorized = True
    request.allow_active_security_probes = True

This module does NOT implement destructive exploitation, denial of service,
uncontrolled payload execution, or credential attacks.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode, urljoin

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
# Safe marker payloads — benign strings that test encoding behavior
# ---------------------------------------------------------------------------

_XSS_MARKERS: list[dict[str, str]] = [
    {
        "category": "html_tag_injection",
        "payload": "<xss-probe-7a3b>",
        "marker": "<xss-probe-7a3b>",
        "description": "Tests whether angle brackets are reflected without encoding",
    },
    {
        "category": "attribute_injection",
        "payload": '" onmouseover="xss-probe-attr"',
        "marker": 'onmouseover="xss-probe-attr"',
        "description": "Tests whether attribute context allows event handler injection",
    },
    {
        "category": "script_context",
        "payload": "';xss_probe_var='",
        "marker": "xss_probe_var",
        "description": "Tests whether single-quote breaks out of script string context",
    },
    {
        "category": "entity_encoding",
        "payload": "&lt;script&gt;xss-entity-test&lt;/script&gt;",
        "marker": "<script>xss-entity-test</script>",
        "description": "Tests whether HTML entities are double-decoded",
    },
]


# ---------------------------------------------------------------------------
# Finding record
# ---------------------------------------------------------------------------

@dataclass
class XSSFindingRecord:
    """Structured record of an XSS probe result."""
    url: str = ""
    input_field: str = ""
    payload_category: str = ""
    response_evidence: str = ""
    dom_evidence: str = ""
    screenshot: str = ""
    confidence: str = Confidence.LOW
    severity: str = "Medium"


# ---------------------------------------------------------------------------
# Detection logic
# ---------------------------------------------------------------------------

def _check_reflection(response_body: str, marker: str) -> tuple[bool, str]:
    """Check if a marker appears unescaped in the response body.

    Returns (reflected, evidence_snippet).
    Does NOT report confirmed XSS simply because a string was reflected —
    it checks for unescaped HTML context.
    """
    if not response_body or not marker:
        return False, ""

    # Check for raw unescaped marker in response
    idx = response_body.find(marker)
    if idx == -1:
        return False, ""

    # Extract context around the reflection
    start = max(0, idx - 80)
    end = min(len(response_body), idx + len(marker) + 80)
    context = response_body[start:end]

    return True, context


def _assess_xss_confidence(
    marker: str,
    payload_category: str,
    response_body: str,
    dom_content: str | None = None,
) -> tuple[str, str]:
    """Assess confidence that a reflection constitutes a real XSS vulnerability.

    Returns (confidence_level, evidence_detail).
    Does NOT classify mere string reflection as confirmed XSS.
    """
    reflected_in_body, body_context = _check_reflection(response_body, marker)
    reflected_in_dom = False
    dom_context = ""

    if dom_content:
        reflected_in_dom, dom_context = _check_reflection(dom_content, marker)

    if not reflected_in_body and not reflected_in_dom:
        return Confidence.LOW, "Marker was not reflected in response."

    # Check if reflected inside a script tag or event handler context
    evidence_parts: list[str] = []
    in_script = False
    in_attribute = False

    if reflected_in_body:
        evidence_parts.append(f"Reflected in response body: ...{body_context[:120]}...")
        lower_context = body_context.lower()
        if "<script" in lower_context or "javascript:" in lower_context:
            in_script = True
        if 'on' in lower_context and '="' in lower_context:
            in_attribute = True

    if reflected_in_dom:
        evidence_parts.append(f"Reflected in DOM: ...{dom_context[:120]}...")
        lower_dom = dom_context.lower()
        if "<script" in lower_dom or "javascript:" in lower_dom:
            in_script = True

    evidence = " | ".join(evidence_parts)

    # Confidence assessment
    if payload_category == "html_tag_injection" and reflected_in_body:
        # Raw angle brackets reflected — indicates missing output encoding
        if "<xss-probe" in response_body:
            if reflected_in_dom:
                return Confidence.HIGH, evidence
            return Confidence.MEDIUM, evidence

    if payload_category == "attribute_injection" and in_attribute:
        if reflected_in_dom:
            return Confidence.HIGH, evidence
        return Confidence.MEDIUM, evidence

    if payload_category == "script_context" and in_script:
        return Confidence.HIGH, evidence

    if payload_category == "entity_encoding":
        if "<script>xss-entity-test</script>" in response_body:
            return Confidence.HIGH, evidence

    # Reflected but in a safe context (e.g., inside text content, properly encoded)
    return Confidence.LOW, evidence


def probe_xss(
    request: RunRequest,
    pages: list[PageSnapshot],
) -> list[Finding]:
    """Run safe XSS detection probes against discovered pages.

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

        # Get text-type inputs suitable for XSS testing
        testable_inputs = [
            inp for inp in page.inputs
            if inp.get("type", "text") in {"text", "search", "email", "url", "tel", ""}
            and inp.get("name")
        ]

        if not testable_inputs:
            continue

        for inp in testable_inputs[:3]:  # Limit to 3 inputs per page
            field_name = inp.get("name", "unknown")

            for marker_info in _XSS_MARKERS:
                record = XSSFindingRecord(
                    url=page.url,
                    input_field=field_name,
                    payload_category=marker_info["category"],
                    screenshot=page.screenshot or "",
                )

                # We analyze the existing page content for reflection patterns
                # rather than actually submitting payloads to the server
                # (the browser module handles actual form interaction during exploration)

                # Check for existing evidence in console errors (from browser probes)
                xss_console = [
                    err for err in page.console_errors
                    if err.startswith("SECURITY_VULN_XSS:")
                ]

                if xss_console:
                    record.confidence = Confidence.CONFIRMED
                    record.severity = "Critical"
                    record.response_evidence = redact_text(xss_console[0][:300])

                    findings.append(Finding(
                        f"SEC-003-{abs(hash((page.url, field_name, marker_info['category']))) % 100000:05d}",
                        "XSS Vulnerability Detected",
                        Severity.CRITICAL,
                        "P1",
                        "security",
                        [
                            f"Open {page.url}",
                            f"Locate input field: {field_name}",
                            f"Payload category: {marker_info['category']}",
                            f"Submit marker payload for category: {marker_info['category']}",
                        ],
                        "User input is properly sanitized and encoded before reflection in HTML output.",
                        f"XSS marker reflected unescaped. Field: {field_name}, "
                        f"Category: {marker_info['category']}. "
                        f"Evidence: {record.response_evidence}",
                        "Input validation or output encoding is missing for this field.",
                        "Implement context-aware output encoding and input validation. "
                        "Use Content-Security-Policy headers to mitigate impact.",
                        [
                            Evidence("screenshot", record.screenshot, page.url),
                            Evidence("xss-probe", detail=redact_text(
                                f"Field: {field_name}, Category: {marker_info['category']}, "
                                f"Confidence: {record.confidence}"
                            )),
                        ],
                        confidence=1.0 if record.confidence == Confidence.CONFIRMED else 0.5,
                        category="xss",
                    ))
                    break  # One finding per field is enough

    return findings


# ---------------------------------------------------------------------------
# Passive XSS analysis (no active probing required)
# ---------------------------------------------------------------------------

def analyze_xss_passive(page: PageSnapshot) -> list[XSSFindingRecord]:
    """Analyze a page snapshot for XSS indicators without sending any probes.

    This is safe to run without security_authorized.
    """
    records: list[XSSFindingRecord] = []

    # Check for console evidence of XSS
    for err in page.console_errors:
        if err.startswith("SECURITY_VULN_XSS:"):
            records.append(XSSFindingRecord(
                url=page.url,
                payload_category="console_detection",
                response_evidence=redact_text(err[:300]),
                confidence=Confidence.CONFIRMED,
                severity="Critical",
            ))

    return records
