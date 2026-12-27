from __future__ import annotations

from qa_agent.core.models import PageSnapshot, RunRequest, TestCase
from qa_agent.logic.functional_planner import FunctionalPlanner
from qa_agent.logic.reasoning import configured_reasoner


def _workflow_steps(workflow: str, request: RunRequest) -> list[str]:
    details = [workflow.strip()] if workflow.strip() else []
    if request.description.strip():
        details.append(request.description.strip())
    normalized = " ".join(details).strip()
    return [
        f"Locate and exercise the {normalized or 'requested workflow'} flow",
        f"Verify the visible controls and navigation for {normalized or 'the workflow'}",
        "Perform only non-mutating checks unless mutation is authorized",
    ]


def _workflow_expected(workflow: str) -> str:
    workflow_text = workflow.strip() or "the requested workflow"
    return f"{workflow_text} is reachable, observable, and follows the stated business flow."


def _rule_steps(rule: str) -> list[str]:
    rule_text = rule.strip() or "the requested business rule"
    return [
        f"Locate the feature related to {rule_text}",
        f"Verify the user-visible enforcement of {rule_text}",
        "Record whether the application blocks or warns as expected",
    ]


def _rule_expected(rule: str) -> str:
    rule_text = rule.strip() or "the requested business rule"
    return f"{rule_text} is enforced and observable to the user."


def create_test_plan(request: RunRequest, pages: list[PageSnapshot] | None = None) -> list[TestCase]:
    tests = [
        TestCase("NAV-001", "Discover and validate navigation", "functional", "high", ["Open each discovered same-origin page", "Record response and title"], "Navigation pages load without client or server errors."),
        TestCase("A11Y-001", "Audit baseline accessibility", "accessibility", "medium", ["Inspect semantic elements and interactive controls"], "Images, inputs, document language, and page landmarks meet baseline requirements."),
        TestCase("PERF-001", "Measure browser performance", "performance", "medium", ["Load each discovered page", "Collect browser timing metrics"], "Core pages meet configured performance expectations."),
        TestCase("VIS-001", "Capture visual evidence", "visual", "medium", ["Capture each discovered page"], "Pages render without obvious browser-level failures."),
    ]
    # Add concrete functional test cases
    try:
        functional_tests = FunctionalPlanner(request, pages).plan()
        tests.extend(functional_tests)
    except Exception:
        pass
    if request.credentials and request.credentials.username and request.credentials.password:
        tests.extend([
            TestCase("AUTH-001", "Valid Login", "security", "critical", ["Open login page", "Enter valid credentials", "Submit"], "Login succeeds and redirects to protected area."),
            TestCase("AUTH-002", "Invalid Username", "security", "high", ["Open login page", "Enter invalid username", "Submit"], "Login fails with clear error message."),
            TestCase("AUTH-003", "Invalid Password", "security", "high", ["Open login page", "Enter invalid password", "Submit"], "Login fails with clear error message."),
            TestCase("AUTH-004", "Empty Credentials", "security", "high", ["Open login page", "Submit empty credentials"], "Login is prevented and form validation triggers."),
            TestCase("AUTH-005", "Protected Resource", "security", "high", ["Attempt to access protected page without session"], "Access is denied and redirects to login."),
            TestCase("SESSION-001", "Session Cookie Security", "security", "medium", ["Inspect authentication cookies"], "Session cookies use Secure, HttpOnly, and SameSite attributes."),
            TestCase("SESSION-002", "Logout Invalidation", "security", "critical", ["Login", "Logout", "Attempt to use old session via back/refresh/direct navigation"], "Session is completely invalidated."),
            TestCase("SESSION-003", "Session Timeout", "security", "high", ["Login", "Wait for session timeout", "Verify session ends"], "Session ends after inactivity."),
            TestCase("SESSION-004", "Protected Resource After Expiration", "security", "high", ["Wait for session timeout", "Attempt to access protected resource"], "Access is denied after timeout."),
        ])
    for index, workflow in enumerate(request.expected_workflows, start=1):
        tests.append(TestCase(
            f"FLOW-{index:03}",
            f"Validate workflow: {workflow}",
            "workflow",
            "high",
            _workflow_steps(workflow, request),
            _workflow_expected(workflow),
            destructive=not request.allow_mutations,
        ))
    for index, rule in enumerate(request.business_rules, start=1):
        tests.append(TestCase(
            f"RULE-{index:03}",
            f"Verify business rule: {rule}",
            "business-rule",
            "high",
            _rule_steps(rule),
            _rule_expected(rule),
            destructive=not request.allow_mutations,
        ))
    if request.security_authorized:
        tests.append(TestCase("SEC-001", "Authentication Rate Limiting", "security", "high", ["Attempt multiple failed logins"], "Application enforces rate limiting on authentication endpoints."))
        tests.append(TestCase("SEC-002", "CSRF Protection", "security", "high", ["Inspect forms for CSRF tokens", "Test active mutation with missing/invalid tokens"], "State-changing forms require valid CSRF tokens."))
        tests.append(TestCase("SEC-003", "XSS Detection", "security", "high", ["Identify text inputs", "Analyze reflection behavior", "Check for unescaped marker payloads in response and DOM"], "User input is properly sanitized and encoded before reflection in HTML output."))
        tests.append(TestCase("SEC-004", "SQL Injection Detection", "security", "high", ["Identify text inputs", "Analyze response for database error signatures", "Assess confidence based on error patterns"], "Database queries use parameterized statements; no SQL syntax errors are exposed to users."))
        tests.append(TestCase("SEC-005", "Security Headers Audit", "security", "medium", ["Inspect response headers for CSP, HSTS, X-Content-Type-Options, Referrer-Policy, Permissions-Policy, X-Frame-Options", "Check cache-control for authenticated pages"], "All recommended security headers are present and correctly configured."))
        tests.append(TestCase("SEC-006", "Sensitive Data Exposure", "security", "high", ["Scan URLs for JWTs, session IDs, API keys", "Inspect DOM for passwords and credentials", "Check response headers for sensitive data leaks"], "Sensitive data is not exposed in URLs, DOM, or response headers."))
    if request.security_authorized and len(request.role_accounts) >= 2:
        role_names = ", ".join(a.role for a in request.role_accounts[:5])
        tests.extend([
            TestCase(
                "AUTHZ-001", "Role Authorization Comparison", "authorization", "critical",
                [f"Authenticate as each role ({role_names})", "Discover accessible pages per role", "Compare privileges across roles"],
                "Each role has appropriate access limited to its authorization scope.",
            ),
            TestCase(
                "AUTHZ-002", "Direct Privileged Route Access", "authorization", "critical",
                ["Login as privileged role", "Identify protected routes", "Logout", "Login as lower-privileged role", "Navigate directly to privileged URL", "Record status, redirect, and authorization response"],
                "Lower-privileged roles are denied access to privileged routes via 401, 403, redirect, or application denial.",
            ),
            TestCase(
                "AUTHZ-003", "Privileged Function Access", "authorization", "high",
                ["Login as lower-privileged role", "Navigate to shared pages", "Check for visible admin/privileged UI elements", "Attempt privileged actions"],
                "Privileged UI controls and actions are hidden from and inaccessible to lower-privileged roles.",
            ),
            TestCase(
                "AUTHZ-004", "API Authorization", "authorization", "critical",
                ["Test unauthenticated API access", "Test invalid authentication", "Test valid authentication per role", "Test lower-privileged role accessing privileged endpoints"],
                "API endpoints enforce authentication and role-based authorization.",
            ),
        ])
    return configured_reasoner(request).plan(request, tests)


# Alias so agent.py works with either name
def generate_test_cases(pages, request: RunRequest) -> list[TestCase]:
    """Alias for create_test_plan; pages argument is accepted but not used."""
    return create_test_plan(request)
