"""Sensitive Data Exposure detection probe.

Detects sensitive data such as passwords, JWTs, bearer tokens, API keys,
session IDs, and credentials exposed in URLs, headers, or client-side DOM.

Never prints discovered secrets. Always redacts them using the centralized
redaction utility.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from qa_agent.core.models import Evidence, Finding, PageSnapshot, RunRequest, Severity
from qa_agent.core.redaction import _PATTERNS, redact_text


@dataclass
class SensitiveDataRecord:
    url: str
    location: str
    pattern_name: str
    evidence: str


def _scan_for_secrets(text: str, location: str, url: str) -> list[SensitiveDataRecord]:
    """Scan text for sensitive patterns and return records with redacted evidence."""
    records: list[SensitiveDataRecord] = []
    if not text:
        return records

    for name, pattern in _PATTERNS:
        matches = pattern.finditer(text)
        for match in matches:
            # Extract a context window around the match
            start = max(0, match.start() - 40)
            end = min(len(text), match.end() + 40)
            context = text[start:end]
            
            # Redact the context
            redacted_context = redact_text(context)
            
            # For JSON/HTML context, sometimes the pattern matches the key but not the value
            # Let's ensure the match itself is redacted in the evidence.
            
            records.append(SensitiveDataRecord(
                url=url,
                location=location,
                pattern_name=name,
                evidence=redacted_context,
            ))
            # Limit to one of each type per location to avoid spam
            break

    return records


def probe_sensitive_data(request: RunRequest, pages: list[PageSnapshot]) -> list[Finding]:
    """Detect sensitive data exposure in URLs, headers, and DOM."""
    if not request.security_authorized:
        return []

    findings: list[Finding] = []
    tested_urls: set[str] = set()

    for page in pages:
        if page.url in tested_urls:
            continue
        tested_urls.add(page.url)

        records: list[SensitiveDataRecord] = []

        # 1. Scan URLs (including API URLs and links) for JWTs, session IDs, etc.
        urls_to_check = [page.url] + page.api_urls + page.links
        for u in urls_to_check[:50]: # limit to avoid excessive scanning
            if not u: continue
            records.extend(_scan_for_secrets(u, "URL/Link", page.url))

        # 2. Scan DOM content (using the title, headers, or any available text in the snapshot)
        # We'll scan forms details and headings/inputs for leaked credentials
        dom_text_components = [page.title, " ".join(page.headings)]
        for inp in page.inputs:
            if inp.get("value"):
                # if input type is not password but contains a secret pattern
                if inp.get("type") != "password":
                    dom_text_components.append(inp.get("value", ""))
        
        dom_text = " | ".join(dom_text_components)
        records.extend(_scan_for_secrets(dom_text, "DOM/Inputs", page.url))

        # 3. Scan Headers (if available)
        for h_key, h_val in page.headers.items():
            # If it's an authorization header or similar, check if it's being echoed in a non-standard way
            # We don't want to flag normal auth headers sent *to* the server, but if they are in the snapshot's response headers:
            header_text = f"{h_key}: {h_val}"
            records.extend(_scan_for_secrets(header_text, f"Response Header ({h_key})", page.url))

        # Aggregate findings
        for record in records:
            findings.append(Finding(
                f"SEC-006-{abs(hash((page.url, record.location, record.pattern_name))) % 100000:05d}",
                f"Sensitive Data Exposure: {record.pattern_name}",
                Severity.HIGH,
                "P1",
                "security",
                [
                    f"Open {page.url}",
                    f"Inspect {record.location}",
                ],
                "Sensitive data such as tokens, credentials, and API keys are not exposed to the client.",
                f"Detected {record.pattern_name} in {record.location}. Evidence: {record.evidence}",
                "Sensitive data is being transmitted in URLs, rendered in DOM, or exposed in headers.",
                "Remove sensitive data from URLs, client-side code, and non-secure headers. Use HTTP-only cookies for sessions.",
                [
                    Evidence("screenshot", page.screenshot or "", page.url),
                    Evidence("sensitive-data", detail=f"Location: {record.location}\nPattern: {record.pattern_name}\nRedacted snippet: {record.evidence}")
                ],
                confidence=0.8,
                category="sensitive_data",
            ))

    return findings
