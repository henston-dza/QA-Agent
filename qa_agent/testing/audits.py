"""Page-level audits: accessibility, performance, security headers, CSRF, rate-limiting, file upload."""
from __future__ import annotations

import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from qa_agent.core.models import Evidence, Finding, PageSnapshot, RunRequest, Severity


# ---------------------------------------------------------------------------
# Main audit entry point
# ---------------------------------------------------------------------------

def audit_pages(request: RunRequest, pages: list[PageSnapshot]) -> list[Finding]:
    findings: list[Finding] = []
    for page in pages:
        steps = [f"Open {page.url}"]
        # Plain page screenshot used as fallback evidence
        plain_evidence = [Evidence("screenshot", page.screenshot or "", page.url)]
        # Accessibility screenshot (elements highlighted) preferred for a11y findings
        a11y_evidence = (
            [Evidence("screenshot", page.accessibility_screenshot, page.url + " (highlighted)")]
            if page.accessibility_screenshot
            else plain_evidence
        )
        evidence = plain_evidence

        if page.status and page.status >= 400:
            findings.append(_finding(
                "Page returns an HTTP error", Severity.HIGH, "navigation", steps,
                "The page loads successfully.",
                f"Received HTTP {page.status}.", evidence,
            ))
        if not page.language:
            findings.append(_finding(
                "Document language is missing", Severity.MEDIUM, "accessibility", steps,
                "The root HTML element declares its language.",
                "No lang attribute was detected.", a11y_evidence,
            ))
        missing_alt = [img for img in page.images if not img["alt"].strip()]
        if missing_alt:
            findings.append(_finding(
                "Images are missing alternative text", Severity.MEDIUM, "accessibility", steps,
                "Informative images have meaningful alternative text.",
                f"{len(missing_alt)} image(s) have an empty alt attribute.", a11y_evidence,
            ))
        unlabelled = [
            i for i in page.inputs
            if i["type"] not in {"hidden", "submit", "button"}
            and not (i["label"] or i["name"] or i["id"])
        ]
        if unlabelled:
            findings.append(_finding(
                "Form inputs lack a programmatic label", Severity.HIGH, "accessibility", steps,
                "Each input has an associated label, name, or identifier.",
                f"{len(unlabelled)} input(s) have no label or identifier.", a11y_evidence,
            ))
        if not page.has_main_landmark:
            findings.append(_finding(
                "Main landmark is missing", Severity.LOW, "accessibility", steps,
                "Page content is wrapped in <main> or role=main.",
                "No main landmark was detected.", a11y_evidence,
            ))
        if page.metrics.get("load_ms", 0) > 4000:
            findings.append(_finding(
                "Slow page-load time", Severity.MEDIUM, "performance", steps,
                "Page load completes within 4 seconds.",
                f"Measured load time: {page.metrics['load_ms']:.0f} ms.", evidence,
            ))
        if page.metrics.get("lcp_ms", 0) > 2500:
            findings.append(_finding(
                "Largest Contentful Paint is slow", Severity.MEDIUM, "performance", steps,
                "LCP completes within 2.5 seconds.",
                f"Measured LCP: {page.metrics['lcp_ms']:.0f} ms.", evidence,
            ))

        # Check nav/menu semantic structure
        if not page.nav_links and page.links:
            findings.append(_finding(
                "Navigation lacks semantic <nav> landmark", Severity.LOW, "accessibility", steps,
                "Navigation links are wrapped in a <nav> element or role=navigation.",
                "No nav-landmark links detected despite page having links.",
                a11y_evidence,
            ))

        # Console errors (security + generic)
        if page.console_errors:
            security_findings: list[Finding] = []
            other_errors: list[str] = []
            # Build interaction evidence: include any post-probe / post-mutation screenshots
            interaction_evidence = [
                Evidence("screenshot", path, "post-interaction state")
                for path in page.interaction_screenshots
            ] if page.interaction_screenshots else []
            for err in page.console_errors:
                if err.startswith("SECURITY_VULN_XSS:"):
                    security_findings.append(Finding(
                        f"SEC-{abs(hash(err)) % 100000:05d}",
                        "Active XSS Vulnerability Detected", Severity.CRITICAL, "P1", "security",
                        steps,
                        "Inputs sanitise or encode HTML before displaying.",
                        err,
                        "Input validation or output encoding is missing.",
                        "Ensure all user inputs are properly escaped and sanitised on server and client.",
                        evidence + interaction_evidence,
                    ))
                elif err.startswith("SECURITY_VULN_SQLI:"):
                    security_findings.append(Finding(
                        f"SEC-{abs(hash(err)) % 100000:05d}",
                        "Active SQL Injection Vulnerability Detected", Severity.CRITICAL, "P1", "security",
                        steps,
                        "Database queries use prepared statements.",
                        err,
                        "User input is directly concatenated into DB queries.",
                        "Use parameterised queries and prepared statements.",
                        evidence + interaction_evidence,
                    ))
                elif err.startswith("SECURITY_VULN_DIR_LISTING:"):
                    security_findings.append(Finding(
                        f"SEC-{abs(hash(err)) % 100000:05d}",
                        "Directory Listing / Exposure Detected", Severity.HIGH, "P1", "security",
                        steps,
                        "Sensitive directories and server indexing are blocked.",
                        err,
                        "Web server configuration permits indexing or exposes sensitive files.",
                        "Disable directory browsing and restrict file permissions.",
                        evidence,
                    ))
                else:
                    other_errors.append(err)
            findings.extend(security_findings)
            if other_errors:
                findings.append(_finding(
                    "Browser console errors detected", Severity.MEDIUM, "browser", steps,
                    "The browser console is free of unexpected errors.",
                    other_errors[0][:500],
                    evidence + [Evidence("console", detail="\n".join(other_errors[:10]))] + interaction_evidence,
                ))

        if page.failed_requests:
            findings.append(_finding(
                "Network requests failed", Severity.HIGH, "network", steps,
                "Required page resources load successfully.",
                page.failed_requests[0][:500],
                evidence + [Evidence("network", detail="\n".join(page.failed_requests[:10]))],
            ))

        # axe-core violations
        for violation in page.accessibility_violations:
            findings.append(_finding(
                f"axe-core: {violation.get('id', 'accessibility violation')}",
                Severity.HIGH if violation.get("impact") in {"critical", "serious"} else Severity.MEDIUM,
                "accessibility", steps,
                violation.get("help", "WCAG rule passes."),
                f"axe-core impact: {violation.get('impact', 'unknown')}",
                evidence,
            ))

        # Overlapping elements
        if page.overlaps:
            findings.append(_finding(
                "Overlapping interactive elements detected", Severity.MEDIUM, "visual", steps,
                "Interactive elements do not overlap each other.",
                f"{len(page.overlaps)} overlap(s): e.g. {page.overlaps[0]['a']} ∩ {page.overlaps[0]['b']}.",
                evidence,
            ))

        # Security headers (passive)
        if request.security_authorized:
            findings.extend(security_header_findings(page.headers, page.url))

    # CSRF check
    if request.csrf_check:
        findings.extend(check_csrf_protection(pages))

    # Rate-limit check
    if request.rate_limit_check and request.security_authorized:
        findings.extend(check_rate_limiting(pages))

    # File upload check
    if request.file_upload_check:
        findings.extend(check_file_upload_security(pages))

    return findings


# ---------------------------------------------------------------------------
# Security headers (passive)
# ---------------------------------------------------------------------------

def security_header_findings(headers: dict[str, str], url: str) -> list[Finding]:
    expected = {
        "content-security-policy",
        "x-content-type-options",
        "referrer-policy",
        "x-frame-options",
        "strict-transport-security",
    }
    missing = sorted(h for h in expected if h not in {k.lower() for k in headers})
    findings: list[Finding] = []
    if missing:
        findings.append(_finding(
            "Recommended security headers are missing", Severity.LOW, "security",
            [f"Request {url}"],
            "Recommended response headers are configured.",
            f"Missing: {', '.join(missing)}.",
            [Evidence("network", detail="Passive header inspection only.")],
        ))
    cookies = headers.get("set-cookie", "").lower()
    if cookies and ("secure" not in cookies or "httponly" not in cookies):
        findings.append(_finding(
            "Session cookie lacks recommended flags", Severity.MEDIUM, "security",
            [f"Request {url}"],
            "Session cookies include Secure and HttpOnly flags.",
            "A Set-Cookie response did not include all recommended flags.",
            [Evidence("network", detail="Passive cookie-header inspection.")],
        ))
    if url.startswith("http://"):
        findings.append(_finding(
            "Target is not using HTTPS", Severity.HIGH, "security",
            [f"Request {url}"],
            "Authenticated application traffic uses HTTPS.",
            "The target URL uses unencrypted HTTP.",
            [Evidence("network", detail="URL scheme inspection.")],
        ))
    return findings


# ---------------------------------------------------------------------------
# CSRF protection check
# ---------------------------------------------------------------------------

def check_csrf_protection(pages: list[PageSnapshot]) -> list[Finding]:
    """Check POST/PUT/DELETE forms for the presence of a CSRF token hidden input."""
    findings: list[Finding] = []
    reported_urls: set[str] = set()
    for page in pages:
        if page.url in reported_urls:
            continue
        for form in page.forms_detail:
            if form.get("method", "get").lower() not in ("post", "put", "delete"):
                continue
            if form.get("input_count", 0) == 0:
                continue
            if form.get("has_csrf_token", False):
                continue
            reported_urls.add(page.url)
            findings.append(Finding(
                f"SEC-CSRF-{abs(hash((page.url, form.get('action', '')))) % 100000:05d}",
                "Form lacks CSRF protection token",
                Severity.HIGH, "P1", "security",
                [f"Open {page.url}", f"Inspect {form.get('method','POST').upper()} form (action: {form.get('action','?')})"],
                "POST/PUT/DELETE forms include a hidden CSRF token to prevent cross-site request forgery.",
                f"A {form.get('method','post').upper()} form has no CSRF token hidden input (checked: csrf, _token, authenticity_token).",
                "CSRF token missing — attackers could forge requests on behalf of authenticated users.",
                "Add a server-generated CSRF token as a hidden field and validate it for all state-changing requests.",
                [Evidence("screenshot", page.screenshot or "", page.url)],
            ))
            break  # one finding per page
    return findings


# ---------------------------------------------------------------------------
# Rate-limit detection
# ---------------------------------------------------------------------------

def check_rate_limiting(pages: list[PageSnapshot]) -> list[Finding]:
    """Send 15 rapid GET requests to API endpoints and look for HTTP 429."""
    findings: list[Finding] = []
    api_urls = list({url for page in pages for url in page.api_urls
                     if url.startswith("http")})[:3]
    for url in api_urls[:2]:
        got_429 = False
        for _ in range(15):
            try:
                req = Request(url, headers={"Accept": "application/json"}, method="GET")
                urlopen(req, timeout=3)
            except HTTPError as exc:
                if exc.code == 429:
                    got_429 = True
                    break
            except Exception:
                break
        if not got_429:
            findings.append(Finding(
                f"SEC-RATE-{abs(hash(url)) % 100000:05d}",
                "No rate limiting detected on API endpoint",
                Severity.MEDIUM, "P2", "security",
                [f"Send 15 rapid GET requests to {url}"],
                "API endpoint returns HTTP 429 when request rate is exceeded.",
                f"15 rapid consecutive requests to {url} returned no HTTP 429.",
                "Rate limiting may not be configured for this endpoint.",
                "Implement rate limiting (token bucket, sliding window) to protect against abuse and DDoS.",
                [Evidence("network", detail=f"15 rapid GETs to: {url}")],
            ))
    return findings


# ---------------------------------------------------------------------------
# File upload security check
# ---------------------------------------------------------------------------

def check_file_upload_security(pages: list[PageSnapshot]) -> list[Finding]:
    """Flag file-upload inputs that lack type restrictions."""
    findings: list[Finding] = []
    for page in pages:
        for fi in page.file_inputs:
            if not fi.get("accept", ""):
                findings.append(Finding(
                    f"SEC-UPLOAD-{abs(hash((page.url, fi.get('name','')))) % 100000:05d}",
                    "File upload input lacks type restriction",
                    Severity.MEDIUM, "P2", "security",
                    [f"Open {page.url}", f"Locate file input: {fi.get('name','(unnamed)')}"],
                    "File upload controls restrict accepted types via the 'accept' attribute and server-side validation.",
                    f"File input '{fi.get('name','(unnamed)')}' has no 'accept' attribute restriction.",
                    "Missing client-side type restriction may allow upload of unexpected file types.",
                    "Add 'accept' attribute (e.g. accept='image/*,.pdf') and enforce type validation server-side.",
                    [Evidence("screenshot", page.screenshot or "", page.url)],
                ))
    return findings


# ---------------------------------------------------------------------------
# Accessibility score
# ---------------------------------------------------------------------------

def compute_accessibility_score(findings: list[Finding]) -> float:
    """Compute a 0–100 accessibility score from audit findings."""
    a11y = [f for f in findings if f.module == "accessibility"]
    crit_high = sum(1 for f in a11y if f.severity in {Severity.CRITICAL, Severity.HIGH})
    medium = sum(1 for f in a11y if f.severity == Severity.MEDIUM)
    low = sum(1 for f in a11y if f.severity == Severity.LOW)
    return round(max(0.0, 100.0 - crit_high * 15.0 - medium * 7.0 - low * 3.0), 1)


def classify_wcag_level(score: float) -> str:
    if score >= 95:
        return "AAA"
    if score >= 80:
        return "AA"
    if score >= 60:
        return "A"
    return "Needs Work"


# ---------------------------------------------------------------------------
# Internal helper
# ---------------------------------------------------------------------------

def _finding(
    title: str, severity: Severity, module: str,
    steps: list[str], expected: str, actual: str, evidence: list[Evidence],
) -> Finding:
    return Finding(
        f"BUG-{abs(hash((title, actual))) % 100000:05d}",
        title, severity,
        "P1" if severity in {Severity.CRITICAL, Severity.HIGH} else "P2",
        module, steps, expected, actual,
        "Automated audit detected a missing or unexpected implementation detail.",
        "Inspect the affected component, implement the expected behaviour, and add a regression test.",
        evidence,
    )
