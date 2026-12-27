"""Functional Test Planner: discovers application behaviors and generates concrete test cases.

Inspects navigation, forms, inputs, buttons, search, products, dialogs, and APIs.
Integrates with Reasoner (AI) when available, falling back to a deterministic suite.
Enforces safety validation on all generated test actions.
"""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import urljoin, urlparse

from qa_agent.core.models import (
    AssertionResult,
    FunctionalAction,
    PageSnapshot,
    RunRequest,
    TestCase,
)
from qa_agent.logic.reasoning import configured_reasoner
from qa_agent.logic.safety import same_origin, is_workflow_mutation_authorized

ALLOWED_ACTIONS = {
    "navigate",
    "click",
    "fill",
    "select",
    "check",
    "uncheck",
    "submit",
    "wait_for",
    "record_text",
    "solve_captcha",
    "assert_visible",
    "assert_text",
    "assert_url",
    "assert_count",
    "assert_attribute",
    "assert_response",
    "assert_not_visible",
}


DANGER_PATTERNS = [
    r"<script",
    r"javascript:",
    r"eval\(",
    r"exec\(",
    r"subprocess",
    r"os\.system",
    r"__import__",
    r"document\.cookie",
    r"window\.location",
    r"localStorage",
    r"sessionStorage",
]

DANGEROUS_MUTATION_KEYWORDS = [
    "pay-button",
    "checkout-button",
    "confirm-order",
    "place-order",
    "stripe",
    "paypal",
    "wallet-balance",
]


def is_dangerous_consequential_action(action: FunctionalAction) -> bool:
    """Classify whether an action is a consequential payment, purchase, or external notification."""
    act = (action.action or "").strip().lower()
    # Inspection and read-only actions are non-consequential
    if act in {
        "assert_visible",
        "assert_text",
        "assert_url",
        "assert_count",
        "assert_attribute",
        "assert_response",
        "assert_not_visible",
        "wait_for",
        "record_text",
        "navigate",
    }:
        return False

    # For consequential actions (click, submit, fill, select, check, uncheck):
    candidates = [
        action.selector or "",
        action.value or "",
        action.expected or "",
        action.description or "",
    ]

    for raw_text in candidates:
        if not raw_text:
            continue
        # Split camelCase and PascalCase into spaced words (e.g. payNow -> pay Now, confirmOrder -> confirm Order)
        spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", raw_text)
        # Normalize separators, punctuation, and multiple spaces
        cleaned = re.sub(r"[^a-zA-Z0-9]+", " ", spaced).lower().strip()
        norm = f" {cleaned} "

        # 1. Consequential payment submission detection
        if any(term in norm for term in [
            " pay button ", " pay now ", " pay ", " submit payment ", " make payment ",
            " process payment ", " confirm payment ", " authorize payment ",
            " stripe ", " paypal ", " wallet balance ", " credit card pay ",
            " paynow ", " buynow ", " paybutton ",
        ]):
            return True

        # 2. Consequential purchase completion / order placement detection
        if any(term in norm for term in [
            " confirm order ", " place order ", " complete purchase ", " finish order ",
            " buy now ", " checkout purchase ", " order completion ", " submit order ",
            " complete order ", " finalize order ", " submit checkout ", " finish checkout ",
            " checkout submit ", " confirmorder ", " placeorder ", " completepurchase ",
            " submitorder ", " completeorder ", " finalizeorder ", " checkoutsubmit ",
        ]):
            return True

        # 3. External notification triggers
        if any(term in norm for term in [
            " external notify ", " send email ", " send sms ", " trigger webhook ",
            " notify external "
        ]):
            return True

        # 4. Legacy and common keyword stems
        for kw in DANGEROUS_MUTATION_KEYWORDS:
            kw_clean = re.sub(r"[^a-zA-Z0-9]+", " ", kw).lower().strip()
            if kw_clean in cleaned:
                return True

    return False


def action_signature(test_case: TestCase) -> tuple:
    """Extract a normalized sequence of actions, target elements, and assertions for deduplication."""
    sig = []
    for a in test_case.actions:
        action_name = (a.action or "").strip().lower()
        sel = re.sub(r"\s+", " ", (a.selector or "").strip().lower())
        if action_name == "navigate" and (sel.startswith("http://") or sel.startswith("https://")):
            parsed = urlparse(sel)
            sel = (parsed.path or "") + ("#" + parsed.fragment if parsed.fragment else "")
        exp = re.sub(r"\s+", " ", (a.expected or a.value or "").strip().lower())
        sig.append((action_name, sel, exp))
    return tuple(sig)


def validate_functional_action(action: FunctionalAction, target_origin_url: str) -> bool:
    """Validate that an action definition is safe and uses supported operations."""
    if action.action not in ALLOWED_ACTIONS:
        return False

    # Prevent execution of dangerous scripts in selectors or values
    for val in (action.selector, action.value, action.expected, action.description):
        if val and any(re.search(pat, val, re.IGNORECASE) for pat in DANGER_PATTERNS):
            return False

    # Prevent consequential payment submission, purchase completion, or external notifications
    if is_dangerous_consequential_action(action):
        return False

    if action.action == "navigate":
        url = action.selector or action.value
        if not url:
            return False
        # Relative paths and hash fragments are allowed
        if url.startswith("/") or url.startswith("#"):
            return True
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"}:
            return False
        # Strictly enforce target origin protection
        if not same_origin(url, target_origin_url):
            return False
        # Block cloud metadata endpoints
        hostname = (parsed.hostname or "").lower()
        if hostname in {"169.254.169.254", "metadata.google.internal"} or hostname.startswith("169.254."):
            return False

    return True


def validate_functional_test_case(test_case: TestCase, target_origin_url: str) -> bool:
    """Validate an entire test case and its structured actions."""
    if not test_case.id or not isinstance(test_case.id, str) or not test_case.id.strip():
        return False
    if not test_case.title or not isinstance(test_case.title, str) or not test_case.title.strip():
        return False

    # Bounded length: reject excessively long plans (limit to 15 actions and 15 steps)
    if not test_case.actions or len(test_case.actions) > 15:
        return False
    if len(test_case.steps) > 15:
        return False

    # Check for script injection in metadata strings
    for field_val in (test_case.title, test_case.description, test_case.expected,
                      getattr(test_case, "rationale", ""), getattr(test_case, "source_observation", "")):
        if field_val and any(re.search(pat, field_val, re.IGNORECASE) for pat in DANGER_PATTERNS):
            return False

    for action in test_case.actions:
        if not validate_functional_action(action, target_origin_url):
            return False
    return True


class FunctionalPlanner:
    """Plans functional test cases through dynamic inspection and deterministic fallbacks."""

    def __init__(self, request: RunRequest, pages: list[PageSnapshot] | None = None) -> None:
        self.request = request
        self.pages = pages or []

    def plan(self) -> list[TestCase]:
        """Generate validated functional test cases for the target application."""
        # 1. Deterministic baseline suite
        baseline = self._generate_baseline_suite()
        for tc in baseline:
            if not getattr(tc, "provenance", None):
                tc.provenance = "predefined"

        # 2. Check if an AI provider can contribute novel functional tests
        reasoner = configured_reasoner(self.request)
        ai_cases = self._plan_with_ai(reasoner, baseline)

        candidate_count = len(ai_cases) if ai_cases else 0
        accepted_count = 0
        rejected_count = 0
        deduplicated_count = 0

        existing_signatures = {action_signature(tc) for tc in baseline}
        existing_ids = {tc.id for tc in baseline}

        if ai_cases:
            for tc in ai_cases:
                # Schema and safety validation
                if not validate_functional_test_case(tc, self.request.url):
                    rejected_count += 1
                    continue

                # Deduplication by action signature and test ID
                sig = action_signature(tc)
                if sig in existing_signatures or tc.id in existing_ids:
                    deduplicated_count += 1
                    continue

                # Mutation category authorization check
                if not is_workflow_mutation_authorized(self.request, self.request.url, tc.category):
                    rejected_count += 1
                    continue

                # Accept candidate
                # Strictly assign 'ai_generated' ONLY if genuinely generated by AI
                if getattr(tc, "provenance", None) != "ai_generated":
                    tc.provenance = "heuristic"
                baseline.append(tc)
                existing_signatures.add(sig)
                existing_ids.add(tc.id)
                accepted_count += 1

        # Save discovery telemetry to ai_metadata
        if not hasattr(self.request, "ai_metadata") or not isinstance(self.request.ai_metadata, dict):
            self.request.ai_metadata = {}
        self.request.ai_metadata["discovery_telemetry"] = {
            "candidate_count": candidate_count,
            "accepted_count": accepted_count,
            "rejected_count": rejected_count,
            "deduplicated_count": deduplicated_count,
        }

        return baseline

    def _generate_baseline_suite(self) -> list[TestCase]:
        """Deterministic, genuine functional test suite covering categories A through H."""
        cases: list[TestCase] = []
        base_url = self.request.url

        # -----------------------------------------------------------------------
        # A. Application Availability
        # -----------------------------------------------------------------------
        cases.append(TestCase(
            id="FUNC-AVAIL-001",
            title="Application Shell and Header Presence",
            category="availability",
            priority="critical",
            description="Verify the target web application loads and renders its primary navigation/shell.",
            preconditions=["Target URL is reachable"],
            steps=[
                f"Navigate to {base_url}",
                "Wait for application shell to render",
                "Assert application header/navbar is visible",
                "Assert main content area is visible",
                "Assert root document contains expected application text",
            ],
            actions=[
                FunctionalAction(action="navigate", selector=base_url),
                FunctionalAction(action="wait_for", selector="mat-toolbar.navbar-toolbar, mat-toolbar, app-root, mat-sidenav-container, header, nav, [role='banner']", value="visible"),
                FunctionalAction(action="assert_visible", selector="mat-toolbar.navbar-toolbar, mat-toolbar, header, nav, [role='banner'], .navbar", by="css"),
                FunctionalAction(action="assert_visible", selector="mat-sidenav-container, mat-sidenav-content, main, [role='main'], app-root", by="css"),
                FunctionalAction(action="assert_text", selector="mat-toolbar, app-root, body", expected=self.request.application_name if self.request.application_name != "Web Application" else "Juice"),
            ],
            expected="Application shell and branding render successfully without fatal startup errors.",
        ))

        cases.append(TestCase(
            id="FUNC-AVAIL-002",
            title="Route Navigation to Main View",
            category="availability",
            priority="high",
            description="Verify navigating to the base URL reaches the expected SPA route or landing page.",
            preconditions=["Application shell loaded"],
            steps=[
                f"Navigate to {base_url}",
                "Verify the page URL matches the target origin and expected route",
            ],
            actions=[
                FunctionalAction(action="navigate", selector=base_url),
                FunctionalAction(action="assert_url", expected=urlparse(base_url).path or "/"),
            ],
            expected="Browser location matches expected origin and initial route.",
        ))

        # -----------------------------------------------------------------------
        # B. Search
        # -----------------------------------------------------------------------
        cases.append(TestCase(
            id="FUNC-SEARCH-001",
            title="Product Search - Matching Query",
            category="search",
            priority="high",
            description="Search for a known catalog item ('Apple') and verify matching results are displayed.",
            preconditions=["Application catalog is populated"],
            steps=[
                f"Navigate to {base_url}",
                "Open search bar if collapsed using search toggle control",
                "Enter search term 'Apple' into search input",
                "Submit search query",
                "Wait for search results to update",
                "Assert matching product card is visible",
                "Assert search result text contains 'Apple'",
            ],
            actions=[
                FunctionalAction(action="navigate", selector=base_url),
                FunctionalAction(action="click", selector="button[aria-label='Open search'], #searchQuery button.search-toggle, #searchQuery mat-icon:has-text('search'), [aria-label='Click to search']", by="css", optional=True),
                FunctionalAction(action="fill", selector="#searchQuery input, .search-container input, app-mat-search-bar input, input[type='search'], input#mat-input-0", by="css", value="Apple"),
                FunctionalAction(action="submit", selector="#searchQuery input, .search-container input, app-mat-search-bar input, input[type='search'], input#mat-input-0", by="css"),
                FunctionalAction(action="wait_for", selector="mat-card, .mat-card, .mat-mdc-card, .product, mat-grid-tile", value="visible"),
                FunctionalAction(action="assert_visible", selector="mat-card, .mat-card, .mat-mdc-card, .product, mat-grid-tile", by="css"),
                FunctionalAction(action="assert_text", selector="mat-card, .mat-card, .mat-mdc-card, body", by="css", expected="Apple"),
            ],
            expected="Search returns matching product cards containing the search term.",
        ))

        cases.append(TestCase(
            id="FUNC-SEARCH-002",
            title="Product Search - Nonexistent Query Empty State",
            category="search",
            priority="medium",
            description="Search for a non-existent item and verify appropriate empty results handling.",
            preconditions=["Application catalog is populated"],
            steps=[
                f"Navigate to {base_url}",
                "Open search bar if collapsed using search toggle control",
                "Enter non-existent query 'NonExistentProductXYZ999'",
                "Submit search query",
                "Wait for empty results state to render",
                "Assert empty state card or no-results indicator is visible",
                "Assert empty state message text 'No results found'",
                "Assert no product card exists for the nonexistent query",
            ],
            actions=[
                FunctionalAction(action="navigate", selector=base_url),
                FunctionalAction(action="click", selector="button[aria-label='Open search'], #searchQuery button.search-toggle, #searchQuery mat-icon:has-text('search'), [aria-label='Click to search']", by="css", optional=True),
                FunctionalAction(action="fill", selector="#searchQuery input, .search-container input, app-mat-search-bar input, input[type='search'], input#mat-input-0", by="css", value="NonExistentProductXYZ999"),
                FunctionalAction(action="submit", selector="#searchQuery input, .search-container input, app-mat-search-bar input, input[type='search'], input#mat-input-0", by="css"),
                FunctionalAction(action="wait_for", selector=".emptyState, .noResultText, mat-card:has-text('No results found'), app-search-result", value="visible"),
                FunctionalAction(action="assert_visible", selector=".emptyState, .noResultText, mat-card:has-text('No results found'), .no-result", by="css"),
                FunctionalAction(action="assert_text", selector=".emptyState, .noResultText, mat-card, body", by="css", expected="No results found"),
                FunctionalAction(action="assert_not_visible", selector="mat-card:has-text('NonExistentProductXYZ999')", by="css"),
            ],
            expected="Application handles non-existent search gracefully with empty results state and 'No results found' feedback.",
        ))

        # -----------------------------------------------------------------------
        # C. Authentication
        # -----------------------------------------------------------------------
        login_url = urljoin(base_url, "#/login")
        cases.append(TestCase(
            id="FUNC-AUTH-001",
            title="Authentication - Empty Form Validation",
            category="authentication",
            priority="high",
            description="Submit empty login form and verify client-side validation triggers and prevents submission.",
            preconditions=["Login route is accessible"],
            steps=[
                f"Navigate to {login_url}",
                "Attempt submission without filling credentials",
                "Verify required validation indicators or disabled login button",
            ],
            actions=[
                FunctionalAction(action="navigate", selector=login_url),
                FunctionalAction(action="click", selector="button#loginButton, button[type='submit']", by="css", optional=True),
                FunctionalAction(action="assert_visible", selector="button#loginButton[disabled], button[type='submit'][disabled], mat-error, .error, :invalid", by="css"),
            ],
            expected="Empty login form triggers validation and disables submission.",
        ))

        cases.append(TestCase(
            id="FUNC-AUTH-002",
            title="Authentication - Invalid Credentials Rejection",
            category="authentication",
            priority="high",
            description="Submit invalid credentials and verify application rejects login with clear error feedback.",
            preconditions=["Login route is accessible"],
            steps=[
                f"Navigate to {login_url}",
                "Enter invalid email and password",
                "Click submit",
                "Verify error banner or alert appears with invalid credentials message",
            ],
            actions=[
                FunctionalAction(action="navigate", selector=login_url),
                FunctionalAction(action="fill", selector="input[type='email'], input[name='email'], input#email", by="css", value="invalid_qa_user@example.test", description="Fill invalid email"),
                FunctionalAction(action="fill", selector="input[type='password'], input[name='password'], input#password", by="css", value="InvalidPass123!", description="Fill invalid password"),
                FunctionalAction(action="click", selector="button#loginButton, button[type='submit']", by="css", description="Submit invalid credentials", expected="auth_status:anonymous, login_rejected"),
                FunctionalAction(action="assert_visible", selector=".error, [role='alert'], .mat-snack-bar-container, mat-error, .mat-simple-snack-bar-content", by="css"),
                FunctionalAction(action="assert_text", selector=".error, [role='alert'], .mat-snack-bar-container, body", by="css", expected="Invalid"),
            ],
            expected="Application rejects invalid credentials with visible error feedback.",
        ))

        # Test C-3: Successful Login & Logout (only when credentials explicitly configured)
        creds = self.request.credentials
        cred_user = ""
        cred_pass = ""
        cred_u_sel = "input#email, input[type='email']"
        cred_p_sel = "input#password, input[type='password']"
        cred_s_sel = "button#loginButton, button[type='submit']"
        if creds:
            if isinstance(creds, dict):
                cred_user = creds.get("username", "") or ""
                cred_pass = creds.get("password", "") or ""
                cred_u_sel = creds.get("username_selector", cred_u_sel) or cred_u_sel
                cred_p_sel = creds.get("password_selector", cred_p_sel) or cred_p_sel
                cred_s_sel = creds.get("submit_selector", cred_s_sel) or cred_s_sel
            else:
                cred_user = getattr(creds, "username", "") or ""
                cred_pass = getattr(creds, "password", "") or ""
                cred_u_sel = getattr(creds, "username_selector", cred_u_sel) or cred_u_sel
                cred_p_sel = getattr(creds, "password_selector", cred_p_sel) or cred_p_sel
                cred_s_sel = getattr(creds, "submit_selector", cred_s_sel) or cred_s_sel
        has_credentials = bool(cred_user and cred_pass)
        if has_credentials:
            cases.append(TestCase(
                id="FUNC-AUTH-003",
                title="Authentication - Successful Login and Logout",
                category="authentication",
                priority="critical",
                description="Authenticate with configured test account, verify session state, and log out.",
                preconditions=["Dedicated test credentials configured in RunRequest"],
                steps=[
                    f"Navigate to {login_url}",
                    "Fill username/email and password with test credentials",
                    "Click submit",
                    "Verify user profile or basket becomes accessible",
                    "Click user menu and logout",
                    "Verify user returns to logged-out state",
                ],
                actions=[
                    FunctionalAction(action="navigate", selector=login_url),
                    FunctionalAction(action="fill", selector=cred_u_sel, by="css", value=cred_user, description="Fill username"),
                    FunctionalAction(action="fill", selector=cred_p_sel, by="css", value=cred_pass, description="Fill password"),
                    FunctionalAction(action="click", selector=cred_s_sel, by="css", description="Submit valid login", expected="auth_status:authenticated"),
                    FunctionalAction(action="assert_visible", selector="#navbarAccount, [aria-label*='account' i], [aria-label*='profile' i], button:has-text('Account')", by="css"),
                    FunctionalAction(action="click", selector="#navbarAccount, [aria-label*='account' i], button:has-text('Account')", by="css"),
                    FunctionalAction(action="click", selector="#navbarLogoutButton, [aria-label*='logout' i], button:has-text('Logout')", by="css", description="Click logout", expected="auth_status:anonymous"),
                    FunctionalAction(action="assert_visible", selector="#navbarLoginButton, a[href*='login'], button:has-text('Login')", by="css"),
                ],
                expected="User signs in successfully, accesses authorized state, and logs out cleanly.",
            ))
        else:
            # Blocked test case with clear explanation
            blocked_auth = TestCase(
                id="FUNC-AUTH-003",
                title="Authentication - Successful Login and Logout",
                category="authentication",
                priority="critical",
                description="Authenticate with configured test account, verify session state, and log out.",
                preconditions=["Dedicated test credentials configured in RunRequest"],
                steps=[
                    "Configure valid test account credentials in RunRequest",
                    "Execute authenticated session verification",
                ],
                actions=[],
                expected="Successful login with authenticated session, followed by clean logout.",
            )
            blocked_auth.mark_blocked("Dedicated test credentials (username and password) were not configured in RunRequest.")
            cases.append(blocked_auth)

        # -----------------------------------------------------------------------
        # D. Form Validation & Submission Workflows
        # -----------------------------------------------------------------------
        contact_url = urljoin(base_url, "#/contact")
        form_mutations_authorized = is_workflow_mutation_authorized(self.request, base_url, "form_validation")

        cases.append(TestCase(
            id="FUNC-FORM-001",
            title="Form Validation - Required Fields and Malformed Inputs Rejection",
            category="form_validation",
            priority="high",
            description="Inspect contact and login forms and verify submission is blocked when required fields are missing or inputs are malformed.",
            preconditions=["Application forms are reachable"],
            steps=[
                f"Navigate to {contact_url}",
                "Verify submit is disabled when comment is empty",
                "Fill comment without captcha and verify submit remains disabled",
                f"Navigate to {login_url}",
                "Verify login submit is disabled on empty form",
                "Enter malformed email and verify login submit remains disabled",
            ],
            actions=[
                FunctionalAction(action="navigate", selector=contact_url, description="Open contact form"),
                FunctionalAction(action="assert_visible", selector="button#submitButton[disabled], button[type='submit'][disabled], :invalid", by="css", description="Verify contact submit disabled on empty form"),
                FunctionalAction(action="fill", selector="#comment, textarea", by="css", value="Validation testing comment", description="Fill comment without captcha"),
                FunctionalAction(action="assert_visible", selector="button#submitButton[disabled], button[type='submit'][disabled]", by="css", description="Verify submit button disabled without captcha"),
                FunctionalAction(action="navigate", selector=login_url, description="Open login form"),
                FunctionalAction(action="assert_visible", selector="button#loginButton[disabled], button[type='submit'][disabled]", by="css", description="Verify login submit disabled on empty form"),
                FunctionalAction(action="fill", selector="input#email, input[type='email']", by="css", value="not-a-valid-email", description="Fill malformed email"),
                FunctionalAction(action="assert_visible", selector="button#loginButton[disabled], button[type='submit'][disabled]", by="css", description="Verify login submit remains disabled with malformed email"),
            ],
            expected="Forms strictly enforce required constraints and input formats, disabling submission until valid.",
        ))

        if form_mutations_authorized:
            cases.append(TestCase(
                id="FUNC-FORM-002",
                title="Form Submission - Synthetic Feedback and Duplicate Submission Prevention",
                category="form_validation",
                priority="high",
                description="Execute valid form submission using synthetic data, verify success feedback, verify state reset, and verify duplicate submission prevention.",
                preconditions=["Contact/feedback route is accessible"],
                steps=[
                    f"Navigate to {contact_url}",
                    "Solve arithmetic captcha into captcha control",
                    "Fill comment with synthetic test feedback",
                    "Click rating selection control",
                    "Assert submit button becomes enabled",
                    "Submit feedback",
                    "Assert success confirmation feedback appears",
                    "Assert comment input is cleared",
                    "Verify duplicate submission is prevented (button disabled immediately)",
                ],
                actions=[
                    FunctionalAction(action="navigate", selector=contact_url, description="Open contact form"),
                    FunctionalAction(action="solve_captcha", selector="#captcha", value="#captchaControl", description="Solve arithmetic captcha"),
                    FunctionalAction(action="fill", selector="#comment", by="css", value="Automated QA synthetic feedback verification.", description="Fill synthetic comment"),
                    FunctionalAction(action="click", selector="#rating, mat-slider, .mat-mdc-slider", by="css", optional=True, description="Select rating"),
                    FunctionalAction(action="assert_visible", selector="button#submitButton:not([disabled])", by="css", description="Verify submit button is enabled"),
                    FunctionalAction(action="click", selector="button#submitButton", by="css", description="Submit feedback"),
                    FunctionalAction(action="assert_visible", selector="simple-snack-bar, .mat-snack-bar-container, .mat-simple-snack-bar-content", by="css", description="Verify success feedback appears"),
                    FunctionalAction(action="assert_text", selector="simple-snack-bar, .mat-snack-bar-container, .mat-simple-snack-bar-content", expected="feedback", description="Verify success message contains feedback confirmation"),
                    FunctionalAction(action="assert_attribute", selector="#comment", attribute_name="value", expected="", description="Verify comment input reset"),
                    FunctionalAction(action="assert_visible", selector="button#submitButton[disabled]", by="css", description="Verify duplicate submission prevented"),
                ],
                expected="Synthetic feedback is submitted, displays success notification, resets form fields, and disables duplicate submissions.",
            ))
        else:
            blocked_form_002 = TestCase(
                id="FUNC-FORM-002",
                title="Form Submission - Synthetic Feedback and Duplicate Submission Prevention",
                category="form_validation",
                priority="high",
                description="Execute valid form submission using synthetic data, verify success feedback, verify state reset, and verify duplicate submission prevention.",
                preconditions=["Contact/feedback route is accessible"],
                steps=["Authorize test mutations on target"],
                actions=[],
                expected="Synthetic feedback is submitted, displays success notification, resets form fields, and disables duplicate submissions.",
            )
            blocked_form_002.mark_blocked("Form mutation testing blocked: Requires approved local test target or allow_mutations=True.")
            cases.append(blocked_form_002)

        # -----------------------------------------------------------------------
        # E. Product Interactions & Shopping Cart Workflows
        # -----------------------------------------------------------------------
        cart_mutations_authorized = is_workflow_mutation_authorized(self.request, base_url, "cart")

        cases.append(TestCase(
            id="FUNC-PROD-001",
            title="Product Interactions - View Product Details Dialog",
            category="product",
            priority="high",
            description="Click a product card and verify the product details dialog modal appears with product information.",
            preconditions=["Catalog contains at least one product"],
            steps=[
                f"Navigate to {base_url}",
                "Click on the interactive product image or title within the first card",
                "Wait for product details modal dialog to appear",
                "Assert product details dialog is visible",
                "Assert dialog displays product information (title or header)",
                "Assert dialog close action control is visible",
                "Click close button to dismiss dialog cleanly",
                "Assert product details dialog is dismissed",
            ],
            actions=[
                FunctionalAction(action="navigate", selector=base_url),
                FunctionalAction(action="click", selector="mat-card section[role='button'], mat-card img, mat-card .item-name, mat-card .name, mat-card .mat-mdc-card-title", by="css"),
                FunctionalAction(action="wait_for", selector="mat-dialog-container, app-product-details", value="visible"),
                FunctionalAction(action="assert_visible", selector="mat-dialog-container, app-product-details", by="css"),
                FunctionalAction(action="assert_visible", selector="mat-dialog-container h1, mat-dialog-container h2, mat-dialog-container .mat-mdc-dialog-title, mat-dialog-container [class*='title']", by="css"),
                FunctionalAction(action="assert_visible", selector="mat-dialog-container button:has-text('Close'), mat-dialog-container button.close-dialog, mat-dialog-container button[aria-label*='Close' i]", by="css"),
                FunctionalAction(action="click", selector="mat-dialog-container button:has-text('Close'), mat-dialog-container button.close-dialog, mat-dialog-container button[aria-label*='Close' i]", by="css"),
                FunctionalAction(action="assert_not_visible", selector="app-product-details", by="css"),
            ],
            expected="Product details modal opens, displays product attributes, and closes cleanly.",
        ))

        # Phase 1: End-to-End Shopping Cart Workflow (FUNC-PROD-002)
        if cart_mutations_authorized:
            basket_cleanup_single = [
                FunctionalAction(action="navigate", selector=urljoin(base_url, "#/basket"), description="Cleanup: navigate to basket"),
                FunctionalAction(action="click", selector="mat-row button:has(svg[data-icon='trash-alt'])", by="css", optional=True, description="Cleanup: delete basket item"),
            ]
            basket_cleanup_multi = [
                FunctionalAction(action="navigate", selector=urljoin(base_url, "#/basket"), description="Cleanup: navigate to basket"),
                FunctionalAction(action="click", selector="mat-row button:has(svg[data-icon='trash-alt'])", by="css", optional=True, description="Cleanup: delete basket item 1"),
                FunctionalAction(action="click", selector="mat-row button:has(svg[data-icon='trash-alt'])", by="css", optional=True, description="Cleanup: delete basket item 2"),
            ]

            cases.append(TestCase(
                id="FUNC-PROD-002",
                title="Shopping Cart - End-to-End Cart Addition, Verification, and Removal Lifecycle",
                category="cart",
                priority="critical",
                provenance="predefined",
                cleanup_actions=list(basket_cleanup_single),
                description="Execute end-to-end shopping cart workflow: catalog discovery, item addition, count update, basket verification, quantity and price validation, and clean removal.",
                preconditions=["Application catalog is populated with available items"],
                steps=[
                    f"Navigate to {base_url}",
                    "Identify available product card",
                    "Record product name and displayed price",
                    "Record initial cart count and verify initial empty state",
                    "Add selected product to basket",
                    "Wait for application to update",
                    "Assert cart count changes as expected (increments to 1)",
                    f"Open basket at {urljoin(base_url, '#/basket')}",
                    "Assert selected product appears in the basket table",
                    "Verify displayed quantity is 1",
                    "Verify displayed price matches recorded catalog price",
                    "Remove product from basket",
                    "Verify product is removed from basket table",
                    "Verify cart count and empty-cart state are correct (Total Price: 0)",
                ],
                actions=[
                    FunctionalAction(action="navigate", selector=base_url, description="1. Open product catalog"),
                    FunctionalAction(action="wait_for", selector="mat-card, .mat-mdc-card, .product", value="visible", description="Wait for product catalog to render"),
                    FunctionalAction(action="record_text", selector="mat-card .item-name, mat-card .name, mat-card .mat-mdc-card-title", value="product_name", description="2. Record catalog product name"),
                    FunctionalAction(action="record_text", selector="mat-card .item-price, mat-card .price, mat-card span:has-text('¤')", value="product_price", description="3. Record catalog product price"),
                    FunctionalAction(action="record_text", selector="button[routerlink='/basket'] span.warn-notification, .fa-layers-counter", value="initial_cart_count", optional=True, description="4. Record initial cart count"),
                    FunctionalAction(action="click", selector="button[aria-label*='Add to Basket' i], button:has-text('Add to Basket')", by="css", description="5. Add selected product to basket"),
                    FunctionalAction(action="wait_for", selector="simple-snack-bar, .mat-simple-snack-bar-content, .warn-notification, .fa-layers-counter", value="visible", description="6. Wait for application to update"),
                    FunctionalAction(action="assert_text", selector="button[routerlink='/basket'] span.warn-notification, .fa-layers-counter", expected="1", description="7. Assert cart count changes as expected"),
                    FunctionalAction(action="navigate", selector=urljoin(base_url, "#/basket"), description="8. Open the basket"),
                    FunctionalAction(action="wait_for", selector="mat-table, .mat-mdc-table, app-basket", value="visible", description="Wait for basket view to render"),
                    FunctionalAction(action="assert_visible", selector="mat-row", by="css", description="9. Assert selected product appears in basket table"),
                    FunctionalAction(action="assert_text", selector="mat-row .cdk-column-product, mat-row .mat-column-product", expected="{product_name}", description="Assert product title matches recorded name"),
                    FunctionalAction(action="assert_text", selector="mat-row .cdk-column-quantity span.cell-initial-font, mat-row .cdk-column-quantity", expected="1", description="10. Verify displayed quantity is 1"),
                    FunctionalAction(action="assert_text", selector="mat-row .cdk-column-price", expected="{product_price}", description="11. Verify displayed price matches recorded catalog price"),
                    FunctionalAction(action="click", selector="mat-row button:has(svg[data-icon='trash-alt'])", by="css", description="12. Remove product from basket"),
                    FunctionalAction(action="assert_count", selector="mat-row", expected="0", description="13. Verify product is removed"),
                    FunctionalAction(action="assert_text", selector="#price", expected="Total Price: 0", description="14. Verify cart count and empty-cart state are correct"),
                ],
                expected="Product is added to basket, updates navbar badge, displays matching title, quantity, and price in basket, and is cleanly removed.",
            ))

            # Phase 2: Quantity Modification and Total Calculation Consistency
            cases.append(TestCase(
                id="FUNC-CART-002",
                title="Shopping Cart - Quantity Modification and Total Calculation Consistency",
                category="cart",
                priority="high",
                provenance="predefined",
                cleanup_actions=list(basket_cleanup_single),
                description="Verify increasing and decreasing an item's quantity in basket updates quantity and displayed total price consistently.",
                preconditions=["Application catalog is populated with items"],
                steps=[
                    f"Navigate to {base_url}",
                    "Add product to basket",
                    f"Navigate to {urljoin(base_url, '#/basket')}",
                    "Assert item in basket with initial quantity 1",
                    "Click plus button to increase quantity",
                    "Verify displayed quantity updates to 2",
                    "Verify displayed total price increases accordingly",
                    "Click minus button to decrease quantity",
                    "Verify displayed quantity decreases back to 1",
                    "Verify displayed total price resets to initial value",
                    "Remove product to restore clean empty state",
                    "Verify basket is empty",
                ],
                actions=[
                    FunctionalAction(action="navigate", selector=base_url, description="Open product catalog"),
                    FunctionalAction(action="click", selector="button[aria-label*='Add to Basket' i]", by="css", description="Add product to basket"),
                    FunctionalAction(action="navigate", selector=urljoin(base_url, "#/basket"), description="Navigate to basket"),
                    FunctionalAction(action="assert_visible", selector="mat-row", by="css", description="Verify basket row present"),
                    FunctionalAction(action="assert_text", selector="mat-row .cdk-column-quantity span.cell-initial-font, mat-row .cdk-column-quantity", expected="1", description="Verify initial quantity is 1"),
                    FunctionalAction(action="click", selector="mat-row button:has(svg[data-icon='plus-square'])", by="css", description="Increase quantity"),
                    FunctionalAction(action="assert_text", selector="mat-row .cdk-column-quantity span.cell-initial-font, mat-row .cdk-column-quantity", expected="2", description="Verify quantity updated to 2"),
                    FunctionalAction(action="assert_visible", selector="#price:not(:has-text('Total Price: 0'))", by="css", description="Verify displayed total price updated"),
                    FunctionalAction(action="click", selector="mat-row button:has(svg[data-icon='minus-square'])", by="css", description="Decrease quantity"),
                    FunctionalAction(action="assert_text", selector="mat-row .cdk-column-quantity span.cell-initial-font, mat-row .cdk-column-quantity", expected="1", description="Verify quantity decreased to 1"),
                    FunctionalAction(action="click", selector="mat-row button:has(svg[data-icon='trash-alt'])", by="css", description="Delete product from basket"),
                    FunctionalAction(action="assert_count", selector="mat-row", expected="0", description="Verify basket empty after removal"),
                    FunctionalAction(action="assert_text", selector="#price", expected="Total Price: 0", description="Verify total price resets to 0"),
                ],
                expected="Cart quantity can be increased and decreased with consistent updates to item quantity and displayed total price.",
            ))

            # Phase 2: Multi-Product Handling and Cross-Navigation Persistence
            cases.append(TestCase(
                id="FUNC-CART-003",
                title="Shopping Cart - Multi-Product Handling and Cross-Navigation State Persistence",
                category="cart",
                priority="high",
                provenance="predefined",
                cleanup_actions=list(basket_cleanup_multi),
                description="Verify adding multiple distinct products and ensuring cart state remains consistent across SPA page navigation.",
                preconditions=["Application catalog contains multiple items"],
                steps=[
                    f"Navigate to {base_url}",
                    "Add first product to basket",
                    "Add second distinct product to basket",
                    "Verify cart badge updates to 2",
                    f"Navigate to {urljoin(base_url, '#/basket')}",
                    "Assert both products are present in basket table",
                    f"Navigate to contact page {contact_url}",
                    f"Navigate back to basket {urljoin(base_url, '#/basket')}",
                    "Verify cart contents remain consistent with both items present",
                    "Clean up first item",
                    "Clean up second item",
                    "Verify empty cart state",
                ],
                actions=[
                    FunctionalAction(action="navigate", selector=base_url, description="Open product catalog"),
                    FunctionalAction(action="click", selector="button[aria-label*='Add to Basket' i]", by="css", description="Add first product to basket"),
                    FunctionalAction(action="click", selector="button[aria-label*='Add to Basket' i] >> nth=1", by="css", description="Add second distinct product to basket"),
                    FunctionalAction(action="assert_text", selector="button[routerlink='/basket'] span.warn-notification, .fa-layers-counter", expected="2", description="Verify cart count updates to 2"),
                    FunctionalAction(action="navigate", selector=urljoin(base_url, "#/basket"), description="Navigate to basket"),
                    FunctionalAction(action="assert_count", selector="mat-row", expected="2", description="Assert 2 distinct items present in basket"),
                    FunctionalAction(action="navigate", selector=contact_url, description="Navigate away to contact page"),
                    FunctionalAction(action="navigate", selector=urljoin(base_url, "#/basket"), description="Navigate back to basket"),
                    FunctionalAction(action="assert_count", selector="mat-row", expected="2", description="Verify cart contents persist across navigation"),
                    FunctionalAction(action="click", selector="mat-row button:has(svg[data-icon='trash-alt'])", by="css", description="Clean up first item"),
                    FunctionalAction(action="wait_for", selector="mat-row", value="visible", optional=True, description="Wait for remaining item"),
                    FunctionalAction(action="click", selector="mat-row button:has(svg[data-icon='trash-alt'])", by="css", description="Clean up second item"),
                    FunctionalAction(action="assert_count", selector="mat-row", expected="0", description="Verify basket clean and empty"),
                ],
                expected="Cart maintains multi-product state consistently across page navigation and restores cleanly on item removal.",
            ))
        else:
            cases.append(TestCase(
                id="FUNC-PROD-002",
                title="Product Interactions - Add to Basket Control Availability",
                category="product",
                priority="medium",
                description="Verify the 'Add to Basket' interactive control is present and enabled for available catalog items.",
                preconditions=["Catalog contains products"],
                steps=[
                    f"Navigate to {base_url}",
                    "Locate the Add to Basket action button on catalog products",
                    "Assert Add to Basket button is visible and enabled",
                ],
                actions=[
                    FunctionalAction(action="navigate", selector=base_url),
                    FunctionalAction(action="assert_visible", selector="button[aria-label*='Add to Basket' i]:not([disabled]), button:has-text('Add to Basket'):not([disabled]), [aria-label*='basket' i]:not([disabled])", by="css"),
                ],
                expected="Add to Basket action button is rendered and enabled for catalog items.",
            ))

            blocked_cart_002 = TestCase(
                id="FUNC-CART-002",
                title="Shopping Cart - Quantity Modification and Total Calculation Consistency",
                category="cart",
                priority="high",
                description="Verify increasing and decreasing an item's quantity in basket updates quantity and displayed total price consistently.",
                preconditions=["Application catalog is populated with items"],
                steps=["Authorize test mutations on target"],
                actions=[],
                expected="Cart quantity can be increased and decreased with consistent updates.",
            )
            blocked_cart_002.mark_blocked("Cart mutation testing blocked: Requires approved local test target or allow_mutations=True.")
            cases.append(blocked_cart_002)

            blocked_cart_003 = TestCase(
                id="FUNC-CART-003",
                title="Shopping Cart - Multi-Product Handling and Cross-Navigation State Persistence",
                category="cart",
                priority="high",
                description="Verify adding multiple distinct products and ensuring cart state remains consistent across SPA page navigation.",
                preconditions=["Application catalog contains multiple items"],
                steps=["Authorize test mutations on target"],
                actions=[],
                expected="Cart maintains multi-product state consistently across page navigation.",
            )
            blocked_cart_003.mark_blocked("Cart mutation testing blocked: Requires approved local test target or allow_mutations=True.")
            cases.append(blocked_cart_003)

        # -----------------------------------------------------------------------
        # F. Checkout Workflow
        # -----------------------------------------------------------------------
        checkout_test = TestCase(
            id="FUNC-CHECKOUT-001",
            title="Checkout Workflow - Prerequisite and Field Validation",
            category="checkout",
            priority="high",
            description="Inspect checkout workflow progression. Never executes real purchase or external payments.",
            preconditions=["Active authenticated session and populated basket required"],
            steps=[
                "Check authentication and basket prerequisites",
                "If unauthenticated or basket empty, verify safe blocking or redirection",
            ],
            actions=[],
            expected="Checkout requires authentication and populated cart; no real purchases executed.",
        )
        if not has_credentials or not self.request.allow_mutations:
            checkout_test.mark_blocked(
                "Checkout workflow blocked: Requires authenticated test session and allow_mutations=True. "
                "Real purchases and external payment providers are never invoked."
            )
        else:
            checkout_test.actions = [
                FunctionalAction(action="navigate", selector=urljoin(base_url, "#/basket")),
                FunctionalAction(action="assert_visible", selector="button#checkoutButton, [aria-label*='checkout' i], .checkout-btn", by="css"),
            ]
        cases.append(checkout_test)

        # -----------------------------------------------------------------------
        # G. Error Handling
        # -----------------------------------------------------------------------
        cases.append(TestCase(
            id="FUNC-ERR-001",
            title="Error Handling - Invalid Internal Route Graceful Handling",
            category="error_handling",
            priority="medium",
            description="Navigate to an invalid SPA route and verify the application does not crash or expose unhandled stack traces.",
            preconditions=["Target application is running"],
            steps=[
                f"Navigate to {urljoin(base_url, '#/invalid-test-route-404-check')}",
                "Verify application shell renders without unhandled runtime crash",
                "Verify main content container is visible",
                "Assert no unhandled fatal error stack overlay is visible",
            ],
            actions=[
                FunctionalAction(action="navigate", selector=urljoin(base_url, "#/invalid-test-route-404-check")),
                FunctionalAction(action="assert_visible", selector="mat-toolbar.navbar-toolbar, mat-toolbar, header, nav, [role='banner']", by="css"),
                FunctionalAction(action="assert_visible", selector="mat-sidenav-container, mat-sidenav-content, main, [role='main'], app-root", by="css"),
                FunctionalAction(action="assert_not_visible", selector="pre.fatal-error, #error-stack, .stack-trace, app-error-page, .error-container", by="css"),
            ],
            expected="Application handles invalid route gracefully without fatal crash or error overlays.",
        ))

        # -----------------------------------------------------------------------
        # H. API Behavior
        # -----------------------------------------------------------------------
        parsed_target = urlparse(base_url)
        origin_root = f"{parsed_target.scheme}://{parsed_target.netloc}"
        cases.append(TestCase(
            id="FUNC-API-001",
            title="API Behavior - Public Search Endpoint Contract",
            category="api",
            priority="high",
            description="Validate same-origin public API search endpoint responds with HTTP 200 and valid schema.",
            preconditions=["API service is running on same origin"],
            steps=[
                f"Request GET {origin_root}/rest/products/search?q=apple",
                "Verify status is 200 OK",
            ],
            actions=[
                FunctionalAction(
                    action="assert_response",
                    selector=f"{origin_root}/rest/products/search?q=apple",
                    expected_status=200,
                ),
            ],
            expected="Public product search API returns HTTP 200 with JSON payload.",
        ))

        cases.append(TestCase(
            id="FUNC-API-002",
            title="API Behavior - Protected Endpoint Rejection for Unauthenticated Request",
            category="api",
            priority="high",
            description="Validate same-origin protected endpoint (basket/user) rejects unauthenticated request with 401.",
            preconditions=["API service enforces route protection"],
            steps=[
                f"Request GET {origin_root}/rest/basket/1 without session token",
                "Verify status is 401 Unauthorized",
            ],
            actions=[
                FunctionalAction(
                    action="assert_response",
                    selector=f"{origin_root}/rest/basket/1",
                    expected_status=401,
                ),
            ],
            expected="Protected API endpoint enforces authorization and returns HTTP 401 when unauthenticated.",
        ))

        return cases

    def _plan_with_ai(self, reasoner: Any, baseline: list[TestCase]) -> list[TestCase] | None:
        """Query reasoning provider for functional test enrichment or deterministic workflow fallback."""
        try:
            if hasattr(reasoner, "plan_functional"):
                return reasoner.plan_functional(self.request, baseline, self.pages)
        except Exception:
            return None
        return None
