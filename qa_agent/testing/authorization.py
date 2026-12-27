"""Authorization testing: role discovery, privilege comparison, direct URL access, API authorization.

Authenticates as each configured RoleAccount, discovers accessible pages/resources,
identifies privileged routes, and tests cross-role access. Only reports a vulnerability
when actual unauthorized access is demonstrated.
"""
from __future__ import annotations

import json
import re
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlparse
from urllib.request import Request

from qa_agent.browsering.sessions import open_guarded, start_browser
from qa_agent.core.models import (
    Credentials,
    Evidence,
    Finding,
    PageSnapshot,
    RoleAccount,
    RunRequest,
    Severity,
)
from qa_agent.logic.element_semantics import is_prohibited_url
from qa_agent.logic.guarded_http import guarded_urlopen as urlopen
from qa_agent.logic.network_guard import SIGN_IN, authorized
from qa_agent.logic.safety import is_excluded_path, leads_to_this_computer, same_origin


# ---------------------------------------------------------------------------
# Data containers
# ---------------------------------------------------------------------------

class RoleResourceMap:
    """Tracks which resources each role can access."""
    __slots__ = ("role", "accessible_urls", "denied_urls", "api_results", "privileged_urls")

    def __init__(self, role: str) -> None:
        self.role = role
        self.accessible_urls: list[str] = []
        self.denied_urls: list[str] = []
        self.api_results: list[dict[str, Any]] = []
        self.privileged_urls: list[str] = []


class AuthzFinding:
    """Intermediate finding before conversion to the standard Finding model."""
    __slots__ = (
        "finding_id", "title", "role", "target", "expected", "actual",
        "severity", "confidence", "evidence_detail", "recommendation",
    )

    def __init__(
        self, finding_id: str, title: str, role: str, target: str,
        expected: str, actual: str, severity: Severity, confidence: float,
        evidence_detail: str, recommendation: str,
    ) -> None:
        self.finding_id = finding_id
        self.title = title
        self.role = role
        self.target = target
        self.expected = expected
        self.actual = actual
        self.severity = severity
        self.confidence = confidence
        self.evidence_detail = evidence_detail
        self.recommendation = recommendation

    def to_finding(self) -> Finding:
        return Finding(
            self.finding_id,
            self.title,
            self.severity,
            "P1" if self.severity in {Severity.CRITICAL, Severity.HIGH} else "P2",
            "authorization",
            [
                f"Authenticate as role: {self.role}",
                f"Access target: {self.target}",
                f"Verify authorization enforcement",
            ],
            self.expected,
            self.actual,
            "Authorization enforcement may be missing or misconfigured for this resource.",
            self.recommendation,
            [Evidence("authorization-test", detail=self.evidence_detail)],
            is_bug=True,
            confidence=self.confidence,
            category="authorization",
        )


# ---------------------------------------------------------------------------
# Denial detection helpers
# ---------------------------------------------------------------------------

_DENIAL_INDICATORS = [
    "unauthorized", "forbidden", "access denied", "not authorized",
    "permission denied", "403", "401", "login", "sign in", "log in",
    "session expired", "not allowed", "insufficient privileges",
    "you do not have permission", "requires authentication",
]

_PRIVILEGED_ROUTE_PATTERNS = [
    r"/admin", r"/settings", r"/users", r"/config", r"/manage",
    r"/roles", r"/permissions", r"/system", r"/audit", r"/logs",
    r"/billing", r"/reports", r"/analytics", r"/internal",
]


def _is_denial_response(status: int | None, content: str, current_url: str, original_url: str) -> bool:
    """Determine whether the response represents a valid access denial."""
    if status in {401, 403}:
        return True
    content_lower = content.lower()
    if any(indicator in content_lower for indicator in _DENIAL_INDICATORS):
        return True
    # Redirect to login page
    parsed_current = urlparse(current_url).path.lower()
    parsed_original = urlparse(original_url).path.lower()
    if parsed_current != parsed_original and any(
        kw in parsed_current for kw in ("login", "signin", "sign-in", "auth")
    ):
        return True
    return False


def _is_privileged_route(url: str) -> bool:
    """Check whether a URL path matches common privileged route patterns."""
    path = urlparse(url).path.lower()
    return any(re.search(pattern, path) for pattern in _PRIVILEGED_ROUTE_PATTERNS)


def _sanitize_for_log(text: str, max_len: int = 500) -> str:
    """Sanitize text for evidence logs — never include credentials or tokens."""
    # Strip anything that looks like a token, cookie, or auth header
    sanitized = re.sub(
        r'(password|token|cookie|authorization|session|secret|api[_-]?key)\s*[:=]\s*\S+',
        r'\1=[REDACTED]',
        text,
        flags=re.IGNORECASE,
    )
    return sanitized[:max_len]


# ---------------------------------------------------------------------------
# Browser-based authorization testing
# ---------------------------------------------------------------------------

def _login_as_role(page, role_account: RoleAccount, base_url: str, timeout_error) -> bool:
    """Authenticate as a specific role using the browser. Returns True on success."""
    try:
        page.goto(base_url, wait_until="domcontentloaded", timeout=15000)
        page.wait_for_timeout(500)

        creds = role_account.credentials
        # Fill username
        u_sel = creds.username_selector
        try:
            page.locator(u_sel).first.fill(creds.username, timeout=5000)
        except Exception:
            page.locator(
                'input[type="email"], input[name*="user" i], input[name*="email" i], '
                'input[autocomplete="username"]'
            ).first.fill(creds.username, timeout=5000)

        # Fill password
        p_sel = creds.password_selector
        try:
            page.locator(p_sel).first.fill(creds.password, timeout=5000)
        except Exception:
            page.locator('input[type="password"]').first.fill(creds.password, timeout=5000)

        # Submit
        s_sel = creds.submit_selector
        with authorized(page, SIGN_IN):
            try:
                page.locator(s_sel).first.click(timeout=5000)
            except Exception:
                try:
                    page.locator(
                        'button[type="submit"], input[type="submit"], button:not([type])'
                    ).first.click(timeout=5000)
                except Exception:
                    page.locator(p_sel).first.press("Enter")

            try:
                page.wait_for_load_state("networkidle", timeout=5000)
            except Exception:
                pass
            page.wait_for_load_state("domcontentloaded", timeout=10000)

        # Verify login succeeded — password field should be hidden
        try:
            page.locator(p_sel).first.wait_for(state="hidden", timeout=4000)
        except Exception:
            pass
        return not page.locator(p_sel).first.is_visible()
    except Exception:
        return False


def _logout(page, base_url: str) -> None:
    """Attempt to log out the current user."""
    logout_selectors = [
        'a[href*="logout" i]', 'a[href*="signout" i]', 'a[href*="sign-out" i]',
        'a[href*="log-out" i]', '[aria-label*="logout" i]', '[aria-label*="sign out" i]',
    ]
    try:
        for sel in logout_selectors:
            try:
                loc = page.locator(sel).first
                if loc.count() and loc.is_visible():
                    loc.click(timeout=3000)
                    page.wait_for_load_state("domcontentloaded", timeout=5000)
                    return
            except Exception:
                continue
        for name in ("Logout", "Log Out", "Sign Out", "Signout"):
            for role_name in ("button", "link", "menuitem"):
                try:
                    loc = page.get_by_role(role_name, name=name, exact=False).first
                    if loc.count() and loc.is_visible():
                        loc.click(timeout=3000)
                        page.wait_for_load_state("domcontentloaded", timeout=5000)
                        return
                except Exception:
                    continue
    except Exception:
        pass
    # Fallback: clear cookies to force logout
    try:
        page.context.clear_cookies()
    except Exception:
        pass


def _discover_accessible_pages(page, base_url: str, max_pages: int = 20, excluded_paths: Iterable[str] = ()) -> list[str]:
    """Discover pages accessible to the currently authenticated user.

    Links that end the session or delete something are left out: opening them is the action.
    """
    accessible: list[str] = []
    try:
        dom_data = page.evaluate("""() => {
            return {
                links: [...document.links].map(a => a.href).filter(Boolean),
                navLinks: [...document.querySelectorAll(
                    'nav a, [role=navigation] a, header nav a, .navbar a, .nav-menu a, .sidebar a, .menu a'
                )].map(a => a.href).filter(Boolean),
            };
        }""")
        origin = urlparse(base_url)
        seen: set[str] = set()
        for url in dom_data.get("navLinks", []) + dom_data.get("links", []):
            parsed = urlparse(url)
            # Same origin only
            if parsed.netloc and parsed.netloc != origin.netloc:
                continue
            # Strip fragments
            clean = url.split("#")[0].rstrip("/")
            if is_prohibited_url(url) or is_excluded_path(url, excluded_paths):
                continue
            if clean not in seen and len(seen) < max_pages:
                seen.add(clean)
                accessible.append(clean)
    except Exception:
        pass
    return accessible


def _capture_evidence_screenshot(page, evidence_dir: Path, name: str) -> str | None:
    """Capture a screenshot for evidence, return path or None."""
    try:
        path = evidence_dir / f"authz-{name[:60].replace('/', '_').replace(' ', '-')}.png"
        page.screenshot(path=str(path), full_page=True)
        return str(path)
    except Exception:
        return None


def _open_session(browser, request: RunRequest):
    """Context and page for one role. Its cookies and requests stay with the tested website."""
    session = open_guarded(browser, request, {"viewport": {"width": 1440, "height": 900}})
    return session.context, session.page


def run_authorization_tests(
    request: RunRequest,
    snapshots: list[PageSnapshot],
    evidence_dir: Path,
) -> list[Finding]:
    """Execute real authorization testing across all configured role accounts.

    Pipeline:
    1. For each role → authenticate → discover accessible pages.
    2. Identify privileged pages (admin/settings/users routes).
    3. Compare privileges across roles.
    4. For privileged routes found by higher roles, test access from lower roles.
    5. Test API authorization across roles.
    6. Only report findings when actual unauthorized access is demonstrated.
    """
    if not request.role_accounts or len(request.role_accounts) < 2:
        return []
    if not request.security_authorized:
        return []

    try:
        from playwright.sync_api import TimeoutError as PwTimeout, sync_playwright
    except ImportError:
        return [_authz_note("AUTHZ-IMPORT", "Playwright not installed; authorization tests skipped.")]

    findings: list[Finding] = []
    role_maps: list[RoleResourceMap] = []

    with sync_playwright() as pw:
        browser = start_browser(pw.chromium, request.url, request.headless)

        # ── Phase 1: Discover accessible resources per role ──────────────
        for account in request.role_accounts:
            ctx, page = _open_session(browser, request)
            resource_map = RoleResourceMap(account.role)

            try:
                logged_in = _login_as_role(page, account, request.url, PwTimeout)
                if not logged_in:
                    findings.append(_authz_note(
                        f"AUTHZ-LOGIN-{account.role.upper()}",
                        f"Could not authenticate as role '{account.role}'; "
                        f"authorization tests for this role were skipped.",
                    ))
                    continue

                # Discover accessible pages
                resource_map.accessible_urls = _discover_accessible_pages(
                    page, request.url, request.max_pages, request.excluded_paths
                )

                # Identify privileged routes
                resource_map.privileged_urls = [
                    url for url in resource_map.accessible_urls
                    if _is_privileged_route(url)
                ]

                # Test each discovered page for actual accessibility
                verified_accessible: list[str] = []
                for url in resource_map.accessible_urls[:request.max_pages]:
                    try:
                        page.goto(url, wait_until="domcontentloaded", timeout=10000)
                        page.wait_for_timeout(300)
                        content = page.content()
                        status = page.evaluate("() => document.readyState") and 200
                        if not _is_denial_response(None, content, page.url, url):
                            verified_accessible.append(url)
                        else:
                            resource_map.denied_urls.append(url)
                    except Exception:
                        resource_map.denied_urls.append(url)

                resource_map.accessible_urls = verified_accessible
                role_maps.append(resource_map)

            finally:
                ctx.close()

        # ── Phase 2: Compare privileges and identify privileged-only routes ──
        if len(role_maps) < 2:
            browser.close()
            return findings

        # Find highest-privileged role (most accessible URLs)
        role_maps.sort(key=lambda rm: len(rm.accessible_urls), reverse=True)
        privileged_role = role_maps[0]
        lower_roles = role_maps[1:]

        # Identify routes exclusive to the privileged role
        lower_all_urls: set[str] = set()
        for rm in lower_roles:
            lower_all_urls.update(rm.accessible_urls)

        privileged_exclusive = [
            url for url in privileged_role.accessible_urls
            if url not in lower_all_urls
        ]

        # Also add any privileged-pattern routes from the privileged role
        for url in privileged_role.privileged_urls:
            if url not in privileged_exclusive:
                privileged_exclusive.append(url)

        # ── Phase 3: Direct URL access testing ──────────────────────────
        for lower_rm in lower_roles:
            account = next(
                (a for a in request.role_accounts if a.role == lower_rm.role), None
            )
            if not account:
                continue

            ctx, page = _open_session(browser, request)
            try:
                logged_in = _login_as_role(page, account, request.url, PwTimeout)
                if not logged_in:
                    continue

                for priv_url in privileged_exclusive[:15]:
                    try:
                        page.goto(priv_url, wait_until="domcontentloaded", timeout=10000)
                        page.wait_for_timeout(500)
                        content = page.content()
                        current_url = page.url

                        if _is_denial_response(None, content, current_url, priv_url):
                            # Access properly denied — not a vulnerability
                            continue

                        # Access was NOT denied — this is a potential vulnerability
                        screenshot_path = _capture_evidence_screenshot(
                            page, evidence_dir,
                            f"{lower_rm.role}-accessing-{urlparse(priv_url).path}"
                        )
                        sanitized_content = _sanitize_for_log(content[:300])

                        findings.append(AuthzFinding(
                            f"AUTHZ-002-{abs(hash((lower_rm.role, priv_url))) % 100000:05d}",
                            f"Privileged route accessible to lower role: {lower_rm.role}",
                            lower_rm.role,
                            priv_url,
                            f"Role '{lower_rm.role}' should be denied access to {priv_url}.",
                            f"Role '{lower_rm.role}' accessed privileged route {priv_url} "
                            f"without denial. Page content preview: {sanitized_content[:200]}",
                            Severity.HIGH,
                            0.85,
                            f"Role: {lower_rm.role}, URL: {priv_url}, "
                            f"Landed on: {current_url}, "
                            f"Screenshot: {screenshot_path or 'N/A'}",
                            "Implement server-side authorization checks for all privileged "
                            "routes. Verify role permissions before serving content.",
                        ).to_finding())

                    except Exception:
                        continue

            finally:
                ctx.close()

        # ── Phase 4: Privileged function/action testing ─────────────────
        # Look for admin-like actions on pages accessible to lower roles
        for lower_rm in lower_roles:
            account = next(
                (a for a in request.role_accounts if a.role == lower_rm.role), None
            )
            if not account:
                continue

            ctx, page = _open_session(browser, request)
            try:
                logged_in = _login_as_role(page, account, request.url, PwTimeout)
                if not logged_in:
                    continue

                # Check for privileged UI elements on shared pages
                shared_urls = [
                    url for url in lower_rm.accessible_urls
                    if url in privileged_role.accessible_urls
                ]
                for shared_url in shared_urls[:10]:
                    try:
                        page.goto(shared_url, wait_until="domcontentloaded", timeout=10000)
                        page.wait_for_timeout(300)

                        # Look for admin/privileged actions that should be hidden
                        admin_elements = page.evaluate("""() => {
                            const selectors = [
                                '[data-role="admin"]', '[class*="admin"]',
                                'button:has-text("Delete User")', 'button:has-text("Manage Users")',
                                'a:has-text("Admin")', 'a:has-text("Settings")',
                                'button:has-text("Remove")', 'button:has-text("Ban")',
                                '[href*="/admin"]', '[href*="/settings"]',
                                '[href*="/manage"]', '[href*="/users"]',
                            ];
                            const found = [];
                            for (const sel of selectors) {
                                try {
                                    const els = document.querySelectorAll(sel);
                                    for (const el of els) {
                                        if (el.offsetParent !== null) {
                                            found.push({
                                                tag: el.tagName,
                                                text: (el.textContent || '').trim().substring(0, 80),
                                                href: el.href || '',
                                            });
                                        }
                                    }
                                } catch(e) {}
                            }
                            return found;
                        }""")

                        if admin_elements:
                            screenshot_path = _capture_evidence_screenshot(
                                page, evidence_dir,
                                f"{lower_rm.role}-admin-elements-{urlparse(shared_url).path}"
                            )
                            element_summary = ", ".join(
                                f"{el.get('tag', '?')}[{el.get('text', '')[:40]}]"
                                for el in admin_elements[:5]
                            )
                            findings.append(AuthzFinding(
                                f"AUTHZ-003-{abs(hash((lower_rm.role, shared_url))) % 100000:05d}",
                                f"Privileged UI functions visible to role: {lower_rm.role}",
                                lower_rm.role,
                                shared_url,
                                f"Privileged admin controls should not be visible to role '{lower_rm.role}'.",
                                f"Admin/privileged UI elements found on {shared_url} while "
                                f"authenticated as '{lower_rm.role}': {element_summary}",
                                Severity.MEDIUM,
                                0.70,
                                f"Role: {lower_rm.role}, URL: {shared_url}, "
                                f"Elements: {element_summary}, "
                                f"Screenshot: {screenshot_path or 'N/A'}",
                                "Implement UI-level authorization to hide privileged "
                                "controls from unauthorized roles. Enforce server-side "
                                "checks for any actions triggered by these controls.",
                            ).to_finding())

                    except Exception:
                        continue

            finally:
                ctx.close()

        browser.close()

    # ── Phase 5: API authorization testing ───────────────────────────
    api_findings = _test_api_authorization(request, snapshots)
    findings.extend(api_findings)

    # ── Phase 6: Build AUTHZ-001 role comparison finding ─────────────
    if role_maps:
        findings.insert(0, _build_role_comparison_finding(role_maps, privileged_exclusive))

    return findings


# ---------------------------------------------------------------------------
# API authorization testing
# ---------------------------------------------------------------------------

def _test_api_authorization(
    request: RunRequest, snapshots: list[PageSnapshot],
) -> list[Finding]:
    """Test API endpoints across roles: unauthenticated, invalid auth, cross-role."""
    findings: list[Finding] = []
    if not request.role_accounts or len(request.role_accounts) < 2:
        return findings

    # Collect discovered API URLs. Role tokens belong to the tested application, never to others whose API a page uses.
    api_urls = sorted({
        url for snap in snapshots for url in snap.api_urls
        if any(same_origin(url, own) for own in (request.url, request.api_base_url or ""))
        and not is_prohibited_url(url) and not is_excluded_path(url, request.excluded_paths)
    })[:15]

    if not api_urls:
        return findings

    # Sort roles by privilege level (using number of configured headers as proxy)
    sorted_accounts = sorted(
        request.role_accounts,
        key=lambda a: len(a.api_headers),
        reverse=True,
    )
    privileged_account = sorted_accounts[0]
    lower_accounts = sorted_accounts[1:]

    for api_url in api_urls:
        local = leads_to_this_computer(api_url, request.run_id)
        # ── Test 1: Unauthenticated access ───────────────────────────
        unauth_result = _api_request(api_url, "GET", {}, local)
        if unauth_result and 200 <= unauth_result["status"] < 300:
            findings.append(Finding(
                f"AUTHZ-004-UNAUTH-{abs(hash(api_url)) % 100000:05d}",
                "API accessible without authentication",
                Severity.HIGH, "P1", "authorization",
                [f"Send unauthenticated GET to {api_url}"],
                "API endpoint should require authentication.",
                f"Unauthenticated request returned HTTP {unauth_result['status']}. "
                f"Response preview: {_sanitize_for_log(unauth_result.get('body_preview', ''), 200)}",
                "API endpoint does not enforce authentication.",
                "Implement authentication middleware for all protected API endpoints.",
                [Evidence("authorization-test", detail=f"URL: {api_url}, Status: {unauth_result['status']}")],
                confidence=0.80,
                category="authorization",
            ))

        # ── Test 2: Invalid authentication ───────────────────────────
        invalid_headers = {"Authorization": "Bearer invalid-token-12345"}
        invalid_result = _api_request(api_url, "GET", invalid_headers, local)
        if invalid_result and 200 <= invalid_result["status"] < 300:
            findings.append(Finding(
                f"AUTHZ-004-INVALID-{abs(hash(api_url)) % 100000:05d}",
                "API accepts invalid authentication token",
                Severity.CRITICAL, "P1", "authorization",
                [f"Send GET with invalid Bearer token to {api_url}"],
                "API should reject invalid authentication tokens with 401.",
                f"Invalid token accepted, returned HTTP {invalid_result['status']}.",
                "API does not validate authentication tokens.",
                "Implement proper token validation on every authenticated endpoint.",
                [Evidence("authorization-test", detail=f"URL: {api_url}, Status: {invalid_result['status']}")],
                confidence=0.90,
                category="authorization",
            ))

        # ── Test 3: Privileged role access ───────────────────────────
        priv_result = _api_request(api_url, "GET", privileged_account.api_headers, local)

        # ── Test 4: Lower-privileged role access to privileged endpoints ─
        if priv_result and 200 <= priv_result["status"] < 300:
            for lower_acct in lower_accounts:
                lower_result = _api_request(api_url, "GET", lower_acct.api_headers, local)
                if lower_result and 200 <= lower_result["status"] < 300:
                    # Both roles got 200 — check if responses differ (data leakage)
                    priv_body = priv_result.get("body_preview", "")
                    lower_body = lower_result.get("body_preview", "")

                    # If endpoint is privileged (admin pattern) and lower role gets same data
                    if _is_privileged_route(api_url):
                        findings.append(Finding(
                            f"AUTHZ-004-CROSS-{abs(hash((lower_acct.role, api_url))) % 100000:05d}",
                            f"Lower role '{lower_acct.role}' accessing privileged API",
                            Severity.HIGH, "P1", "authorization",
                            [
                                f"Authenticate as privileged role: {privileged_account.role}",
                                f"Access API: {api_url}",
                                f"Authenticate as lower role: {lower_acct.role}",
                                f"Access same API: {api_url}",
                            ],
                            f"Role '{lower_acct.role}' should be denied access to privileged API endpoint.",
                            f"Both '{privileged_account.role}' (HTTP {priv_result['status']}) and "
                            f"'{lower_acct.role}' (HTTP {lower_result['status']}) "
                            f"received successful responses from privileged API.",
                            "Authorization boundary not enforced at the API level.",
                            "Implement role-based access control (RBAC) on API endpoints.",
                            [Evidence(
                                "authorization-test",
                                detail=f"URL: {api_url}, "
                                       f"{privileged_account.role}: {priv_result['status']}, "
                                       f"{lower_acct.role}: {lower_result['status']}",
                            )],
                            confidence=0.80,
                            category="authorization",
                        ))

    return findings


def _api_request(url: str, method: str, headers: dict[str, str], allow_loopback: bool | None = None) -> dict[str, Any] | None:
    """Make an API request and return sanitized result. Never logs tokens/cookies, never takes them to another origin."""
    safe_headers = {"Accept": "application/json", "Content-Type": "application/json"}
    safe_headers.update({str(k): str(v) for k, v in headers.items()})

    try:
        req = Request(url, headers=safe_headers, method=method)
        t0 = time.perf_counter()
        with urlopen(req, timeout=10, allow_loopback=allow_loopback, same_origin_only=True) as response:
            body = response.read(50_000)
            return {
                "status": response.status,
                "latency_ms": (time.perf_counter() - t0) * 1000,
                "body_preview": _sanitize_for_log(body.decode("utf-8", errors="replace"), 300),
            }
    except HTTPError as exc:
        return {"status": exc.code, "latency_ms": 0, "body_preview": ""}
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Role comparison finding
# ---------------------------------------------------------------------------

def _build_role_comparison_finding(
    role_maps: list[RoleResourceMap], privileged_exclusive: list[str],
) -> Finding:
    """AUTHZ-001: Summary finding comparing role access across all tested roles."""
    role_summary_parts: list[str] = []
    for rm in role_maps:
        accessible = ", ".join(
            urlparse(u).path or u for u in rm.accessible_urls[:10]
        )
        denied = ", ".join(
            urlparse(u).path or u for u in rm.denied_urls[:5]
        )
        role_summary_parts.append(
            f"Role '{rm.role}': {len(rm.accessible_urls)} accessible pages "
            f"({accessible or 'none discovered'})"
            + (f", denied: {denied}" if denied else "")
        )

    exclusive_summary = ", ".join(
        urlparse(u).path or u for u in privileged_exclusive[:10]
    ) or "none identified"

    return Finding(
        "AUTHZ-001",
        "Role Authorization Comparison",
        Severity.INFORMATIONAL,
        "P2",
        "authorization",
        [
            "Authenticate as each configured role",
            "Discover accessible pages per role",
            "Compare privileges across roles",
        ],
        "Each role has appropriate access limited to its authorization scope.",
        "\n".join(role_summary_parts)
        + f"\nPrivileged-exclusive routes: {exclusive_summary}",
        "Role authorization boundaries were tested. See individual AUTHZ findings for violations.",
        "Review role-specific access policies and ensure server-side enforcement.",
        [Evidence("authorization-test", detail="Role comparison summary")],
        is_bug=False,
        confidence=1.0,
        category="authorization",
    )


# ---------------------------------------------------------------------------
# Helper for informational notes
# ---------------------------------------------------------------------------

def _authz_note(finding_id: str, message: str) -> Finding:
    return Finding(
        finding_id, message, Severity.INFORMATIONAL, "P3", "authorization",
        [], "Authorization testing completes successfully.", message,
        "See message for details.", "Review configuration and retry.",
        [], is_bug=False, confidence=1.0, category="authorization",
    )
