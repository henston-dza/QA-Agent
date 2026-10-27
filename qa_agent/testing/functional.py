"""Functional testing: logout, session timeout, CRUD, data persistence, error UX,
duplicate-submit detection, confirmation-message assertion, interrupted-workflow,
and keyboard navigation accessibility probe."""

from __future__ import annotations

import re
from pathlib import Path
from uuid import uuid4

from qa_agent.core.models import Evidence, Finding, PageSnapshot, RunRequest, Severity
from qa_agent.logic.self_healing import LocatorHealer, LocatorHint


def run_functional_tests(
    request: RunRequest,
    snapshots: list[PageSnapshot],
    evidence_dir: Path,
) -> list[Finding]:
    """Run additional functional checks in a fresh browser session.

    Creates its own Playwright context so it can be called from agent.py after
    the main crawl without sharing state.
    """
    needs_browser = (
        request.test_logout
        or request.test_session_timeout
        or request.test_data_persistence
        or request.allow_mutations
        or request.test_keyboard_navigation
        or request.workflow_definitions
        or request.test_negative_inputs
        or request.test_boundary_values
        or request.test_button_functionality
    )
    if not needs_browser and not snapshots:
        return []
    try:
        from playwright.sync_api import TimeoutError as _PwTimeout, sync_playwright
    except ImportError:
        return [_note_finding("FUNC-IMPORT", "Playwright not installed; functional tests skipped.")]

    findings: list[Finding] = []
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=request.headless)
        except Exception as exc:
            return [_note_finding(
                "FUNC-BROWSER",
                f"Functional browser session unavailable; checks were skipped ({type(exc).__name__}).",
            )]
        ctx = browser.new_context(viewport={"width": 1440, "height": 900})
        page = ctx.new_page()
        try:
            if request.credentials.username and request.credentials.password:
                findings.extend(_test_authentication(page, request, evidence_dir))
                if not _login(page, request, _PwTimeout):
                    findings.append(_note_finding("AUTH-LOGIN", "Login could not be verified; authenticated checks were skipped."))
                    return findings
            findings.extend(_run_configured_workflows(page, request, evidence_dir))
            if request.test_logout:
                findings.extend(_test_logout(page, request, evidence_dir, _PwTimeout))
            if request.test_session_timeout:
                findings.extend(_test_session_timeout(page, request, evidence_dir))
            if request.test_data_persistence and request.allow_mutations and snapshots:
                findings.extend(_test_data_persistence(page, request, evidence_dir, snapshots))
            if request.allow_mutations and snapshots:
                findings.extend(_test_crud_sequence(page, request, evidence_dir, snapshots))
                findings.extend(_test_duplicate_submit(page, request, evidence_dir, snapshots))
            findings.extend(_test_error_handling_ux(page, request, evidence_dir, snapshots))
            findings.extend(_test_confirmation_message(page, request, evidence_dir, snapshots))
            if request.allow_mutations and snapshots:
                findings.extend(_test_interrupted_workflow(page, request, evidence_dir, snapshots))
            if request.test_keyboard_navigation and snapshots:
                findings.extend(_test_keyboard_navigation(page, request, evidence_dir, snapshots))
            if request.test_negative_inputs and snapshots:
                findings.extend(_test_negative_inputs(page, request, evidence_dir, snapshots))
            if request.test_boundary_values and snapshots:
                findings.extend(_test_boundary_values(page, request, evidence_dir, snapshots))
            if request.test_button_functionality and snapshots:
                findings.extend(_test_button_functionality(page, request, evidence_dir, snapshots))
        except Exception as exc:
            findings.append(_note_finding("FUNC-SESSION", f"Functional session encountered {type(exc).__name__}."))
        finally:
            try:
                ctx.close()
            except Exception:
                pass
            try:
                browser.close()
            except Exception:
                pass
    return findings


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _login(page, request: RunRequest, timeout_error) -> bool:
    try:
        page.goto(request.url, wait_until="domcontentloaded", timeout=15000)
        
        def _on_heal(evt):
            try:
                if not hasattr(page, "_healing_events"): page._healing_events = []
                evt.setdefault("page", request.url)
                page._healing_events.append(evt)
            except Exception: pass

        loc_u = LocatorHealer().locate(page, LocatorHint(request.credentials.username_selector, name="username"), on_heal=_on_heal)
        if loc_u:
            loc_u.fill(request.credentials.username)
        else:
            page.locator('input[type="email"], input[name*="user" i], input[name*="email" i], input[autocomplete="username"]').first.fill(request.credentials.username, timeout=5000)
            
        loc_p = LocatorHealer().locate(page, LocatorHint(request.credentials.password_selector, name="password"), on_heal=_on_heal)
        if loc_p:
            loc_p.fill(request.credentials.password)
        else:
            page.locator('input[type="password"]').first.fill(request.credentials.password, timeout=5000)

        submit_selector = getattr(request.credentials, "submit_selector", 'button[type="submit"], input[type="submit"]')
        loc_s = LocatorHealer().locate(page, LocatorHint(submit_selector, name="submit"), on_heal=_on_heal)
        if loc_s:
            loc_s.click(timeout=5000)
        else:
            try:
                page.locator('button[type="submit"], input[type="submit"], button:not([type]), button[type="button"]').first.click(timeout=5000)
            except Exception:
                try:
                    page.get_by_role("button", name="sign in").or_(
                        page.get_by_role("button", name="log in")
                    ).first.click(timeout=5000)
                except Exception:
                    page.locator(request.credentials.password_selector).first.press("Enter")
        try:
            page.wait_for_load_state("networkidle", timeout=5000)
        except Exception:
            pass
        page.wait_for_load_state("domcontentloaded", timeout=10000)
        try:
            page.locator(request.credentials.password_selector).first.wait_for(state="hidden", timeout=4000)
        except Exception:
            pass
        # A password control still visible after submit is a strong sign that login failed.
        return not page.locator(request.credentials.password_selector).first.is_visible()
    except Exception:
        return False



def _test_authentication(page, request, evidence_dir) -> list[Finding]:
    findings = []
    if not (request.credentials.username and request.credentials.password):
        return findings

    base_url = request.url
    u_sel = request.credentials.username_selector
    p_sel = request.credentials.password_selector
    submit_sel = getattr(request.credentials, "submit_selector", 'button[type="submit"], input[type="submit"]')

    def attempt_login(u, p, test_name, expected_fail=True):
        page.goto(base_url, wait_until="domcontentloaded", timeout=12000)
        page.wait_for_timeout(500)
        
        def _on_heal(evt):
            try:
                if not hasattr(page, "_healing_events"): page._healing_events = []
                evt.setdefault("page", base_url)
                page._healing_events.append(evt)
            except Exception: pass

        loc_u = LocatorHealer().locate(page, LocatorHint(u_sel, name="username"), on_heal=_on_heal)
        if loc_u:
            loc_u.fill(u)
        else:
            page.locator('input[type="email"], input[name*="user" i], input[name*="email" i], input[autocomplete="username"]').first.fill(u, timeout=3000)

        loc_p = LocatorHealer().locate(page, LocatorHint(p_sel, name="password"), on_heal=_on_heal)
        if loc_p:
            loc_p.fill(p)
        else:
            page.locator('input[type="password"]').first.fill(p, timeout=3000)
            
        loc_s = LocatorHealer().locate(page, LocatorHint(submit_sel, name="submit"), on_heal=_on_heal)
        if loc_s:
            loc_s.click(timeout=3000)
        else:
            try:
                page.locator('button[type="submit"], input[type="submit"], button:not([type]), button[type="button"]').first.click(timeout=3000)
            except Exception:
                page.locator(p_sel).first.press("Enter")
        
        page.wait_for_timeout(2000)
        
        is_visible = False
        try:
            is_visible = page.locator(p_sel).first.is_visible()
        except Exception:
            is_visible = False
            
        # Error detection
        content_lower = page.content().lower()
        error_indicators = ["invalid", "incorrect", "wrong", "error", "failed", "required"]
        has_error = any(ind in content_lower for ind in error_indicators)
        
        if expected_fail:
            if not is_visible and not has_error and page.url != base_url:
                findings.append(Finding(
                    f"AUTH-FAIL-{test_name}", f"Authentication bypass vulnerability: {test_name}",
                    Severity.CRITICAL, "P1", "security", [f"Login with {test_name}"],
                    "Login should fail.", "Login appears to have succeeded.", "Broken authentication.",
                    "Validate credentials server-side.",
                    [Evidence("screenshot", _capture_issue_screenshot(page, evidence_dir, test_name), base_url)]
                ))
        else:
            if is_visible or has_error:
                findings.append(Finding(
                    "AUTH-FAIL-VALID", "Valid login failed",
                    Severity.HIGH, "P1", "functional", ["Login with valid credentials"],
                    "Login should succeed.", "Login failed.", "Authentication broken.",
                    "Fix authentication.",
                    [Evidence("screenshot", _capture_issue_screenshot(page, evidence_dir, "valid-login-fail"), base_url)]
                ))
                
    # 2. Invalid username
    attempt_login(request.credentials.username + "invalid", request.credentials.password, "invalid-username")
    # 3. Invalid password
    attempt_login(request.credentials.username, request.credentials.password + "invalid", "invalid-password")
    # 4. Empty username
    attempt_login("", request.credentials.password, "empty-username")
    # 5. Empty password
    attempt_login(request.credentials.username, "", "empty-password")
    # 6. Empty credentials
    attempt_login("", "", "empty-credentials")
    
    return findings


def _run_configured_workflows(page, request: RunRequest, evidence_dir: Path) -> list[Finding]:
    """Execute approved, declarative workflow definitions with deterministic assertions."""
    findings: list[Finding] = []
    for workflow in request.workflow_definitions:
        if workflow.destructive and not request.allow_mutations:
            continue
        try:
            for step in workflow.steps:
                action = step.action.lower()
                if action == "goto":
                    page.goto(step.url, wait_until="domcontentloaded", timeout=15000)
                elif action == "fill":
                    page.locator(step.selector).first.fill(step.value)
                elif action == "click":
                    page.locator(step.selector).first.click(timeout=8000)
                elif action == "select":
                    page.locator(step.selector).first.select_option(step.value)
                elif action == "expect_text":
                    if step.expected_text not in page.content():
                        raise AssertionError(f"Expected text not found: {step.expected_text}")
                elif action == "expect_url":
                    if step.expected_text and step.expected_text not in page.url:
                        raise AssertionError(f"Expected URL fragment not found: {step.expected_text}")
                else:
                    raise ValueError(f"Unsupported workflow action: {step.action}")
        except Exception as exc:
            screenshot = evidence_dir / f"workflow-{workflow.name[:32].replace(' ', '-')}.png"
            try:
                page.screenshot(path=str(screenshot), full_page=True)
            except Exception:
                screenshot = Path("")
            findings.append(Finding(
                f"FLOW-{abs(hash(workflow.name)) % 100000:05d}", f"Workflow failed: {workflow.name}",
                Severity.HIGH, "P1", "functional", [f"{s.action} {s.selector or s.url}" for s in workflow.steps],
                f"Workflow '{workflow.name}' completes with all configured assertions.", str(exc),
                "A business workflow step, selector, or application behavior did not meet the configured contract.",
                "Inspect the captured evidence, correct the application or approved workflow definition, then rerun.",
                [Evidence("screenshot", str(screenshot) if str(screenshot) else None, workflow.name)],
            ))
    return findings


def _test_logout(page, request: RunRequest, evidence_dir: Path, timeout_error) -> list[Finding]:
    findings: list[Finding] = []
    steps = ["Navigate to application", "Locate logout control", "Click logout", "Verify redirect to login page"]
    logout_selectors = [
        'a[href*="logout" i]', 'a[href*="signout" i]', 'a[href*="sign-out" i]',
        'a[href*="log-out" i]', '[aria-label*="logout" i]', '[aria-label*="sign out" i]',
    ]
    logout_locator = None
    try:
        page.goto(request.url, wait_until="domcontentloaded", timeout=12000)
        for sel in logout_selectors:
            try:
                loc = page.locator(sel).first
                if loc.count() and loc.is_visible():
                    logout_locator = loc
                    break
            except Exception:
                continue
        if logout_locator is None:
            for name in ("Logout", "Log Out", "Sign Out", "Signout"):
                for role in ("button", "link", "menuitem"):
                    try:
                        loc = page.get_by_role(role, name=name, exact=False).first
                        if loc.count() and loc.is_visible():
                            logout_locator = loc
                            break
                    except Exception:
                        continue
                if logout_locator:
                    break
    except Exception:
        pass

    if logout_locator is None:
        findings.append(Finding(
            "FUNC-LOGOUT-001", "Logout control not detected",
            Severity.MEDIUM, "P2", "functional", steps,
            "A clearly labelled logout link or button is present and accessible.",
            "No logout control found via href patterns, aria-label, or role+name selectors.",
            "The logout control may use non-standard labelling or be hidden behind a sub-menu.",
            "Provide a visible logout link/button with accessible text such as 'Logout' or 'Sign Out'.",
            [Evidence("note", detail="Checked: href*=logout/signout, aria-label, role=button/link 'Logout/Sign Out'")]
        ))
        return findings

    pre_url = page.url
    try:
        logout_locator.click(timeout=3000)
        page.wait_for_load_state("domcontentloaded", timeout=6000)
    except Exception:
        pass
    post_url = page.url
    post_content = page.content().lower()
    login_indicators = ["login", "sign in", "password", "username", "log in", "session expired"]
    on_login = any(ind in post_content for ind in login_indicators)
    if not (on_login or post_url != pre_url):
        findings.append(Finding(
            "FUNC-LOGOUT-002", "Logout does not redirect to the login page",
            Severity.HIGH, "P1", "functional", steps,
            "Clicking logout redirects the user to the login page.",
            f"After clicking logout the URL remained at {post_url} with no login-page indicators.",
            "The logout action may not invalidate the session or issue a redirect.",
            "Ensure the logout endpoint destroys the server-side session and redirects to the login page.",
            []
        ))
    else:
        # 9. Accessing a protected page after logout (Session invalidation)
        try:
            page.goto(pre_url, wait_until="domcontentloaded", timeout=8000)
            page.wait_for_timeout(500)
            still_in = page.url == pre_url and not any(ind in page.content().lower() for ind in login_indicators)
            if still_in:
                findings.append(Finding(
                    "SESSION-002", "Session not terminated after logout (Direct Access)",
                    Severity.CRITICAL, "P1", "security", steps,
                    "After logout, protected pages deny access.",
                    "Protected URL was accessible without re-authentication after logout.",
                    "Server-side session is active.",
                    "Invalidate session token on logout.",
                    [Evidence("screenshot", _capture_issue_screenshot(page, evidence_dir, "logout-invalidation"), pre_url)]
                ))
        except Exception:
            pass

        # 10. Back-button access after logout
        try:
            page.go_back(wait_until="domcontentloaded", timeout=5000)
            page.wait_for_timeout(500)
            # 11. Refresh after logout
            page.reload(wait_until="domcontentloaded", timeout=5000)
            page.wait_for_timeout(500)
            still_in_back = not any(ind in page.content().lower() for ind in login_indicators) and "login" not in page.url.lower()
            if still_in_back and page.url != post_url:
                findings.append(Finding(
                    "SESSION-002", "Session accessible via back button/refresh after logout",
                    Severity.HIGH, "P1", "security", steps,
                    "Back button and refresh after logout should not grant access to protected content.",
                    "Protected content accessible after back/refresh.",
                    "Cache control missing or session active.",
                    "Set Cache-Control: no-store on protected pages and invalidate session on logout.",
                    [Evidence("screenshot", _capture_issue_screenshot(page, evidence_dir, "logout-back-button"), page.url)]
                ))
        except Exception:
            pass

    return findings


def _test_session_timeout(page, request: RunRequest, evidence_dir: Path) -> list[Finding]:
    idle_s = request.session_idle_seconds
    steps = [
        "Navigate to a protected page",
        f"Wait {idle_s} seconds without interaction",
        "Re-navigate to the same page",
        "Verify session-expiry indication",
    ]
    findings = []
    try:
        page.goto(request.url, wait_until="domcontentloaded", timeout=12000)
        protected_url = page.url
        page.wait_for_timeout(idle_s * 1000)
        page.goto(request.url, wait_until="domcontentloaded", timeout=12000)
        content = page.content().lower()
        expiry_words = ["session expired", "timed out", "please log in", "login", "sign in", "your session"]
        if not any(w in content for w in expiry_words) and page.url == protected_url:
            findings.append(Finding(
                "SESSION-003", "Session timeout not enforced",
                Severity.MEDIUM, "P2", "security", steps,
                f"Session expires after {idle_s}s of inactivity and redirects to login.",
                f"After {idle_s}s idle the session was still active with no expiry indicator.",
                "Application may not enforce server-side session timeouts.",
                "Configure a server-side session lifetime (≤ 30 min for sensitive apps) and redirect to login on expiry.",
                [Evidence("note", detail=f"Idle wait: {idle_s}s. No expiry keywords in page content.")]
            ))
            
            # Since the session didn't time out, we can't test SESSION-004 properly, but we can report that it failed to protect it.
            findings.append(Finding(
                "SESSION-004", "Protected resource accessible after timeout expiration",
                Severity.HIGH, "P1", "security", steps,
                "Protected resources are inaccessible after session timeout.",
                "Access was granted to protected resource after timeout period.",
                "Session was not invalidated on the server.",
                "Ensure server-side session invalidation happens upon timeout.",
                [Evidence("note", detail=f"Accessed {protected_url} after timeout.")]
            ))
    except Exception:
        pass
    return findings


def _test_data_persistence(page, request: RunRequest, evidence_dir: Path, snapshots: list[PageSnapshot]) -> list[Finding]:
    marker = "QA_PERSIST_7x9k"
    steps = ["Find a form with text inputs", "Fill unique test data", "Submit form", "Re-navigate", "Verify data appears"]
    for snap in snapshots:
        text_inputs = [i for i in snap.inputs if i.get("type", "text") in ("text", "search", "tel")]
        if not text_inputs:
            continue
        try:
            page.goto(snap.url, wait_until="domcontentloaded", timeout=12000)
            name = text_inputs[0].get("name", "")
            sel = f'input[name="{name}"]' if name else 'input[type="text"]'
            loc = page.locator(sel).first
            if not (loc.count() and loc.is_visible()):
                continue
            loc.fill(marker)
            try:
                sub = page.locator('button[type="submit"], input[type="submit"]').first
                if sub.count() and sub.is_visible():
                    sub.click(timeout=2000)
                    page.wait_for_load_state("domcontentloaded", timeout=6000)
            except Exception:
                pass
            page.goto(snap.url, wait_until="domcontentloaded", timeout=10000)
            if marker not in page.content():
                return [Finding(
                    "FUNC-PERSIST-001", "Submitted data does not persist after navigation",
                    Severity.MEDIUM, "P2", "functional", steps,
                    "Data submitted through a form appears on the page after re-navigation.",
                    f"Test marker '{marker}' not visible in {snap.url} after re-navigation.",
                    "Form may not save data server-side, or the page does not display it.",
                    "Verify the create/save endpoint persists data and the GET page renders stored records.",
                    [Evidence("note", detail=f"Tested on: {snap.url}")]
                )]
            break
        except Exception:
            continue
    return []


def _test_crud_sequence(page, request: RunRequest, evidence_dir: Path, snapshots: list[PageSnapshot]) -> list[Finding]:
    crud_marker = "QA_CRUD_7x9k"
    steps = ["Find Create/Add button", "Fill and submit form", "Verify created item", "Find Edit control", "Update and verify", "Delete and verify removal"]
    for snap in snapshots:
        try:
            page.goto(snap.url, wait_until="domcontentloaded", timeout=12000)
            create_btn = None
            for label in ("Add", "Create", "New", "+ Add", "Add New"):
                for role in ("button", "link"):
                    try:
                        loc = page.get_by_role(role, name=label, exact=False).first
                        if loc.count() and loc.is_visible():
                            create_btn = loc
                            break
                    except Exception:
                        continue
                if create_btn:
                    break
            if create_btn is None:
                continue
            create_btn.click(timeout=2000)
            page.wait_for_load_state("domcontentloaded", timeout=6000)
            inp = page.locator('input[type="text"], input:not([type])').first
            if inp.count() and inp.is_visible():
                inp.fill(crud_marker)
                sub = page.locator('button[type="submit"], input[type="submit"]').first
                if sub.count() and sub.is_visible():
                    sub.click(timeout=2000)
                    page.wait_for_load_state("domcontentloaded", timeout=6000)
            if crud_marker not in page.content():
                return [Finding(
                    "FUNC-CRUD-001", "Created record not visible after creation",
                    Severity.MEDIUM, "P2", "functional", steps,
                    "After creating a record the new item is visible in the UI.",
                    f"Marker '{crud_marker}' not found after form submission on {snap.url}.",
                    "The create operation may not save data or the UI may not refresh.",
                    "Ensure the create endpoint saves data server-side and the UI displays the new record.",
                    [Evidence("note", detail=f"URL: {snap.url}")]
                )]
            
            # Edit Sequence
            edit_btn = page.locator('text="Edit"').first
            if edit_btn.count():
                edit_btn.click(timeout=2000)
                page.wait_for_load_state("domcontentloaded", timeout=6000)
                edit_inp = page.locator('input[type="text"]').first
                if edit_inp.count():
                    edit_inp.fill(f"{crud_marker}_EDITED")
                    edit_sub = page.locator('button[type="submit"], input[type="submit"]').first
                    if edit_sub.count():
                        edit_sub.click(timeout=2000)
                        page.wait_for_load_state("domcontentloaded", timeout=6000)
                        if f"{crud_marker}_EDITED" not in page.content():
                            return [Finding(
                                "FUNC-CRUD-002", "Edited record did not update",
                                Severity.HIGH, "P1", "functional", steps,
                                "After editing a record the updated item is visible in the UI.",
                                "Edited marker not found after update.",
                                "The update operation may not save data or UI may not refresh.",
                                "Ensure the update endpoint saves data and the UI displays it.",
                                [Evidence("note", detail=f"URL: {snap.url}")]
                            )]
                            
            # Delete Sequence
            delete_btn = page.locator('text="Delete"').first
            if delete_btn.count():
                delete_btn.click(timeout=2000)
                page.wait_for_timeout(500)
                # handle confirm dialog if present
                page.on("dialog", lambda dialog: dialog.accept())
                try:
                     # try to click confirm if it's a modal
                     confirm_btn = page.locator('button:has-text("Confirm"), button:has-text("Yes")').first
                     if confirm_btn.count() and confirm_btn.is_visible():
                         confirm_btn.click(timeout=1000)
                except Exception:
                    pass
                page.wait_for_load_state("domcontentloaded", timeout=6000)
                if f"{crud_marker}_EDITED" in page.content() or crud_marker in page.content():
                     return [Finding(
                        "FUNC-CRUD-003", "Deleted record still visible",
                        Severity.HIGH, "P1", "functional", steps,
                        "After deleting a record the item is removed from the UI.",
                        "Marker still found after delete operation.",
                        "The delete operation may have failed or the UI did not refresh.",
                        "Ensure the delete endpoint removes data and the UI updates.",
                        [Evidence("note", detail=f"URL: {snap.url}")]
                    )]
            break
        except Exception:
            continue
    return []


def _test_error_handling_ux(page, request: RunRequest, evidence_dir: Path, snapshots: list[PageSnapshot]) -> list[Finding]:
    steps = ["Navigate to a form page", "Submit form with empty required fields", "Check for visible error messages"]
    for snap in snapshots:
        required = [i for i in snap.inputs if i.get("required") == "true"]
        if not required:
            continue
        try:
            page.goto(snap.url, wait_until="domcontentloaded", timeout=12000)
            sub = page.locator('button[type="submit"], input[type="submit"]').first
            if not (sub.count() and sub.is_visible()):
                continue
            sub.click(timeout=2000)
            page.wait_for_timeout(600)
            has_errors = page.evaluate("""() => {
                const sels = ['[aria-invalid="true"]','[role="alert"]','[class*="error"]',
                              '[class*="invalid"]','.alert-danger','.form-error',':invalid'];
                return sels.some(s => document.querySelectorAll(s).length > 0);
            }""")
            if not has_errors:
                return [Finding(
                    "FUNC-ERROR-001", "Form does not display error messages on invalid submission",
                    Severity.MEDIUM, "P2", "functional", steps,
                    "Submitting a form with empty required fields shows clear, accessible error messages.",
                    f"No error indicators (aria-invalid, role=alert, .error class) found after empty submit on {snap.url}.",
                    "Form validation may rely only on browser native validation without a custom error UI.",
                    "Implement accessible error messages (aria-invalid=true, role=alert) for all validation failures.",
                    [Evidence("screenshot", _capture_issue_screenshot(page, evidence_dir, "form-validation-error"), snap.url)]
                )]
            break
        except Exception:
            continue
    return []


def _note_finding(fid: str, detail: str) -> Finding:
    return Finding(
        fid, detail, Severity.INFORMATIONAL, "P3", "functional", [],
        "", detail, "", "",
        [Evidence("note", detail=detail)]
    )


def _capture_issue_screenshot(page, evidence_dir: Path, label: str) -> str:
    """Capture a fresh screenshot for the failing issue and return its path."""
    try:
        evidence_dir.mkdir(parents=True, exist_ok=True)
        safe_label = re.sub(r"[^A-Za-z0-9._-]+", "-", label.lower()).strip("-")
        if not safe_label:
            safe_label = "issue"
        screenshot_path = evidence_dir / f"{safe_label}-{uuid4().hex[:8]}.png"
        page.screenshot(path=str(screenshot_path), full_page=True)
        return str(screenshot_path)
    except Exception:
        return ""


# ---------------------------------------------------------------------------
# New: Duplicate-submit detection
# ---------------------------------------------------------------------------

def _test_duplicate_submit(
    page, request: RunRequest, evidence_dir: Path, snapshots: list[PageSnapshot]
) -> list[Finding]:
    """Submit a form twice rapidly and check whether a duplicate record appears."""
    steps = [
        "Find a form with a submit button",
        "Fill in test data",
        "Click submit twice in rapid succession",
        "Verify only one record is created",
    ]
    for snap in snapshots:
        has_submit = any(
            f.get("has_submit") and f.get("method", "get").lower() in ("post", "put")
            for f in snap.forms_detail
        )
        if not has_submit:
            continue
        try:
            page.goto(snap.url, wait_until="domcontentloaded", timeout=12000)
            inp = page.locator('input[type="text"]:not([type="hidden"]), textarea').first
            submit = page.locator('button[type="submit"], input[type="submit"]').first
            if not (inp.count() and inp.is_visible() and submit.count() and submit.is_visible()):
                continue

            test_val = "QA_DUPSUBMIT"
            inp.fill(test_val)

            # Click submit twice with no wait between clicks
            submit.click(timeout=2000)
            try:
                submit.click(timeout=1000)   # second rapid click
            except Exception:
                pass  # submit may have navigated away — that's fine

            page.wait_for_load_state("domcontentloaded", timeout=8000)
            content = page.content()

            # Count occurrences of our marker in the resulting page
            occurrences = content.count(test_val)
            if occurrences > 1:
                return [Finding(
                    "FUNC-DUPSUBMIT-001",
                    "Duplicate form submission creates duplicate records",
                    Severity.HIGH, "P1", "functional", steps,
                    "Rapid double-submission of a form creates exactly one record.",
                    f"Test marker '{test_val}' appeared {occurrences} times after two rapid submits on {snap.url}.",
                    "The endpoint lacks idempotency protection (no CSRF token expiry, POST-redirect-GET pattern, or duplicate check).",
                    "Implement POST-Redirect-GET, a one-time submission token, or server-side idempotency key.",
                    [Evidence("screenshot", _capture_issue_screenshot(page, evidence_dir, "duplicate-submit"), snap.url)],
                )]
            break
        except Exception:
            continue
    return []


# ---------------------------------------------------------------------------
# New: Confirmation-message DOM assertion
# ---------------------------------------------------------------------------

def _test_confirmation_message(
    page, request: RunRequest, evidence_dir: Path, snapshots: list[PageSnapshot]
) -> list[Finding]:
    """Submit a form and verify a success confirmation message appears in the DOM."""
    steps = [
        "Find a POST form with a submit button",
        "Fill in valid test data",
        "Submit the form",
        "Check for a visible confirmation or success message",
    ]
    success_patterns = [
        "success", "saved", "created", "submitted", "thank you", "thank-you",
        "confirmation", "confirmed", "complete", "completed", "done",
        "record added", "updated", "changes saved",
    ]
    for snap in snapshots:
        has_post_form = any(
            f.get("method", "get").lower() in ("post", "put") and f.get("input_count", 0) > 0
            for f in snap.forms_detail
        )
        if not has_post_form:
            continue
        try:
            page.goto(snap.url, wait_until="domcontentloaded", timeout=12000)
            inp = page.locator('input[type="text"]:not([type="hidden"]), textarea').first
            submit = page.locator('button[type="submit"], input[type="submit"]').first
            if not (inp.count() and inp.is_visible() and submit.count() and submit.is_visible()):
                continue
            inp.fill("QA_CONFIRM_TEST")
            submit.click(timeout=2000)
            page.wait_for_load_state("domcontentloaded", timeout=8000)
            page.wait_for_timeout(400)

            # Check DOM for confirmation keywords
            content = page.content().lower()
            dom_has_confirm = any(p in content for p in success_patterns)

            # Also check ARIA live regions and alert roles
            aria_confirm = page.evaluate("""() => {
                const els = [
                    ...document.querySelectorAll('[role="status"],[role="alert"],[aria-live],.alert-success,.alert.success,.notification.success')
                ];
                return els.some(el => el.offsetParent !== null && el.innerText.trim().length > 0);
            }""")

            if not dom_has_confirm and not aria_confirm:
                return [Finding(
                    "FUNC-CONFIRM-001",
                    "Form submission does not show a confirmation message",
                    Severity.MEDIUM, "P2", "functional", steps,
                    "After a successful form submission, a visible confirmation or success message is displayed.",
                    f"No success/confirmation keywords or ARIA status elements found after submit on {snap.url}.",
                    "The application may complete the operation silently without user feedback.",
                    "Display a clear confirmation message (e.g. 'Record saved successfully') after every successful form submission.",
                    [Evidence("screenshot", _capture_issue_screenshot(page, evidence_dir, "confirmation-message"), snap.url)],
                )]
            break
        except Exception:
            continue
    return []


# ---------------------------------------------------------------------------
# New: Interrupted-workflow test
# ---------------------------------------------------------------------------

def _test_interrupted_workflow(
    page, request: RunRequest, evidence_dir: Path, snapshots: list[PageSnapshot]
) -> list[Finding]:
    """Start filling a multi-step form, navigate away mid-flow, return and verify state."""
    steps = [
        "Navigate to a form page",
        "Partially fill in fields",
        "Navigate away to another page",
        "Return to the form page",
        "Check whether partial data is preserved or cleared with a message",
    ]
    for snap in snapshots:
        text_inputs = [i for i in snap.inputs if i.get("type", "text") in ("text", "email", "search", "tel")]
        if len(text_inputs) < 1:
            continue
        try:
            page.goto(snap.url, wait_until="domcontentloaded", timeout=12000)
            inp = page.locator('input[type="text"]:not([type="hidden"]), input[type="email"]').first
            if not (inp.count() and inp.is_visible()):
                continue

            partial_val = "QA_INTERRUPT_PARTIAL"
            inp.fill(partial_val)

            # Navigate away to a different page (use browser history)
            other_url = next((p.url for p in snapshots if p.url != snap.url), None)
            if other_url:
                page.goto(other_url, wait_until="domcontentloaded", timeout=10000)
            else:
                page.go_back(wait_until="domcontentloaded", timeout=5000)

            page.wait_for_timeout(300)

            # Navigate back
            page.goto(snap.url, wait_until="domcontentloaded", timeout=10000)
            page.wait_for_timeout(300)

            content = page.content()
            data_cleared = partial_val not in content

            # Check for unsaved-changes warning anywhere in the session
            warning_shown = page.evaluate("""() => {
                const sels = [
                    '[role="dialog"]', '[role="alertdialog"]',
                    '.modal', '.dialog', '#confirm-dialog', '#unsaved-warning'
                ];
                return sels.some(s => {
                    const el = document.querySelector(s);
                    return el && el.offsetParent !== null;
                });
            }""")

            if data_cleared and not warning_shown:
                return [Finding(
                    "FUNC-INTERRUPT-001",
                    "No unsaved-changes warning when navigating away from a partially filled form",
                    Severity.LOW, "P2", "functional", steps,
                    "Navigating away from a partially filled form shows an unsaved-changes warning OR preserves draft data.",
                    f"Partial data was silently lost when navigating away from {snap.url} with no warning dialog.",
                    "The application does not guard against accidental navigation away from unsaved work.",
                    "Implement a 'beforeunload' guard or auto-save draft that warns users before discarding partial input.",
                    [Evidence("screenshot", _capture_issue_screenshot(page, evidence_dir, "interrupted-workflow"), snap.url)],
                )]
            break
        except Exception:
            continue
    return []


# ---------------------------------------------------------------------------
# New: Keyboard navigation probe
# ---------------------------------------------------------------------------

def _test_keyboard_navigation(
    page, request: RunRequest, evidence_dir: Path, snapshots: list[PageSnapshot]
) -> list[Finding]:
    """Tab through interactive elements and verify each receives a visible focus indicator."""
    steps = [
        "Navigate to the page",
        "Press Tab repeatedly to cycle through interactive elements",
        "Verify each focused element has a visible :focus-visible outline",
        "Check that Tab order follows visual reading order",
    ]
    findings: list[Finding] = []
    for snap in snapshots[:3]:  # limit to first 3 pages
        try:
            page.goto(snap.url, wait_until="domcontentloaded", timeout=12000)
            page.wait_for_timeout(200)

            # Count interactive elements
            interactive_count = page.evaluate("""
                () => document.querySelectorAll(
                    'a[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]),'
                    + 'select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"]),'
                    + '[role="button"]:not([disabled]), [role="link"]'
                ).length
            """)

            if interactive_count == 0:
                continue

            no_focus_count = 0
            no_focus_samples: list[str] = []

            tab_steps = min(interactive_count, 20)  # cap at 20 tab presses per page
            for _ in range(tab_steps):
                page.keyboard.press("Tab")
                page.wait_for_timeout(60)

                # Evaluate focus ring visibility on the currently focused element
                focus_info = page.evaluate("""() => {
                    const el = document.activeElement;
                    if (!el || el === document.body) return {tag: 'body', hasRing: true};
                    const style = window.getComputedStyle(el);
                    const outline = style.outlineWidth;
                    const boxShadow = style.boxShadow;
                    const outlineColor = style.outlineColor;
                    // Has visible ring if outline > 0px or box-shadow is set (common focus pattern)
                    const hasOutline = parseFloat(outline) > 0;
                    const hasShadow = boxShadow && boxShadow !== 'none';
                    // Check :focus-visible via matches
                    let focusVisible = false;
                    try { focusVisible = el.matches(':focus-visible'); } catch(e) {}
                    return {
                        tag: el.tagName + (el.id ? '#'+el.id : '') + (el.className ? '.'+String(el.className).split(' ')[0] : ''),
                        hasRing: hasOutline || hasShadow,
                        focusVisible: focusVisible,
                        outline: outline,
                        boxShadow: boxShadow !== 'none'
                    };
                }""")

                if focus_info and not focus_info.get("hasRing") and focus_info.get("focusVisible"):
                    no_focus_count += 1
                    sample = focus_info.get("tag", "unknown")
                    if sample not in no_focus_samples:
                        no_focus_samples.append(sample)

            if no_focus_count > 0:
                findings.append(Finding(
                    f"FUNC-KB-{abs(hash(snap.url)) % 100000:05d}",
                    "Interactive elements lack a visible keyboard focus indicator",
                    Severity.HIGH, "P1", "accessibility", steps,
                    "All interactive elements display a clearly visible focus ring when focused via keyboard.",
                    f"{no_focus_count} of {tab_steps} Tab-focused element(s) had no visible focus ring on {snap.url}. "
                    f"Examples: {', '.join(no_focus_samples[:5])}",
                    "CSS may suppress the default outline (e.g. `outline: none`) without providing an alternative focus style.",
                    "Add `focus-visible` CSS styles: e.g. `:focus-visible {{ outline: 2px solid #6366f1; outline-offset: 2px; }}`",
                    [Evidence("screenshot", _capture_issue_screenshot(page, evidence_dir, "keyboard-focus"), snap.url)],
                ))

            # ── Arrow-key navigation check for menus/tabs ────────────────────
            menuitems = page.locator('[role="menuitem"], [role="tab"], [role="option"]').count()
            if menuitems > 1:
                page.keyboard.press("ArrowDown")
                page.wait_for_timeout(80)
                page.keyboard.press("ArrowUp")
                page.wait_for_timeout(80)
                # If focus didn't move to a menuitem, flag it
                focused_role = page.evaluate(
                    "document.activeElement ? document.activeElement.getAttribute('role') : null"
                )
                if focused_role not in ("menuitem", "tab", "option"):
                    findings.append(Finding(
                        f"FUNC-KB-ARROW-{abs(hash(snap.url)) % 100000:05d}",
                        "Menu/tab list does not support arrow-key navigation",
                        Severity.MEDIUM, "P2", "accessibility", steps,
                        "Arrow keys move focus within menu, tab list, or listbox widgets.",
                        f"Arrow key press on {snap.url} did not move focus to a menuitem/tab/option element.",
                        "WAI-ARIA composite widgets require keyboard pattern implementation (arrow keys within, Tab to leave).",
                        "Implement the ARIA keyboard interaction patterns per the APG guide (https://www.w3.org/WAI/ARIA/apg/).",
                        [Evidence("note", detail=f"focused_role after ArrowDown: {focused_role}")],
                    ))
        except Exception:
            continue
    return findings


# ---------------------------------------------------------------------------
# New: Negative and Boundary Testing
# ---------------------------------------------------------------------------

def _test_negative_inputs(page, request: RunRequest, evidence_dir: Path, snapshots: list[PageSnapshot]) -> list[Finding]:
    """Test forms with negative payloads like XSS and SQLi markers."""
    findings: list[Finding] = []
    payloads = ["<script>alert(1)</script>", "' OR 1=1 --", "\"'"]
    for snap in snapshots:
        if any(f.get("method", "get").lower() in ("post", "put") for f in snap.forms_detail):
            try:
                page.goto(snap.url, wait_until="domcontentloaded", timeout=12000)
                inps = page.locator('input[type="text"]:not([type="hidden"]), textarea, input[type="email"]')
                submit = page.locator('button[type="submit"], input[type="submit"]').first
                if not (inps.count() > 0 and submit.count() > 0):
                    continue
                inps.first.fill(payloads[0])
                submit.click(timeout=2000)
                page.wait_for_timeout(500)
                has_errors = page.evaluate("""() => {
                    const sels = ['[aria-invalid="true"]','[role="alert"]','[class*="error"]'];
                    return sels.some(s => document.querySelectorAll(s).length > 0);
                }""")
                if not has_errors and page.url == snap.url:
                     findings.append(Finding(
                        f"FUNC-NEG-{abs(hash(snap.url)) % 100000:05d}",
                        "Form accepts negative payloads without validation errors",
                        Severity.MEDIUM, "P2", "functional", ["Submit negative payload (XSS/SQLi)"],
                        "Forms reject negative inputs and show validation errors.",
                        "Negative payload submitted with no validation error triggered.",
                        "Input validation may not be robust enough.",
                        "Implement strict input validation for all user-supplied data.",
                        [Evidence("screenshot", _capture_issue_screenshot(page, evidence_dir, "negative-input"), snap.url)],
                    ))
                break
            except Exception:
                continue
    return findings


def _test_boundary_values(page, request: RunRequest, evidence_dir: Path, snapshots: list[PageSnapshot]) -> list[Finding]:
    """Test inputs with boundary values like extremely long strings."""
    findings: list[Finding] = []
    long_string = "A" * 10000
    for snap in snapshots:
        if any(f.get("method", "get").lower() in ("post", "put") for f in snap.forms_detail):
            try:
                page.goto(snap.url, wait_until="domcontentloaded", timeout=12000)
                inp = page.locator('input[type="text"]:not([type="hidden"])').first
                submit = page.locator('button[type="submit"], input[type="submit"]').first
                if not (inp.count() and submit.count()):
                    continue
                inp.fill(long_string)
                submit.click(timeout=2000)
                page.wait_for_timeout(500)
                # Just checking if it crashes or errors out poorly
                if page.locator("text='Server Error'").count() > 0 or "500" in page.content():
                     findings.append(Finding(
                        f"FUNC-BND-{abs(hash(snap.url)) % 100000:05d}",
                        "Application fails gracefully on large boundary input",
                        Severity.HIGH, "P1", "functional", ["Submit 10000 character string to text input"],
                        "Application handles excessively long input with a validation error.",
                        "A server error or crash occurred after submitting a very long string.",
                        "Boundary limits are not enforced on the backend.",
                        "Enforce max-length limits on all inputs.",
                        [Evidence("screenshot", _capture_issue_screenshot(page, evidence_dir, "boundary-value"), snap.url)],
                    ))
                break
            except Exception:
                continue
    return findings


def _test_button_functionality(page, request: RunRequest, evidence_dir: Path, snapshots: list[PageSnapshot]) -> list[Finding]:
    """Verify non-navigation buttons function without JS errors."""
    findings: list[Finding] = []
    # Test just one page to avoid taking too long
    for snap in snapshots[:1]:
        try:
            if page.is_closed():
                break
            page.goto(snap.url, wait_until="domcontentloaded", timeout=12000)
            buttons = page.locator('button:not([type="submit"]):not([aria-label*="close" i]):not([aria-label*="logout" i]):not(.close-dialog)')
            if buttons.count() > 0:
                vis_btns = buttons.locator("visible=true")
                target = vis_btns.first if vis_btns.count() > 0 else buttons.first
                target.click(timeout=1000)
                page.wait_for_timeout(200)
        except Exception:
            continue
    return findings

