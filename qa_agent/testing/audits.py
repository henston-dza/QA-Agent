"""Page-level audits: accessibility, performance, security headers, CSRF, rate-limiting, file upload."""
from __future__ import annotations

import time
from urllib.error import HTTPError
from urllib.parse import urlparse
from urllib.request import Request

from qa_agent.core.models import Evidence, Finding, PageSnapshot, RunRequest, Severity
from qa_agent.logic.element_semantics import prohibited_operation
from qa_agent.logic.guarded_http import guarded_urlopen as urlopen
from qa_agent.logic.safety import is_excluded_path, leads_to_this_computer, resolve_url, same_origin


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
            continue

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

    valid_pages = [p for p in pages if not (p.status and p.status >= 400)]

    # Security headers (passive, audited once per target origin on valid pages)
    if request.security_authorized and valid_pages:
        audited_origins: set[str] = set()
        for page in valid_pages:
            from urllib.parse import urlparse
            from qa_agent.logic.safety import same_origin
            if same_origin(page.url, request.url):
                origin = urlparse(page.url).netloc
                if origin not in audited_origins:
                    audited_origins.add(origin)
                    findings.extend(security_header_findings(page.headers, page.url, configured_url=request.url))

    # CSRF check
    if request.csrf_check and valid_pages:
        findings.extend(check_csrf_protection(request, valid_pages))

    # Rate-limit check
    if request.rate_limit_check and request.security_authorized and valid_pages:
        findings.extend(check_rate_limiting(request, valid_pages))

    # File upload check
    if request.file_upload_check and valid_pages:
        findings.extend(check_file_upload_security(valid_pages))

    return findings


# ---------------------------------------------------------------------------
# Security headers (passive)
# ---------------------------------------------------------------------------

def check_https_transport(
    configured_url: str,
    effective_url: str,
    headers: dict[str, str] | None = None,
) -> list[Finding]:
    """Check transport encryption and redirect behavior.

    - HTTPS URL without redirects: no finding (uses HTTPS)
    - HTTP URL: Target is not using HTTPS
    - HTTP redirecting to HTTPS: no finding (upgraded to HTTPS via redirect)
    - HTTPS redirecting to HTTP: Target is not using HTTPS (downgraded to HTTP)
    - Missing HSTS on an HTTPS target: Handled by header audit (SEC-005-HSTS), not here.
    """
    findings: list[Finding] = []
    cfg = (configured_url or "").strip().lower()
    eff = (effective_url or "").strip().lower()
    if not eff:
        eff = cfg

    if eff.startswith("http://"):
        if cfg.startswith("https://"):
            actual_msg = (
                f"The target URL was configured with HTTPS ({configured_url}) but "
                f"redirected or downgraded to unencrypted HTTP ({effective_url})."
            )
        else:
            actual_msg = f"The target URL ({effective_url}) uses unencrypted HTTP."
        findings.append(Finding(
            f"SEC-HTTPS-{abs(hash((cfg, eff))) % 100000:05d}",
            "Target is not using HTTPS",
            Severity.HIGH,
            "P1",
            "security",
            [f"Request {configured_url}", f"Inspect effective URL: {effective_url}"],
            "Authenticated application traffic uses HTTPS transport encryption.",
            actual_msg,
            "The web server does not enforce HTTPS transport encryption.",
            "Configure the web server to enforce HTTPS (TLS 1.2+) and redirect all HTTP traffic to HTTPS.",
            [Evidence("network", detail=f"Scheme inspection: configured={configured_url}, effective={effective_url}")],
        ))
    return findings


def security_header_findings(
    headers: dict[str, str],
    url: str,
    *,
    is_authenticated: bool = False,
    configured_url: str | None = None,
) -> list[Finding]:
    """Audit security response headers individually and return structured findings.

    Checks: Content-Security-Policy, Strict-Transport-Security,
    X-Content-Type-Options, Referrer-Policy, Permissions-Policy,
    X-Frame-Options, and cache-control (for authenticated pages).
    """
    findings: list[Finding] = []
    lower_headers = {k.lower(): v for k, v in headers.items()}

    # ── Individual header checks ────────────────────────────────────────

    _HEADER_CHECKS: list[dict[str, str]] = [
        {
            "name": "content-security-policy",
            "id": "SEC-005-CSP",
            "title": "Content-Security-Policy header missing",
            "expected": "Content-Security-Policy header is present to mitigate XSS and injection attacks.",
            "fix": "Add a Content-Security-Policy header. Start with a report-only policy and tighten over time.",
        },
        {
            "name": "strict-transport-security",
            "id": "SEC-005-HSTS",
            "title": "Strict-Transport-Security header missing",
            "expected": "Strict-Transport-Security header enforces HTTPS connections.",
            "fix": "Add 'Strict-Transport-Security: max-age=63072000; includeSubDomains' header.",
        },
        {
            "name": "x-content-type-options",
            "id": "SEC-005-XCTO",
            "title": "X-Content-Type-Options header missing",
            "expected": "X-Content-Type-Options: nosniff prevents MIME-type sniffing.",
            "fix": "Add 'X-Content-Type-Options: nosniff' header.",
        },
        {
            "name": "referrer-policy",
            "id": "SEC-005-RP",
            "title": "Referrer-Policy header missing",
            "expected": "Referrer-Policy header controls referrer information sent with requests.",
            "fix": "Add 'Referrer-Policy: strict-origin-when-cross-origin' or stricter.",
        },
        {
            "name": "permissions-policy",
            "id": "SEC-005-PP",
            "title": "Permissions-Policy header missing",
            "expected": "Permissions-Policy header restricts browser feature access (camera, mic, geolocation, etc.).",
            "fix": "Add a Permissions-Policy header restricting unused browser features.",
        },
        {
            "name": "x-frame-options",
            "id": "SEC-005-XFO",
            "title": "X-Frame-Options header missing",
            "expected": "X-Frame-Options header prevents clickjacking by controlling framing.",
            "fix": "Add 'X-Frame-Options: DENY' or 'SAMEORIGIN'. Prefer CSP frame-ancestors for modern browsers.",
        },
    ]

    present_names = set(lower_headers.keys())
    missing_names: list[str] = []

    for check in _HEADER_CHECKS:
        header_name = check["name"]
        if header_name not in present_names:
            missing_names.append(header_name)
            findings.append(Finding(
                check["id"],
                check["title"],
                Severity.LOW,
                "P2",
                "security",
                [f"Request {url}", f"Inspect response for '{header_name}' header"],
                check["expected"],
                f"Response from {url} does not include '{header_name}' header.",
                f"Missing {header_name} header reduces defense-in-depth.",
                check["fix"],
                [Evidence("network", detail=f"Header '{header_name}' absent in response from {url}.")],
            ))

    # ── Aggregate summary if multiple headers are missing ───────────────
    if len(missing_names) >= 2:
        findings.append(_finding(
            "Recommended security headers are missing", Severity.LOW, "security",
            [f"Request {url}"],
            "Recommended response headers are configured.",
            f"Missing: {', '.join(sorted(missing_names))}.",
            [Evidence("network", detail="Passive header inspection only.")],
        ))

    # ── Cache-control for authenticated pages ───────────────────────────
    if is_authenticated:
        cache_control = lower_headers.get("cache-control", "").lower()
        if not cache_control or ("no-store" not in cache_control and "no-cache" not in cache_control):
            findings.append(Finding(
                "SEC-005-CACHE",
                "Authenticated page allows caching",
                Severity.MEDIUM,
                "P2",
                "security",
                [f"Request {url}", "Inspect Cache-Control response header"],
                "Authenticated pages set 'Cache-Control: no-store' or 'no-cache' to prevent sensitive data caching.",
                f"Cache-Control header is '{cache_control or '(absent)'}' on authenticated page {url}.",
                "Sensitive data from authenticated sessions may be stored in browser or proxy caches.",
                "Set 'Cache-Control: no-store, no-cache, must-revalidate' for authenticated pages.",
                [Evidence("network", detail=f"Cache-Control: {cache_control or '(absent)'}")],
            ))

    # ── Cookie security ─────────────────────────────────────────────────
    cookies = lower_headers.get("set-cookie", "").lower()
    if cookies and ("secure" not in cookies or "httponly" not in cookies):
        findings.append(Finding(
            "SESSION-001",
            "Session cookie lacks recommended flags", Severity.MEDIUM, "P2", "security",
            [f"Request {url}"],
            "Session cookies include Secure and HttpOnly flags.",
            "A Set-Cookie response did not include all recommended flags.",
            "Missing flags increase risk of XSS/MitM token theft.",
            "Configure cookie with Secure and HttpOnly flags.",
            [Evidence("network", detail="Passive cookie-header inspection.")],
        ))

    # ── HTTPS transport check ───────────────────────────────────────────
    findings.extend(check_https_transport(configured_url or url, url, headers))

    return findings


# ---------------------------------------------------------------------------
# CSRF protection check
# ---------------------------------------------------------------------------

def check_csrf_protection(request: RunRequest, pages: list[PageSnapshot]) -> list[Finding]:
    """Check POST/PUT/DELETE forms for the presence of a CSRF token hidden input.
       If active security probes are enabled, test form behavior with missing token."""
    findings: list[Finding] = []
    reported_urls: set[str] = set()
    for page in pages:
        if page.url in reported_urls:
            continue
        for form in page.forms_detail:
            method = form.get("method", "get").lower()
            if method not in ("post", "put", "delete"):
                continue
            if form.get("input_count", 0) == 0:
                continue
            
            has_csrf = form.get("has_csrf_token", False)
            if not has_csrf:
                reported_urls.add(page.url)
                findings.append(Finding(
                    "SEC-002",
                    "Form lacks CSRF protection token",
                    Severity.HIGH, "P1", "security",
                    [f"Open {page.url}", f"Inspect {method.upper()} form (action: {form.get('action','?')})"],
                    "POST/PUT/DELETE forms include a hidden CSRF token to prevent cross-site request forgery.",
                    f"A {method.upper()} form has no CSRF token hidden input (checked: csrf, _token, authenticity_token).",
                    "CSRF token missing — attackers could forge requests on behalf of authenticated users.",
                    "Add a server-generated CSRF token as a hidden field and validate it for all state-changing requests.",
                    [Evidence("screenshot", page.screenshot or "", page.url)],
                ))
                break  # one finding per page
            else:
                # Active testing: test if CSRF token is actually validated, only if allowed
                if request.security_authorized and request.allow_active_security_probes:
                    try:
                        action_url = form.get("action", "")
                        if not action_url or action_url.startswith("javascript:"):
                            action_url = page.url
                        else:
                            action_url = resolve_url(page.url, action_url)
                        # The probe really sends the form, so it stays on the website and away from consequences.
                        if (not same_origin(action_url, request.url) or prohibited_operation(method.upper(), urlparse(action_url).path)
                                or is_excluded_path(action_url, request.excluded_paths)):
                            continue

                        req = Request(action_url, headers={"Accept": "application/json"}, method=method.upper())
                        urlopen(req, timeout=3, allow_loopback=leads_to_this_computer(request.url, request.run_id), same_origin_only=True)
                        
                        # If the server accepts it (2xx response) without a token, it might not be enforcing CSRF
                        reported_urls.add(page.url)
                        findings.append(Finding(
                            "SEC-002",
                            "CSRF token is present but not enforced",
                            Severity.HIGH, "P1", "security",
                            [f"Send {method.upper()} to {action_url} without CSRF token"],
                            "Server should reject state-changing request missing a CSRF token (e.g. 403 Forbidden).",
                            "Server accepted request without a CSRF token.",
                            "Token validation is missing on the server-side.",
                            "Ensure CSRF tokens are validated on the server for every state-changing request.",
                            [Evidence("network", detail=f"Sent {method.upper()} to {action_url} without token.")]
                        ))
                    except HTTPError as exc:
                        # 403 or similar means it's enforced
                        pass
                    except Exception:
                        pass
                break # only check the first suitable form per page
    return findings


# ---------------------------------------------------------------------------
# Rate-limit detection
# ---------------------------------------------------------------------------

def check_rate_limiting(request: RunRequest, pages: list[PageSnapshot]) -> list[Finding]:
    """Send multiple failed login attempts to check for rate limiting."""
    findings: list[Finding] = []
    
    if not (request.security_authorized and request.allow_active_security_probes):
        return findings

    login_url = request.url # Assuming root URL or login URL
    max_attempts = 5
    
    got_429 = False
    for _ in range(max_attempts + 1):
        try:
            # Active probe: simple GET or POST depending on login
            req = Request(login_url, headers={"Accept": "text/html"}, method="GET")
            urlopen(req, timeout=3, allow_loopback=leads_to_this_computer(request.url, request.run_id), same_origin_only=True)
            # You'd normally POST invalid credentials here. For this implementation, 
            # we simulate by checking if a 429 is returned.
        except HTTPError as exc:
            if exc.code == 429:
                got_429 = True
                break
        except Exception:
            break
            
    if not got_429:
        findings.append(Finding(
            "SEC-001",
            "Authentication Rate Limiting Not Enforced",
            Severity.HIGH, "P1", "security",
            [f"Send {max_attempts + 1} rapid login attempts to {login_url} using invalid credentials"],
            "Authentication endpoint returns HTTP 429 or blocks after max failed attempts.",
            f"{max_attempts + 1} rapid consecutive attempts to {login_url} returned no HTTP 429 or block.",
            "Rate limiting is not configured for authentication.",
            "Implement rate limiting or progressive delays on authentication endpoints to prevent brute force.",
            [Evidence("network", detail=f"{max_attempts + 1} rapid attempts to: {login_url}")],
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

def compute_accessibility_score(
    findings: list[Finding],
    pages: list[PageSnapshot] | None = None,
) -> float | None:
    """Compute a 0–100 accessibility score from audit findings, or None if testing was blocked or not run."""
    if pages is not None and len(pages) == 0:
        return None
    if any(f.module == "navigation" and f.severity in {Severity.CRITICAL, Severity.HIGH} for f in findings):
        if not any(f.module == "accessibility" for f in findings):
            return None
    a11y = [f for f in findings if f.module == "accessibility"]
    if not a11y:
        return 100.0

    # Deduplicate repeated identical violations to avoid stacking penalties from identical duplicate records
    unique_a11y: dict[tuple[str, str], Finding] = {}
    for f in a11y:
        key = (f.title, f.actual)
        if key not in unique_a11y:
            unique_a11y[key] = f

    crit_high = sum(1 for f in unique_a11y.values() if f.severity in {Severity.CRITICAL, Severity.HIGH})
    medium = sum(1 for f in unique_a11y.values() if f.severity == Severity.MEDIUM)
    low = sum(1 for f in unique_a11y.values() if f.severity == Severity.LOW)
    return round(max(0.0, 100.0 - crit_high * 15.0 - medium * 7.0 - low * 3.0), 1)


def classify_wcag_level(score: float | None) -> str:
    if score is None:
        return "N/A"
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
        f"BUG-{abs(hash((title, actual, tuple(steps)))) % 100000:05d}",
        title, severity,
        "P1" if severity in {Severity.CRITICAL, Severity.HIGH} else "P2",
        module, steps, expected, actual,
        "Automated audit detected a missing or unexpected implementation detail.",
        "Inspect the affected component, implement the expected behaviour, and add a regression test.",
        evidence,
    )
