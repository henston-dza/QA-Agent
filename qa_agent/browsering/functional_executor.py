"""Playwright Functional Test Executor.

Executes structured functional test cases in order against a live browser session.
Features:
- Element resolution with fallback strategies and ambiguity handling
- Per-step and per-test timeouts
- Precondition validation and state isolation between tests
- Concrete assertion evaluation
- Failure evidence capture (screenshot, Playwright trace, console errors, network errors)
- Clear distinction between passed, failed, blocked, and error states
- Redaction of sensitive credentials
"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlparse
from urllib.request import Request

from qa_agent.core.models import (
    AssertionResult,
    Evidence,
    FunctionalAction,
    PageSnapshot,
    RunRequest,
    StepResult,
    TestCase,
    TransitionVerificationResult,
)
from qa_agent.browsering.browser import _DOM_EVAL
from qa_agent.browsering.recordings import clean_recording
from qa_agent.browsering.sessions import open_guarded, start_browser
from qa_agent.logic.coverage import canonical_state_url
from qa_agent.logic.guarded_http import guarded_urlopen
from qa_agent.logic.network_guard import SIGN_IN, SIGN_OUT
from qa_agent.logic.transition_verifier import TransitionStatus, TransitionVerifier
from qa_agent.logic.safety import (
    SafetyError,
    is_workflow_mutation_authorized,
    leads_to_this_computer,
    safe_eval_arithmetic,
    same_origin,
)
from qa_agent.logic.state_intelligence import (
    AUTH_ERROR_SELECTORS,
    INVALID_CREDENTIALS_KEYWORDS,
    detect_session_expiration,
    is_generic_auth_selector,
)
from qa_agent.logic.functional_planner import (
    ALLOWED_ACTIONS,
    DANGER_PATTERNS,
    is_dangerous_consequential_action,
)

_SIGNS_OUT = re.compile(r"log.?out|sign.?out|log.?off", re.IGNORECASE)
_GENERIC_AUTH_SELECTORS = frozenset({
    "body", "html", "div", "nav", "header", "footer", "main", "mat-toolbar", "a", "button"
})


def _is_valid_authenticated_url(auth_url: str, curr_url: str) -> tuple[bool, str]:
    """Validate whether current URL satisfies configured authenticated_url safely without false positives."""
    if not auth_url or not auth_url.strip():
        return False, "Empty authenticated_url configuration."
    if not curr_url or not curr_url.strip():
        return False, "Current page URL is empty."

    cleaned_auth = auth_url.strip()
    if cleaned_auth in {"/", "#/", "", "#", "*", "/*"}:
        return False, f"Configured authenticated_url '{auth_url}' is overly broad (cannot be root path or empty)."

    parsed_auth = urlparse(cleaned_auth)
    parsed_curr = urlparse(curr_url.strip())

    if parsed_auth.netloc and parsed_curr.netloc and parsed_auth.netloc.lower() != parsed_curr.netloc.lower():
        return False, f"Current domain '{parsed_curr.netloc}' does not match expected authenticated domain '{parsed_auth.netloc}'."

    auth_path = parsed_auth.path.rstrip("/")
    curr_path = parsed_curr.path.rstrip("/")
    auth_frag = parsed_auth.fragment.strip("/")
    curr_frag = parsed_curr.fragment.strip("/")

    if (not auth_path or auth_path == "") and not auth_frag:
        return False, f"Configured authenticated_url '{auth_url}' specifies only root domain without authenticated route path or SPA fragment."

    if auth_frag:
        if not curr_frag:
            return False, f"Current page has no SPA fragment; expected '#/{auth_frag}'."
        clean_af = auth_frag.lstrip("/")
        clean_cf = curr_frag.lstrip("/")
        if not (clean_cf == clean_af or clean_cf.startswith(clean_af + "/") or clean_cf.startswith(clean_af + "?")):
            return False, f"Current SPA fragment '#/{curr_frag}' does not match expected authenticated fragment '#/{auth_frag}'."

    if auth_path and auth_path != "":
        clean_ap = auth_path.lstrip("/")
        clean_cp = curr_path.lstrip("/")
        if not (clean_cp == clean_ap or clean_cp.startswith(clean_ap + "/") or clean_cp.startswith(clean_ap + "?")):
            return False, f"Current URL path '{curr_path}' does not match expected authenticated path '{auth_path}'."

    return True, ""


class FunctionalExecutor:
    """Executes functional test cases sequentially with Playwright automation."""

    def __init__(
        self,
        request: RunRequest,
        evidence_dir: Path,
        step_timeout_ms: int = 5000,
        test_timeout_seconds: int = 30,
        sequence_counter: int = 0,
    ) -> None:
        self.request = request
        self.evidence_dir = evidence_dir
        self.evidence_dir.mkdir(parents=True, exist_ok=True)
        self.step_timeout_ms = step_timeout_ms
        self.test_timeout_seconds = test_timeout_seconds
        self.transition_verifier = TransitionVerifier(base_url=self.request.url, default_timeout_ms=self.step_timeout_ms)
        self.discovered_pages: list[PageSnapshot] = []
        self._known_page_urls: set[str] = set()
        self._sequence_counter = sequence_counter
        # Asked before each test. A running test is never cut off.
        self.should_stop: Callable[[], bool] = lambda: False

    def _keep_trace(self, context: Any, path: Path, test: TestCase, note: str) -> None:
        """Save the recording of a test that did not pass, without the password it typed and the session it was given."""
        try:
            context.tracing.stop(path=str(path))
            if clean_recording(path, self.request.secrets()):
                test.evidence.append(Evidence("trace", str(path), note))
        except Exception:
            pass

    def execute_suite(self, test_cases: list[TestCase], browser: Any = None) -> list[TestCase]:
        """Execute all test cases in the suite using an isolated browser context per test."""
        if not test_cases:
            return []

        # If a Playwright browser instance is provided, use it; otherwise create one
        should_close_browser = False
        pw_instance = None
        if browser is None or not hasattr(browser, "new_context"):
            try:
                from playwright.sync_api import sync_playwright
                pw_instance = sync_playwright().start()
                browser = start_browser(pw_instance.chromium, self.request.url, self.request.headless)
                should_close_browser = True
            except Exception as exc:
                if pw_instance:
                    pw_instance.stop()  # Left open, it would keep every later step of this run from starting a browser.
                for tc in test_cases:
                    if tc.status not in ("blocked", "skipped"):
                        tc.mark_error(f"Playwright browser could not be launched ({type(exc).__name__}: {str(exc)})")
                return test_cases

        try:
            for tc in test_cases:
                if self.should_stop():
                    break
                # If test is already blocked (e.g. missing credentials), do not execute actions
                if tc.status in ("blocked", "skipped"):
                    tc.start_time = datetime.now(timezone.utc).isoformat()
                    continue

                # Category-level authorization check:
                # Disallow unauthorized mutation workflows or permanently prohibited categories
                if not is_workflow_mutation_authorized(self.request, self.request.url, tc.category):
                    has_mutations = any(
                        getattr(a, "action", "").lower() in {"click", "fill", "select", "check", "uncheck", "submit"}
                        for a in getattr(tc, "actions", [])
                    )
                    cat_norm = re.sub(r"[\s\-_]+", "_", str(tc.category or "").strip().lower())
                    is_permanently_blocked_cat = any(
                        term in cat_norm for term in [
                            "payment", "checkout_purchase", "real_payment", "external_notify",
                            "order_completion", "payment_submission", "sms", "email", "webhook",
                            "checkout", "purchase", "notification", "pay", "buy", "place_order"
                        ]
                    )
                    if has_mutations or is_permanently_blocked_cat:
                        tc.start_time = datetime.now(timezone.utc).isoformat()
                        tc.mark_blocked(f"Workflow category '{tc.category}' is not authorized for execution on '{self.request.url}'.")
                        continue

                self._execute_single_test(tc, browser)
        finally:
            if should_close_browser:
                try:
                    browser.close()
                except Exception:
                    pass
                if pw_instance:
                    try:
                        pw_instance.stop()
                    except Exception:
                        pass

        return test_cases

    def _execute_single_test(
        self,
        test: TestCase,
        browser: Any,
        execution_id: str | None = None,
        is_replay: bool = False,
    ) -> None:
        """Execute a single test case with complete context isolation and error capture."""
        test.status = "running"
        test.start_time = datetime.now(timezone.utc).isoformat()
        t0 = time.perf_counter()

        current_run_id = getattr(test, "run_id", "") or getattr(self.request, "run_id", "")
        if not current_run_id or current_run_id == "default":
            current_run_id = f"run_{uuid4().hex[:12]}"
            test.run_id = current_run_id

        current_retry = int(getattr(test, "retry_count", 0) or 0)
        if execution_id:
            current_exec_id = execution_id
        elif is_replay and getattr(test, "execution_id", ""):
            current_exec_id = getattr(test, "execution_id", "")
        else:
            current_exec_id = f"exec_{test.id}_r{current_retry}_{uuid4().hex[:6]}"
        test.execution_id = current_exec_id

        console_errors: list[str] = []
        network_errors: list[str] = []

        context = None
        page = None
        try:
            # Requests, redirects, pop-ups and WebSockets of the test stay on the tested website.
            session = open_guarded(browser, self.request, {"viewport": {"width": 1440, "height": 900}, "ignore_https_errors": True}, allow_passive=False)
            context, page, guard = session.context, session.page, session.guard
            guard.purposes = (SIGN_IN, SIGN_OUT) if any(_SIGNS_OUT.search(f"{a.selector} {a.value}") for a in test.actions) else (SIGN_IN,)
            # Start tracing for failure debugging
            trace_path = self.evidence_dir / f"{test.id}_trace.zip"
            context.tracing.start(screenshots=True, snapshots=True, sources=False)
            page.set_default_timeout(self.step_timeout_ms)

            # Listen for console errors & warnings
            page.on("console", lambda msg: console_errors.append(f"[{msg.type}] {msg.text}") if msg.type in ("error", "warning") and not guard.explains(msg.text) else None)

            # Listen for failed same-origin network requests
            def _on_response(resp):
                try:
                    if resp.status >= 400 and same_origin(resp.url, self.request.url):
                        network_errors.append(f"{resp.request.method} {resp.url} -> HTTP {resp.status}")
                except Exception:
                    pass

            def _on_req_failed(req):
                try:
                    if same_origin(req.url, self.request.url) and req.url not in guard.refused:
                        network_errors.append(f"{req.method} {req.url} -> {req.failure}")
                except Exception:
                    pass

            page.on("response", _on_response)
            page.on("requestfailed", _on_req_failed)

            # Execute actions in sequential order
            action_failed = False
            session_authenticated = False
            context_vars: dict[str, str] = {}
            test.step_results = []
            test.transition_verifications = []
            orig_pass = getattr(getattr(self.request, "credentials", None), "password", "")

            # Phase 6.4: Execute authenticated setup actions in the same context
            setup_actions = getattr(test, "setup_actions", None) or []
            if setup_actions:
                # Prevent duplicate login sequences if test actions already contain login
                already_has_login = any(
                    any(k in str(getattr(a, "selector", "")).lower() or k in str(getattr(a, "value", "")).lower() for k in ("input#email", "input#username", "loginbutton", "login-button"))
                    for a in test.actions
                )
                if not already_has_login:
                    for s_idx, s_action in enumerate(setup_actions, start=1):
                        s_action_obj = self._interpolate_action(s_action, context_vars)
                        s_desc = s_action_obj.description or f"Prerequisite Setup {s_idx}: {s_action_obj.action} on {s_action_obj.selector or s_action_obj.value}"
                        if orig_pass and orig_pass in s_desc:
                            s_desc = s_desc.replace(orig_pass, "[REDACTED]")
                        s_t0 = time.perf_counter()
                        try:
                            setup_context_tc = TestCase(
                                id=f"SETUP-{test.id}",
                                title="Prerequisite Setup",
                                category="form",
                            )
                            s_res = self._execute_action(page, s_action_obj, setup_context_tc, context_vars)
                            if isinstance(s_res, AssertionResult) and not s_res.passed:
                                s_err = f"Setup verification failed: {s_res.message}"
                                if orig_pass and orig_pass in s_err:
                                    s_err = s_err.replace(orig_pass, "[REDACTED]")
                                test.mark_blocked(f"Authentication setup failed: {s_err}")
                                action_failed = True
                                test.step_results.append(StepResult(
                                    step_number=len(test.step_results) + 1,
                                    description=s_desc,
                                    action=s_action_obj.action,
                                    expected_state=str(s_res.expected),
                                    actual_state=s_err,
                                    status="blocked",
                                    duration_ms=round((time.perf_counter() - s_t0) * 1000, 2),
                                ))
                                break
                            test.step_results.append(StepResult(
                                step_number=len(test.step_results) + 1,
                                description=s_desc,
                                action=s_action_obj.action,
                                expected_state="Setup step executed",
                                actual_state="Success",
                                status="passed",
                                duration_ms=round((time.perf_counter() - s_t0) * 1000, 2),
                            ))
                        except Exception as s_exc:
                            s_err = str(s_exc)
                            if orig_pass and orig_pass in s_err:
                                s_err = s_err.replace(orig_pass, "[REDACTED]")
                            test.mark_blocked(f"Authentication setup failed: {s_err}")
                            action_failed = True
                            test.step_results.append(StepResult(
                                step_number=len(test.step_results) + 1,
                                description=s_desc,
                                action=s_action_obj.action,
                                expected_state="Setup step executed",
                                actual_state=f"Failed: {s_err}",
                                status="blocked",
                                duration_ms=round((time.perf_counter() - s_t0) * 1000, 2),
                            ))
                            break

                    # Explicit post-setup authentication verification before protected actions execute
                    if not action_failed:
                        signal_name, verify_reason, err_alert_text = self._verify_session(page, context)
                        if not signal_name:
                            if orig_pass and orig_pass in verify_reason:
                                verify_reason = verify_reason.replace(orig_pass, "[REDACTED]")

                            if err_alert_text:
                                test.failure_diagnosis = "invalid_credentials"
                                test.mark_failed(f"Login failed: Invalid credentials alert displayed ({err_alert_text[:80]})")
                                action_failed = True
                                test.step_results.append(StepResult(
                                    step_number=len(test.step_results) + 1,
                                    description="Verify authenticated session",
                                    action="verify_auth",
                                    expected_state="Authenticated session established",
                                    actual_state=f"Login failed: Invalid credentials alert displayed ({err_alert_text[:80]})",
                                    status="failed",
                                    duration_ms=0.0,
                                ))
                            else:
                                test.failure_diagnosis = "uncertain_authentication"
                                test.mark_blocked(f"Authentication verification failed: {verify_reason}")
                                action_failed = True
                                test.step_results.append(StepResult(
                                    step_number=len(test.step_results) + 1,
                                    description="Verify authenticated session",
                                    action="verify_auth",
                                    expected_state="Authenticated session established",
                                    actual_state=f"Verification failed: {verify_reason}",
                                    status="blocked",
                                    duration_ms=0.0,
                                ))
                        else:
                            session_authenticated = True
                            test.step_results.append(StepResult(
                                step_number=len(test.step_results) + 1,
                                description="Verify authenticated session",
                                action="verify_auth",
                                expected_state="Authenticated session established",
                                actual_state=f"Authenticated session confirmed via {signal_name}",
                                status="passed",
                                duration_ms=0.0,
                            ))

            if not action_failed:
                acted = guard.mark()
                for step_idx, raw_action in enumerate(test.actions, start=1):
                    step_t0 = time.perf_counter()
                    action = self._interpolate_action(raw_action, context_vars)
                    step_desc = action.description or f"Step {step_idx}: {action.action} on {action.selector or action.value}"
                    if orig_pass and orig_pass in step_desc:
                        step_desc = step_desc.replace(orig_pass, "[REDACTED]")

                    step_status = "passed"
                    step_expected = action.expected or (f"Verify {action.selector} visible" if action.action == "assert_visible" else f"Execute {action.action}")
                    step_actual = ""
                    current_run_id = getattr(test, "run_id", "") or getattr(self.request, "run_id", "")
                    if not current_run_id or current_run_id == "default":
                        current_run_id = f"run_{uuid4().hex[:12]}"
                        test.run_id = current_run_id

                    current_retry = int(getattr(test, "retry_count", 0) or 0)
                    current_exec_id = getattr(test, "execution_id", "")
                    if not current_exec_id:
                        current_exec_id = f"exec_{test.id}_r{current_retry}_{uuid4().hex[:6]}"
                        test.execution_id = current_exec_id

                    step_attempt_id = f"{current_run_id}:{test.id}:{current_exec_id}:{step_idx}"

                    # Pre-action state snapshot for transition verification
                    source_state = None
                    if page:
                        try:
                            source_state = self.transition_verifier.capture_state(
                                page,
                                credentials=getattr(self.request, "credentials", None),
                                was_authenticated=session_authenticated,
                                context=context,
                                base_url=self.request.url,
                                current_action=action,
                            )
                        except Exception:
                            pass

                    if not action.action.lower().startswith("assert"):
                        acted = guard.mark()
                    try:
                        result = self._execute_step(page, action, test, context_vars, guard, acted)
                        if isinstance(result, AssertionResult):
                            test.assertion_results.append(result)
                            step_expected = str(result.expected)
                            step_actual = str(result.actual)
                            if not result.passed:
                                step_status = "failed"
                                test.mark_failed(result.message, f"Assertion failed: {result.message}")
                                action_failed = True
                        else:
                            step_actual = f"Completed {action.action} successfully"
                    except SafetyError as step_exc:
                        step_status = "blocked"
                        step_actual = f"Blocked: {str(step_exc)}"
                        test.mark_blocked(str(step_exc))
                        action_failed = True
                        src_id = source_state.get("node_id", "") if isinstance(source_state, dict) else str(source_state or "")
                        self._sequence_counter += 1
                        if getattr(test, "sequence_idx", None) is None:
                            test.sequence_idx = self._sequence_counter
                        test.transition_verifications.append(
                            TransitionVerificationResult(
                                source_state=src_id,
                                target_state=src_id,
                                action_type=action.action,
                                action_selector=action.selector or "",
                                status="blocked",
                                confidence=1.0,
                                evidence=[f"Blocked by safety policy: {str(step_exc)}"],
                                reason=str(step_exc),
                                step_index=step_idx,
                                transition_id=step_attempt_id,
                                attempt_id=step_attempt_id,
                                retry_count=current_retry,
                                run_id=current_run_id,
                                execution_id=current_exec_id,
                                sequence_idx=self._sequence_counter,
                            )
                        )
                    except Exception as step_exc:
                        step_status = "error"
                        step_actual = f"Error: {type(step_exc).__name__}: {str(step_exc)}"
                        test.mark_error(step_actual)
                        action_failed = True
                        src_id = source_state.get("node_id", "") if isinstance(source_state, dict) else str(source_state or "")
                        self._sequence_counter += 1
                        if getattr(test, "sequence_idx", None) is None:
                            test.sequence_idx = self._sequence_counter
                        test.transition_verifications.append(
                            TransitionVerificationResult(
                                source_state=src_id,
                                target_state=src_id,
                                action_type=action.action,
                                action_selector=action.selector or "",
                                status="failed",
                                confidence=1.0,
                                evidence=[f"Action execution threw exception: {type(step_exc).__name__}: {str(step_exc)}"],
                                reason=str(step_exc),
                                step_index=step_idx,
                                transition_id=step_attempt_id,
                                attempt_id=step_attempt_id,
                                retry_count=current_retry,
                                run_id=current_run_id,
                                execution_id=current_exec_id,
                                sequence_idx=self._sequence_counter,
                            )
                        )

                    # Post-action transition verification (if browser is active and action did not raise error)
                    if page and not action_failed:
                        try:
                            exp_target_url = getattr(action, "expected_route", "") or (
                                action.value if action.action == "navigate" else ""
                            )
                            exp_postconditions = getattr(action, "postconditions", None) or getattr(action, "expected_postconditions", None)
                            if not exp_postconditions and action.expected and not str(action.action).startswith("assert_"):
                                exp_str = str(action.expected).strip()
                                if any(exp_str.startswith(pfx) for pfx in ("element_visible:", "element_hidden:", "text_visible:", "url:", "auth_status:", "route:")) or exp_str in ("dialog_open", "dialog_closed", "banner_present", "banner_closed", "cart_non_empty", "cart_empty", "search_active"):
                                    exp_postconditions = [exp_str]

                            trans_verif = self.transition_verifier.verify_transition(
                                source_state=source_state or {},
                                action=action,
                                page=page,
                                expected_target_url=exp_target_url,
                                expected_postconditions=exp_postconditions,
                                credentials=getattr(self.request, "credentials", None),
                                was_authenticated=session_authenticated,
                                context=context,
                                base_url=self.request.url,
                            )
                            self._sequence_counter += 1
                            if getattr(test, "sequence_idx", None) is None:
                                test.sequence_idx = self._sequence_counter
                            trans_verif.step_index = step_idx
                            trans_verif.transition_id = step_attempt_id
                            trans_verif.attempt_id = step_attempt_id
                            trans_verif.retry_count = current_retry
                            trans_verif.run_id = current_run_id
                            trans_verif.execution_id = current_exec_id
                            trans_verif.sequence_idx = self._sequence_counter
                            test.transition_verifications.append(trans_verif)

                            has_explicit_expectations = bool(
                                exp_target_url
                                or exp_postconditions
                                or getattr(action, "expected_state", None)
                            )
                            if trans_verif.status == TransitionStatus.FAILED and has_explicit_expectations and step_status == "passed":
                                step_status = "failed"
                                step_actual = f"Transition failed: {trans_verif.reason}"
                                test.mark_failed(f"State transition verification failed: {trans_verif.reason}")
                                action_failed = True
                        except Exception as tv_exc:
                            src_id = source_state.get("node_id", "") if isinstance(source_state, dict) else str(source_state or "")
                            self._sequence_counter += 1
                            if getattr(test, "sequence_idx", None) is None:
                                test.sequence_idx = self._sequence_counter
                            test.transition_verifications.append(
                                TransitionVerificationResult(
                                    source_state=src_id,
                                    target_state=src_id,
                                    action_type=action.action,
                                    action_selector=action.selector or "",
                                    status="inconclusive",
                                    confidence=0.5,
                                    evidence=[f"Transition verification observation exception: {tv_exc}"],
                                    reason=str(tv_exc),
                                    step_index=step_idx,
                                    transition_id=step_attempt_id,
                                    attempt_id=step_attempt_id,
                                    retry_count=current_retry,
                                    run_id=current_run_id,
                                    execution_id=current_exec_id,
                                    sequence_idx=self._sequence_counter,
                                )
                            )

                    step_duration_ms = round((time.perf_counter() - step_t0) * 1000, 2)
                    test.step_results.append(StepResult(
                        step_number=step_idx,
                        description=step_desc,
                        action=action.action,
                        expected_state=step_expected,
                        actual_state=step_actual,
                        status=step_status,
                        duration_ms=step_duration_ms,
                    ))

                    if action_failed:
                        break

                    # Mid-execution session expiration check for authenticated tests
                    if session_authenticated:
                        is_expired, exp_reason = detect_session_expiration(
                            page,
                            credentials=getattr(self.request, "credentials", None),
                            was_authenticated=True,
                            current_action=action,
                            test_case=test,
                        )
                        if is_expired:
                            test.failure_diagnosis = "session_expired"
                            test.mark_failed(f"Session expired during test execution: {exp_reason}")
                            action_failed = True
                            test.step_results.append(StepResult(
                                step_number=len(test.step_results) + 1,
                                description="Verify active authenticated session",
                                action="check_session",
                                expected_state="Authenticated session remains active",
                                actual_state=f"Session expired: {exp_reason}",
                                status="failed",
                                duration_ms=0.0,
                            ))
                            break

            # Evaluate overall test result if no assertion directly failed
            if not action_failed:
                if not test.assertion_results:
                    if test.id.startswith("SETUP-"):
                        test.mark_passed("Prerequisite setup completed successfully.")
                    else:
                        test.mark_error("Test did not execute any assertions to verify behavior.")
                elif all(ar.passed for ar in test.assertion_results):
                    passed_count = len(test.assertion_results)
                    test.mark_passed(f"All {passed_count} assertions verified successfully.")
                else:
                    first_fail = next(ar for ar in test.assertion_results if not ar.passed)
                    test.mark_failed(first_fail.message, f"Assertion failed: {first_fail.message}")

            # Incremental discovery: snapshot visited page if it hasn't been discovered yet
            if page:
                try:
                    curr_url = getattr(page, "url", "") or getattr(test, "page_url", "")
                    if curr_url and same_origin(curr_url, self.request.url):
                        norm_curr = canonical_state_url(curr_url, self.request.url)
                        if norm_curr and norm_curr not in self._known_page_urls:
                            self._known_page_urls.add(norm_curr)
                            self._dismiss_overlays(page)
                            dom = page.evaluate(_DOM_EVAL)
                            snap = PageSnapshot(
                                url=norm_curr,
                                title=page.title() or norm_curr,
                                status=200,
                                interactive_elements=list(dom.get("interactiveElements", []) or []),
                                links=list(dom.get("links", []) or []),
                                forms=int(dom.get("forms", 0)),
                                buttons=int(dom.get("buttons", 0)),
                            )
                            test.discovered_pages.append(snap)
                            self.discovered_pages.append(snap)
                except Exception:
                    pass

            # Capture failure evidence if test failed or errored
            if test.status in ("failed", "error") and not test.failure_diagnosis:
                if page:
                    try:
                        test.page_url = page.url or test.page_url
                    except Exception:
                        pass
                screenshot_file = self.evidence_dir / f"{test.id}_failure.png"
                try:
                    page.screenshot(path=str(screenshot_file), full_page=True)
                    test.evidence.append(Evidence("screenshot", str(screenshot_file), f"Failure screenshot for {test.id}"))
                except Exception:
                    pass
                self._keep_trace(context, trace_path, test, f"Playwright trace for {test.id}")
            else:
                try:
                    context.tracing.stop()
                except Exception:
                    pass

        except Exception as exc:
            err_msg = f"{type(exc).__name__}: {str(exc)}"
            test.mark_error(err_msg)
            # Capture failure evidence on error
            if page and context:
                try:
                    test.page_url = page.url or test.page_url
                except Exception:
                    pass
                try:
                    err_screenshot = self.evidence_dir / f"{test.id}_error.png"
                    page.screenshot(path=str(err_screenshot), full_page=True)
                    test.evidence.append(Evidence("screenshot", str(err_screenshot), f"Execution error snapshot for {test.id}"))
                except Exception:
                    pass
                self._keep_trace(context, self.evidence_dir / f"{test.id}_trace.zip", test, "Execution error trace")

        finally:
            # Phase 3: Post-test state cleanup execution (skipped for safety-blocked tests)
            cleanup_actions = getattr(test, "cleanup_actions", None) or []
            if page and context and cleanup_actions and test.status != "blocked":
                c_t0 = time.perf_counter()
                try:
                    for c_idx, c_act in enumerate(cleanup_actions, start=1):
                        self._execute_action(page, c_act, test)
                    test.step_results.append(StepResult(
                        step_number=len(test.step_results) + 1,
                        description="Post-test state cleanup",
                        action="cleanup",
                        expected_state="Clean isolated state restored",
                        actual_state="Cleanup executed successfully",
                        status="passed",
                        duration_ms=round((time.perf_counter() - c_t0) * 1000, 2),
                    ))
                except Exception as c_exc:
                    c_err = f"Cleanup failed: {type(c_exc).__name__}: {str(c_exc)}"
                    test.cleanup_error = c_err
                    test.step_results.append(StepResult(
                        step_number=len(test.step_results) + 1,
                        description="Post-test state cleanup",
                        action="cleanup",
                        expected_state="Clean isolated state restored",
                        actual_state=c_err,
                        status="error",
                        duration_ms=round((time.perf_counter() - c_t0) * 1000, 2),
                    ))

            # Phase 6: Synthesize structured failure diagnosis
            if test.status in ("failed", "error") and not test.failure_diagnosis:
                diag_parts = []
                if test.failure_reason:
                    diag_parts.append(f"Assertion: {test.failure_reason}")
                if console_errors:
                    diag_parts.append(f"Console errors ({len(console_errors)}): {'; '.join(console_errors[:2])}")
                if network_errors:
                    diag_parts.append(f"Failed requests ({len(network_errors)}): {'; '.join(network_errors[:2])}")
                if test.page_url:
                    diag_parts.append(f"URL: {test.page_url}")
                test.failure_diagnosis = " | ".join(diag_parts)

            elapsed_ms = (time.perf_counter() - t0) * 1000
            test.duration_ms = round(elapsed_ms, 2)
            test.console_errors = console_errors[:20]
            test.network_errors = network_errors[:20]
            if context:
                try:
                    context.close()
                except Exception:
                    pass

    @staticmethod
    def _read_until(page: Any, read: Callable[[], Any], fits: Callable[[Any], Any], timeout_ms: float) -> Any:
        """Read something until it fits or the time is over, because a page follows a click only when its server has answered."""
        ends = time.monotonic() + timeout_ms / 1000
        value = read()
        for _ in range(int(timeout_ms) // 100):
            if fits(value) or time.monotonic() >= ends:
                break
            page.wait_for_timeout(100)
            value = read()
        return value

    def _verify_session(self, page: Any, context: Any) -> tuple[str, str, str]:
        """What confirms the sign-in of a setup. Otherwise why nothing does, and what the website says about it."""
        def look() -> tuple[str | None, str, str]:
            signal, reason = self._session_signal(page, context)
            return signal, reason, "" if signal else self._sign_in_refusal(page)

        signal, reason, refusal = self._read_until(page, look, lambda seen: seen[0] != "" or seen[2], self.step_timeout_ms)
        return signal or "", reason, refusal

    def _session_signal(self, page: Any, context: Any) -> tuple[str | None, str]:
        """What shows that somebody is signed in, or why it cannot be seen. None: with this configuration it never can.

        Precedence: 1. authenticated_selector (element) 2. authenticated_url (route or SPA fragment)
        3. session_cookie_name (cookie) 4. auth_token_key (localStorage or sessionStorage)
        """
        creds = getattr(self.request, "credentials", None)
        auth_sel, auth_url, session_cookie, auth_token_key = (
            getattr(creds, name, "") for name in ("authenticated_selector", "authenticated_url", "session_cookie_name", "auth_token_key")
        )
        if auth_sel:
            if is_generic_auth_selector(auth_sel):
                return None, f"Configured authenticated selector '{auth_sel}' is a generic page element and cannot prove authenticated state."
            try:
                visible = page.locator(auth_sel).first.is_visible(timeout=2000)
            except Exception as exc:
                return "", f"Failed to check authenticated selector '{auth_sel}': {exc}"
            return (f"selector '{auth_sel}'", "") if visible else ("", f"Configured authenticated selector '{auth_sel}' is not visible.")
        if auth_url:
            valid, reason = _is_valid_authenticated_url(auth_url, getattr(page, "url", "") or "")
            return (f"route '{auth_url}'", "") if valid else ("", reason)
        if session_cookie:
            try:
                cookies = context.cookies() if context else []
            except Exception as exc:
                return "", f"Failed to check session cookie '{session_cookie}': {exc}"
            if any(cookie.get("name") == session_cookie and cookie.get("value") for cookie in cookies):
                return f"cookie '{session_cookie}'", ""
            return "", f"Session cookie '{session_cookie}' not found in browser context."
        if auth_token_key:
            try:
                stored = page.evaluate("""(key) => {
                    try {
                        const ls = window.localStorage ? window.localStorage.getItem(key) : null;
                        const ss = window.sessionStorage ? window.sessionStorage.getItem(key) : null;
                        const str = String(ls || ss || '').trim();
                        if (!str || str === 'null' || str === 'undefined' || str === '""' || str === '{}') {
                            return { found: false, source: null };
                        }
                        return { found: true, source: ls ? 'localStorage' : 'sessionStorage' };
                    } catch (e) {
                        return { error: String(e) };
                    }
                }""", auth_token_key)
            except Exception as exc:
                return "", f"Failed to check Web Storage token key '{auth_token_key}': {exc}"
            stored = stored if isinstance(stored, dict) else {}
            if stored.get("found"):
                return f"{stored.get('source', 'Web Storage')} key '{auth_token_key}'", ""
            if stored.get("error"):
                return "", f"Web Storage access error for key '{auth_token_key}': {stored['error']}"
            return "", f"Token key '{auth_token_key}' not found or empty in localStorage and sessionStorage."
        return None, "Authentication verification signal missing: configure authenticated_selector, authenticated_url, session_cookie_name, or auth_token_key on credentials to verify authenticated session safely."

    @staticmethod
    def _sign_in_refusal(page: Any) -> str:
        """The message with which the page refuses a user name or a password."""
        for selector in AUTH_ERROR_SELECTORS:
            try:
                message = page.locator(selector).first
                shown = message.text_content(timeout=500) if message.is_visible(timeout=500) is True else ""
            except Exception:
                continue
            words = shown.strip().lower() if isinstance(shown, str) else ""
            if any(keyword in words for keyword in INVALID_CREDENTIALS_KEYWORDS):
                return words
        return ""

    def _dismiss_overlays(self, page: Any) -> None:
        """Dismiss common SPA welcome modals and cookie banners (e.g. Juice Shop dialogs)."""
        overlay_selectors = [
            "button[aria-label*='Close Welcome Banner' i]",
            "button.close-dialog:has-text('Dismiss')",
            "button:has-text('Dismiss')",
            "a.cc-btn.cc-dismiss",
            "a[aria-label*='dismiss cookie message' i]",
            "a:has-text('Me want it!')",
            "button:has-text('Me want it!')",
        ]
        for sel in overlay_selectors:
            try:
                loc = page.locator(sel)
                if loc.count() > 0:
                    vis = loc.locator("visible=true")
                    target = vis.first if vis.count() > 0 else loc.first
                    if target.is_visible(timeout=250):
                        target.click(timeout=800)
            except Exception:
                pass

    def _resolve_locator(self, page: Any, action: FunctionalAction) -> Any:
        """Resolve a locator with safe fallbacks and handle locator ambiguity."""
        by = action.by.lower()
        sel = action.selector
        val = action.value

        if by == "role":
            loc = page.get_by_role(sel, name=val or None)
        elif by == "label":
            loc = page.get_by_label(sel)
        elif by == "placeholder":
            loc = page.get_by_placeholder(sel)
        elif by == "text":
            loc = page.get_by_text(sel)
        elif by == "test_id":
            loc = page.get_by_test_id(sel)
        else:
            # Default to css/xpath locator
            loc = page.locator(sel)

        # Ambiguity resolution:
        # If asserting count, keep multi-match locator as-is.
        # Otherwise, if multiple elements match, prefer visible element over hidden ones
        if action.action.lower() != "assert_count":
            try:
                cnt = loc.count()
                if cnt > 1:
                    visible_loc = loc.locator("visible=true")
                    vis_count = visible_loc.count()
                    if vis_count == 1:
                        loc = visible_loc
                    elif vis_count > 1:
                        loc = visible_loc.first
                    else:
                        loc = loc.first
            except Exception:
                pass

        return loc

    def _interpolate_action(self, action: FunctionalAction, context_vars: dict[str, str]) -> FunctionalAction:
        """Substitute dynamic variables like {product_name} or {product_price} into action fields."""
        if not context_vars:
            return action

        def _sub(val: str) -> str:
            if not val or "{" not in val:
                return val
            res = val
            for k, v in context_vars.items():
                res = res.replace(f"{{{k}}}", str(v))
            return res

        return FunctionalAction(
            action=action.action,
            selector=_sub(action.selector),
            by=action.by,
            value=_sub(action.value),
            expected=_sub(action.expected),
            timeout_ms=action.timeout_ms,
            optional=action.optional,
            attribute_name=action.attribute_name,
            expected_status=action.expected_status,
            description=_sub(action.description),
        )

    def _validate_action_safety(self, action: FunctionalAction, test: TestCase) -> None:
        """Validate safety invariants immediately before executing each action at runtime.

        Enforces:
        - Action type is allowed
        - No dangerous code patterns or script injection
        - Permanent payment, purchase-completion, and external-notification restrictions
        - Mutation authorization for the workflow category and target
        - Navigation origin restrictions
        """
        # 1. Action type validation
        if not action.action or action.action.lower() not in ALLOWED_ACTIONS:
            raise SafetyError(f"Action '{action.action}' is not in allowed actions list.")

        # 2. Script injection and dangerous code patterns
        for val in (action.selector, action.value, action.expected, action.description):
            if val and isinstance(val, str) and any(re.search(pat, val, re.IGNORECASE) for pat in DANGER_PATTERNS):
                raise SafetyError(f"Action payload contains forbidden security pattern: {val}")

        # 3. Permanent payment, purchase-completion, and external-notification restrictions
        if is_dangerous_consequential_action(action):
            raise SafetyError(
                f"Consequential action '{action.action}' on '{action.selector or action.value}' blocked by safety policy."
            )

        # 4. Mutation authorization for mutating actions
        mutating_actions = {"click", "fill", "select", "check", "uncheck", "submit"}
        if action.action.lower() in mutating_actions:
            category = getattr(test, "category", "") or ""
            if not is_workflow_mutation_authorized(self.request, self.request.url, category):
                raise SafetyError(
                    f"Mutation action '{action.action}' not authorized for category '{category}' on target '{self.request.url}'."
                )

        # 5. Navigation target safety
        if action.action.lower() == "navigate":
            target = action.selector or action.value
            if not target:
                raise SafetyError("Navigation action missing target URL.")
            if target.startswith(("/", "#")):
                full_url = urljoin(self.request.url, target)
            else:
                full_url = target
            if not same_origin(full_url, self.request.url):
                raise SafetyError(f"Navigation to external origin {full_url} blocked by safety policy.")

    def _execute_step(self, page: Any, action: FunctionalAction, test: TestCase, context_vars: dict[str, str], guard: Any, acted: int) -> AssertionResult | None:
        """Execute an action. What went wrong after a safety rule refused a request counts as blocked: it says nothing about the website."""
        try:
            result, problem = self._execute_action(page, action, test, context_vars), None
        except (SafetyError, ConnectionRefusedError):
            raise
        except Exception as exc:
            result, problem = None, exc
        if problem or (isinstance(result, AssertionResult) and not result.passed):
            refused = guard.prevented_since(acted)
            if refused:
                raise SafetyError(f"The result cannot be judged, because a request was refused: {refused}") from problem
        if problem:
            raise problem
        return result

    def _execute_action(self, page: Any, action: FunctionalAction, test: TestCase, context_vars: dict[str, str] | None = None) -> AssertionResult | None:
        """Execute a single declarative action with appropriate timeout and state waiting."""
        self._validate_action_safety(action, test)

        timeout = action.timeout_ms or self.step_timeout_ms
        act = action.action.lower()

        if act == "navigate":
            target = action.selector or action.value
            # Resolve relative routes against target base
            if target.startswith(("/", "#")):
                full_url = urljoin(self.request.url, target)
            else:
                full_url = target

            # Enforce target origin safety
            if not same_origin(full_url, self.request.url):
                raise SafetyError(f"Navigation to external origin {full_url} blocked by safety policy.")

            test.page_url = full_url
            try:
                page.goto(full_url, wait_until="domcontentloaded", timeout=timeout)
                # Verify final landing URL did not land on disallowed origin
                current_page_url = getattr(page, "url", None)
                if isinstance(current_page_url, str) and current_page_url and not same_origin(current_page_url, self.request.url):
                    raise SafetyError(f"Navigation redirected to disallowed origin: {current_page_url}")

                # Wait briefly for client-side routing and dismiss blocking banners
                try:
                    page.wait_for_load_state("networkidle", timeout=1500)
                except Exception:
                    pass
                self._dismiss_overlays(page)
            except SafetyError:
                raise
            except Exception as exc:
                if "net::ERR_BLOCKED_BY_CLIENT" in str(exc) or "blockedbyclient" in str(exc).lower():
                    raise SafetyError("Navigation blocked by safety policy (cross-origin redirect rejected).")
                # Distinguish target unreachable from other errors
                if "net::ERR_CONNECTION_REFUSED" in str(exc) or "ECONNREFUSED" in str(exc):
                    raise ConnectionRefusedError(f"Connection refused at {full_url} (target server unavailable).")
                raise

            return None

        elif act == "click":
            self._dismiss_overlays(page)
            loc = self._resolve_locator(page, action)
            if action.optional:
                try:
                    if loc.is_visible(timeout=800):
                        loc.click(timeout=timeout)
                        self._dismiss_overlays(page)
                except Exception:
                    pass
            else:
                loc.wait_for(state="visible", timeout=timeout)
                try:
                    loc.click(timeout=timeout)
                except Exception as exc:
                    if "intercepts pointer events" in str(exc) or "is not visible" in str(exc):
                        self._dismiss_overlays(page)
                        loc.click(timeout=timeout)
                    else:
                        raise
                self._dismiss_overlays(page)
            return None

        elif act == "fill":
            self._dismiss_overlays(page)
            loc = self._resolve_locator(page, action)
            loc.wait_for(state="visible", timeout=timeout)
            try:
                loc.fill(action.value, timeout=timeout)
            except Exception as exc:
                if "intercepts pointer events" in str(exc):
                    self._dismiss_overlays(page)
                    loc.fill(action.value, timeout=timeout)
                else:
                    raise
            return None

        elif act == "select":
            loc = self._resolve_locator(page, action)
            loc.select_option(action.value, timeout=timeout)
            return None

        elif act == "check":
            loc = self._resolve_locator(page, action)
            loc.check(timeout=timeout)
            return None

        elif act == "uncheck":
            loc = self._resolve_locator(page, action)
            loc.uncheck(timeout=timeout)
            return None

        elif act == "submit":
            self._dismiss_overlays(page)
            loc = self._resolve_locator(page, action)
            try:
                loc.press("Enter", timeout=timeout)
            except Exception:
                loc.click(timeout=timeout)
            try:
                page.wait_for_load_state("networkidle", timeout=1500)
            except Exception:
                pass
            self._dismiss_overlays(page)
            return None

        elif act == "wait_for":
            state = action.value or "visible"
            loc = self._resolve_locator(page, action)
            # Special handling for 'body' when CSS gives it 0 height in SPAs
            if action.selector.strip().lower() == "body" and state == "visible":
                try:
                    loc.wait_for(state="attached", timeout=timeout)
                    page.wait_for_function(
                        """() => {
                            const b = document.body;
                            if (!b) return false;
                            const rect = b.getBoundingClientRect();
                            if (rect.width > 0 && rect.height > 0) return true;
                            const app = document.querySelector('app-root, mat-sidenav-container, mat-toolbar, main, header, #root, #app');
                            if (app) {
                                const ar = app.getBoundingClientRect();
                                if (ar.width > 0 && ar.height > 0) return true;
                            }
                            return false;
                        }""",
                        timeout=timeout,
                    )
                except Exception:
                    loc.wait_for(state=state, timeout=timeout)
            else:
                loc.first.wait_for(state=state, timeout=timeout)
            return None

        elif act == "record_text":
            self._dismiss_overlays(page)
            loc = self._resolve_locator(page, action)
            loc.first.wait_for(state="visible", timeout=timeout)
            if action.attribute_name:
                raw_val = loc.first.get_attribute(action.attribute_name, timeout=timeout) or ""
            else:
                raw_val = loc.first.inner_text(timeout=timeout)
            cleaned_val = raw_val.strip()
            var_name = action.value or "recorded_text"
            if context_vars is not None:
                context_vars[var_name] = cleaned_val
            return None

        elif act == "solve_captcha":
            self._dismiss_overlays(page)
            loc = self._resolve_locator(page, action)
            loc.first.wait_for(state="visible", timeout=timeout)
            eq_text = loc.first.inner_text(timeout=timeout) or ""
            # Clean string keeping only arithmetic characters and evaluate using safe AST parser
            clean_eq = re.sub(r"[^0-9+\-*/%(). ]", "", eq_text).strip()
            try:
                eval_res = safe_eval_arithmetic(clean_eq)
                ans = str(eval_res) if eval_res is not None else "0"
            except Exception:
                ans = "0"
            dest_selector = action.value or "#captchaControl"
            dest_loc = page.locator(dest_selector)
            dest_loc.first.wait_for(state="visible", timeout=timeout)
            dest_loc.first.fill(ans, timeout=timeout)
            return None

        # -------------------------------------------------------------------
        # Assertions
        # -------------------------------------------------------------------
        elif act == "assert_visible":
            loc = self._resolve_locator(page, action)
            try:
                loc.first.wait_for(state="visible", timeout=timeout)
                is_vis = True
            except Exception:
                is_vis = False

            # Special case for 'body' in SPAs with zero bounding box height
            if not is_vis and action.selector.strip().lower() == "body":
                try:
                    is_vis = page.evaluate("""() => {
                        const b = document.body;
                        if (!b) return false;
                        const cs = window.getComputedStyle(b);
                        if (cs.display === 'none' || cs.visibility === 'hidden' || cs.opacity === '0') return false;
                        const app = document.querySelector('app-root, mat-sidenav-container, mat-toolbar, main, header, #root, #app');
                        if (app) {
                            const ar = app.getBoundingClientRect();
                            const as = window.getComputedStyle(app);
                            return ar.width > 0 && ar.height > 0 && as.display !== 'none' && as.visibility !== 'hidden';
                        }
                        return false;
                    }""")
                except Exception:
                    is_vis = False

            return AssertionResult(
                name="assert_visible",
                assertion_type="assert_visible",
                expected=True,
                actual=is_vis,
                passed=is_vis,
                message=f"Element '{action.selector}' is visible" if is_vis else f"Element '{action.selector}' was not visible within {timeout}ms",
            )

        elif act == "assert_not_visible":
            loc = self._resolve_locator(page, action)

            def shown() -> bool:
                try:
                    return loc.first.is_visible(timeout=1000)
                except Exception:
                    return False

            is_vis = self._read_until(page, shown, lambda visible: not visible, timeout)
            passed = not is_vis
            return AssertionResult(
                name="assert_not_visible",
                assertion_type="assert_not_visible",
                expected=False,
                actual=is_vis,
                passed=passed,
                message=f"Element '{action.selector}' is hidden/absent" if passed else f"Element '{action.selector}' unexpectedly remained visible",
            )

        elif act == "assert_text":
            place = self._resolve_locator(page, action).first
            exp = action.expected.strip()
            num_exp = re.search(r"\d+\.\d+", exp)
            started = time.monotonic()
            try:
                place.wait_for(state="visible", timeout=timeout)
            except Exception:
                place = page.locator("body")

            def text() -> str:
                try:
                    return place.inner_text(timeout=1000)
                except Exception:
                    return ""

            def contains(shown_text: str) -> bool:
                return exp.lower() in shown_text.lower() or bool(num_exp and num_exp.group(0) in shown_text)

            actual_text = self._read_until(page, text, contains, timeout - (time.monotonic() - started) * 1000)
            passed = contains(actual_text)
            return AssertionResult(
                name="assert_text",
                assertion_type="assert_text",
                expected=action.expected,
                actual=actual_text[:200],
                passed=passed,
                message=f"Expected text '{action.expected}' was found" if passed else f"Expected text '{action.expected}' not found in actual text: '{actual_text[:100]}...'",
            )

        elif act == "assert_url":
            expected_url = action.expected
            current_url = self._read_until(page, lambda: page.url or "", lambda url: expected_url in url, timeout)
            passed = expected_url in current_url
            return AssertionResult(
                name="assert_url",
                assertion_type="assert_url",
                expected=expected_url,
                actual=current_url,
                passed=passed,
                message=f"Current URL matches expected '{expected_url}'" if passed else f"Expected URL '{expected_url}' not found in current URL '{current_url}'",
            )

        elif act == "assert_count":
            loc = self._resolve_locator(page, action)
            try:
                page.wait_for_timeout(350)
            except Exception:
                pass
            try:
                expected_count = int(action.expected or action.value or 0)
            except ValueError:
                expected_count = 0

            def count() -> int:
                try:
                    return loc.count()
                except Exception:
                    return 0

            actual_count = self._read_until(page, count, lambda number: number == expected_count, timeout)
            passed = (actual_count == expected_count)
            return AssertionResult(
                name="assert_count",
                assertion_type="assert_count",
                expected=expected_count,
                actual=actual_count,
                passed=passed,
                message=f"Locator count equals expected {expected_count}" if passed else f"Locator count {actual_count} does not match expected {expected_count}",
            )

        elif act == "assert_attribute":
            loc = self._resolve_locator(page, action)
            attr_name = (action.attribute_name or "value").lower()
            exp_str = str(action.expected or "").lower()

            def compare() -> tuple[str | None, bool]:
                """The present value of the attribute, and whether it is the expected one."""
                if attr_name == "value":
                    try:
                        actual_val = loc.input_value(timeout=timeout)
                    except Exception:
                        try:
                            actual_val = loc.get_attribute(attr_name, timeout=timeout)
                        except Exception:
                            actual_val = None
                else:
                    try:
                        actual_val = loc.get_attribute(attr_name, timeout=timeout)
                    except Exception:
                        actual_val = None

                if attr_name == "disabled":
                    try:
                        is_dis = loc.is_disabled(timeout=timeout)
                    except Exception:
                        is_dis = actual_val is not None and actual_val != "false"
                    if exp_str in ("true", "disabled", "1"):
                        return actual_val, is_dis or (actual_val is not None and actual_val != "false")
                    return actual_val, not is_dis and (actual_val is None or actual_val == "false")
                return actual_val, actual_val == action.expected

            actual_val, passed = self._read_until(page, compare, lambda seen: seen[1], timeout)
            return AssertionResult(
                name="assert_attribute",
                assertion_type="assert_attribute",
                expected=action.expected,
                actual=actual_val if actual_val is not None else ("disabled" if attr_name == "disabled" and passed else "null"),
                passed=passed,
                message=f"Attribute '{attr_name}' matched expected '{action.expected}'" if passed else f"Attribute '{attr_name}' was '{actual_val}', expected '{action.expected}'",
            )

        elif act == "assert_response":
            api_url = action.selector or action.value
            if api_url.startswith("/"):
                parsed = urlparse(self.request.url)
                api_url = f"{parsed.scheme}://{parsed.netloc}{api_url}"

            # Safety check: must be same origin
            if not same_origin(api_url, self.request.url):
                return AssertionResult(
                    name="assert_response",
                    assertion_type="assert_response",
                    expected=action.expected_status,
                    actual="BLOCKED",
                    passed=False,
                    message="Target API is outside approved origin scope.",
                )

            headers = {"User-Agent": "Autonomous-QA-Agent/1.0", "Accept": "application/json"}
            req = Request(api_url, headers=headers, method="GET")
            status_code = None
            response_body = ""
            try:
                local = leads_to_this_computer(self.request.url, self.request.run_id)
                with guarded_urlopen(req, timeout=timeout / 1000.0, allow_loopback=local, same_origin_only=True) as resp:
                    status_code = resp.status
                    response_body = resp.read().decode("utf-8", errors="replace")
            except HTTPError as err:
                status_code = err.code
                try:
                    response_body = err.read().decode("utf-8", errors="replace")
                except Exception:
                    pass
            except URLError as err:
                return AssertionResult(
                    name="assert_response",
                    assertion_type="assert_response",
                    expected=action.expected_status,
                    actual=str(err),
                    passed=False,
                    message=f"Network connection failed: {err.reason}",
                )
            except Exception as exc:
                return AssertionResult(
                    name="assert_response",
                    assertion_type="assert_response",
                    expected=action.expected_status,
                    actual=str(exc),
                    passed=False,
                    message=f"API request failed: {type(exc).__name__}",
                )

            status_passed = (status_code == action.expected_status)
            json_valid = True
            contract_details = []
            if status_passed and action.expected_status == 200:
                try:
                    parsed_data = json.loads(response_body)
                    if isinstance(parsed_data, dict):
                        if "data" in parsed_data:
                            contract_details.append(f"schema valid with {len(parsed_data['data'])} records")
                        else:
                            contract_details.append("valid JSON object")
                    elif isinstance(parsed_data, list):
                        contract_details.append(f"valid JSON array with {len(parsed_data)} items")
                except Exception:
                    json_valid = False
                    contract_details.append("response is not valid JSON")

            passed = status_passed and json_valid
            notes = f" ({', '.join(contract_details)})" if contract_details else ""
            return AssertionResult(
                name="assert_response",
                assertion_type="assert_response",
                expected=action.expected_status,
                actual=status_code,
                passed=passed,
                message=f"HTTP status code matches expected {action.expected_status}{notes}" if passed else f"HTTP status was {status_code}, expected {action.expected_status}{notes}",
            )

        return None
