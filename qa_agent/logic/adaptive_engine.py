"""Bounded Adaptive Execution and Evidence-Driven Replanning Engine (Phase 6.3).

This module implements the closed-loop adaptive testing orchestrator that:
1. Builds and maintains the interaction graph and coverage gaps.
2. Manages candidate pools and resolves setup prerequisites safely.
3. Evaluates candidates using the Phase 6.2 deterministic prioritizer.
4. Enforces strict pre-execution safety revalidation.
5. Executes selected tests through Playwright with isolated browser contexts.
6. Records and persists granular attempt-level evidence (TestExecutionAttempt).
7. Analyzes failures (transient infrastructure vs reproducible defects vs flakiness).
8. Updates coverage evidence, interaction graphs, and coverage gaps after each attempt.
9. Dynamically generates follow-up tests when newly observed transitions warrant them.
10. Strictly enforces configurable hard budgets (iterations, tests, time, actions, attempts/sig).
11. Collects rich adaptive telemetry and records explicit termination reasons.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
import math
from pathlib import Path
import re
import time
from typing import Any, Callable
from urllib.parse import urljoin, urlparse
from uuid import uuid4

from qa_agent.core.models import (
    AdaptiveExecutionConfig,
    AssertionResult,
    CoverageGap,
    FunctionalAction,
    InteractionEdge,
    InteractionNode,
    PrioritizationScore,
    RunRequest,
    RunResult,
    StepResult,
    TestCase,
    TestExecutionAttempt,
    compute_test_signature,
)
from qa_agent.core.database import (
    get_test_execution_history,
    save_prioritization_scores,
    save_test_execution_attempt,
)
from qa_agent.logic.adaptive_prioritizer import (
    PrioritizationConfig,
    PrioritizedCandidate,
    prioritize_test_cases,
)
from qa_agent.logic.coverage import (
    STATUS_PRECEDENCE,
    analyze_coverage,
    analyze_coverage_gaps,
    build_interaction_graph,
    calculate_coverage_metrics,
    canonical_state_url,
    extract_stable_element_id,
    generate_risk_based_tests,
)
from qa_agent.logic.functional_planner import (
    ALLOWED_ACTIONS,
    DANGER_PATTERNS,
    is_dangerous_consequential_action,
    validate_functional_action,
    validate_functional_test_case,
)
from qa_agent.logic.safety import is_workflow_mutation_authorized, same_origin


# ---------------------------------------------------------------------------
# Transient Infrastructure vs Application Defect Classification
# ---------------------------------------------------------------------------

TRANSIENT_INFRASTRUCTURE_PATTERNS: tuple[str, ...] = (
    r"timeout",
    r"timed out",
    r"connection refused",
    r"connection reset",
    r"econnreset",
    r"econnrefused",
    r"target closed",
    r"browser disconnected",
    r"disconnected",
    r"net::err_",
    r"http 502",
    r"http 503",
    r"http 504",
    r"502 bad gateway",
    r"503 service unavailable",
    r"504 gateway timeout",
    r"navigation failed",
)


def classify_test_outcome(test_case: TestCase) -> str:
    """Classify test execution outcome into a standardized category.

    Returns:
        One of: 'passed', 'transient_infrastructure', 'reproducible_application_failure',
                'blocked', 'error'.
    """
    status = (test_case.status or "passed").lower()
    if status == "passed":
        return "passed"
    if status == "blocked":
        return "blocked"

    # Inspect failure reason, diagnosis, console errors, and network errors
    combined_err = " ".join([
        getattr(test_case, "failure_reason", "") or "",
        getattr(test_case, "failure_diagnosis", "") or "",
        " ".join(getattr(test_case, "console_errors", []) or []),
        " ".join(getattr(test_case, "network_errors", []) or []),
    ]).lower()

    if any(re.search(pat, combined_err) for pat in TRANSIENT_INFRASTRUCTURE_PATTERNS):
        return "transient_infrastructure"

    # If any concrete assertion failed, it's a reproducible application defect
    assertions = getattr(test_case, "assertion_results", []) or []
    if any(not ar.passed for ar in assertions):
        return "reproducible_application_failure"

    if status == "failed":
        return "reproducible_application_failure"
    return "error"


def _classify_single_attempt_kind(a: TestExecutionAttempt) -> str:
    """Classify the diagnostic kind of a single attempt.
    Returns one of: 'assertion_failure', 'infrastructure_failure', 'setup_failure', 'safety_block'.
    """
    status = getattr(a, "status", "")
    reasons = []
    if getattr(a, "failure_reason", None):
        reasons.append(str(a.failure_reason))
    if getattr(a, "failure_diagnosis", None):
        reasons.append(str(a.failure_diagnosis))
    text = " ".join(reasons).lower()

    if status == "blocked":
        if any(k in text for k in ("setup", "prerequisite", "credential")):
            return "setup_failure"
        return "safety_block"

    # For executed attempts with failed / error status:
    # 1. Check for infrastructure failures (timeouts, network disconnects, browser crashes)
    is_infra = any(re.search(pat, text) for pat in TRANSIENT_INFRASTRUCTURE_PATTERNS) or any(
        k in text for k in (
            "timeout", "navigation timeout", "browser unavailable", "net::",
            "connection", "disconnected", "econnrefused", "target closed",
            "context closed", "browser disconnected", "connection refused",
        )
    )
    if is_infra:
        return "infrastructure_failure"

    # 2. Check for setup failure
    if any(k in text for k in ("setup failed", "prerequisite setup")):
        return "setup_failure"

    # 3. Check for assertion failures:
    has_failed_assertion = any(
        not getattr(ar, "passed", True) for ar in (getattr(a, "assertion_results", []) or [])
    )
    if has_failed_assertion or status == "failed" or any(k in text for k in ("assert", "expect", "mismatch")):
        return "assertion_failure"

    return "infrastructure_failure" if status == "error" else "assertion_failure"


def classify_test_outcomes(
    attempts: list[TestExecutionAttempt],
    current_application_name: str = "",
) -> tuple[
    list[str],
    list[str],
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
]:
    """Aggregate attempts per test signature into explicit outcome classifications.

    Classifications:
    - passed: all attempts passed
    - reproducible failure: >= 2 qualifying application execution failures
    - flaky: inconsistent outcomes (at least one pass and at least one failure/error)
    - blocked: all attempts blocked by safety or missing prerequisite
    - infrastructure_failure: consecutive infrastructure/browser timeouts (not application defect)
    - setup_failure: attempts failed during prerequisite setup
    - inconclusive: single failure or ambiguous evidence insufficient to prove defect reproducibility
    """
    attempts_by_sig: dict[str, list[TestExecutionAttempt]] = defaultdict(list)
    for a in attempts:
        app_name = getattr(a, "application_name", "")
        if current_application_name and app_name and app_name != current_application_name:
            continue
        sig = getattr(a, "test_signature", "") or getattr(a, "test_id", "")
        if sig:
            attempts_by_sig[sig].append(a)

    flaky_sigs: list[str] = []
    defect_sigs: list[str] = []
    flaky_details: list[dict[str, Any]] = []
    defect_details: list[dict[str, Any]] = []
    classifications: list[dict[str, Any]] = []

    for sig, sig_attempts in attempts_by_sig.items():
        statuses = [getattr(a, "status", "") for a in sig_attempts]
        attempt_ids = [getattr(a, "attempt_id", "") for a in sig_attempts]
        test_id = sig_attempts[0].test_id if sig_attempts else ""

        raw_reasons = []
        for a in sig_attempts:
            if getattr(a, "failure_reason", None):
                raw_reasons.append(str(a.failure_reason))
            if getattr(a, "failure_diagnosis", None):
                raw_reasons.append(str(a.failure_diagnosis))
        diagnostic_reasons = list(dict.fromkeys(r for r in raw_reasons if r))

        attempt_kinds = [_classify_single_attempt_kind(a) for a in sig_attempts]
        passed_attempts = [a for a in sig_attempts if a.status == "passed"]
        blocked_attempts = [a for a in sig_attempts if a.status == "blocked"]

        # Categorize by attempt kinds
        assertion_failures = [a for a, k in zip(sig_attempts, attempt_kinds) if k == "assertion_failure"]
        infra_failures = [a for a, k in zip(sig_attempts, attempt_kinds) if k == "infrastructure_failure"]
        setup_failures = [a for a, k in zip(sig_attempts, attempt_kinds) if k == "setup_failure"]
        safety_blocks = [a for a, k in zip(sig_attempts, attempt_kinds) if k == "safety_block"]

        # Determine dominant failure kind
        failure_kind = None
        if assertion_failures:
            failure_kind = "assertion_failure"
        elif setup_failures:
            failure_kind = "setup_failure"
        elif infra_failures:
            failure_kind = "infrastructure_failure"
        elif safety_blocks:
            failure_kind = "safety_block"

        all_passed = bool(sig_attempts) and len(passed_attempts) == len(sig_attempts)
        all_blocked = bool(sig_attempts) and len(blocked_attempts) == len(sig_attempts)

        if all_passed:
            outcome = "passed"
        elif all_blocked:
            outcome = "blocked"
        elif passed_attempts and (assertion_failures or infra_failures):
            outcome = "flaky"
            flaky_sigs.append(sig)
            flaky_details.append({
                "test_signature": sig,
                "test_id": test_id,
                "attempt_count": len(sig_attempts),
                "attempt_ids": attempt_ids,
                "failure_kind": failure_kind,
                "diagnostic_reasons": diagnostic_reasons,
            })
        elif not passed_attempts:
            # Reproducible defect requires >= 2 qualifying application execution failures
            if len(assertion_failures) >= 2:
                outcome = "reproducible failure"
                defect_sigs.append(sig)
                defect_details.append({
                    "test_signature": sig,
                    "test_id": test_id,
                    "attempt_count": len(sig_attempts),
                    "attempt_ids": attempt_ids,
                    "failure_kind": failure_kind,
                    "diagnostic_reasons": diagnostic_reasons,
                })
            elif len(infra_failures) >= 2 and not assertion_failures:
                # Two infrastructure timeouts must not be classified as application defect!
                outcome = "infrastructure_failure"
            elif len(setup_failures) >= 2 and not assertion_failures:
                outcome = "setup_failure"
            else:
                # Single failure, or mixed failed + blocked, or mixed infra + assertion
                outcome = "inconclusive"
        else:
            outcome = "inconclusive"

        classifications.append({
            "test_signature": sig,
            "test_id": test_id,
            "classification": outcome,
            "attempt_count": len(sig_attempts),
            "attempt_ids": attempt_ids,
            "failure_kind": failure_kind,
            "diagnostic_reasons": diagnostic_reasons,
        })

    return flaky_sigs, defect_sigs, flaky_details, defect_details, classifications



# ---------------------------------------------------------------------------
# Pre-Execution Safety Revalidation
# ---------------------------------------------------------------------------

def validate_safety_pre_execution(test_case: TestCase, request: RunRequest) -> tuple[bool, str]:
    """Revalidate safety policy immediately before browser dispatch.

    Returns:
        (is_safe, rejection_reason)
    """
    target_origin = request.url
    cat = (getattr(test_case, "category", "") or "").strip().lower()
    actions = getattr(test_case, "actions", []) or []

    # 1. Permanently prohibited dangerous categories
    prohibited_categories = {
        "payment", "real_payment", "checkout_purchase", "order_completion",
        "payment_submission", "email", "sms", "webhook", "notification",
        "pay", "buy", "place_order", "complete_purchase",
    }
    if cat in prohibited_categories or any(p in cat for p in prohibited_categories):
        return False, f"Permanently prohibited dangerous category '{cat}'."

    # 2. Consequential action policy
    for act in actions:
        if is_dangerous_consequential_action(act):
            return False, f"Prohibited consequential action '{getattr(act, 'action', '')}' on selector '{getattr(act, 'selector', '')}'."

    # 3. Danger patterns in metadata or action arguments
    for text_val in (
        getattr(test_case, "title", ""),
        getattr(test_case, "description", ""),
        getattr(test_case, "expected", ""),
    ):
        if text_val and any(re.search(p, text_val, re.IGNORECASE) for p in DANGER_PATTERNS):
            return False, "Prohibited script or shell injection pattern detected in test metadata."

    for act in actions:
        for val in (getattr(act, "selector", ""), getattr(act, "value", ""), getattr(act, "expected", "")):
            if val and any(re.search(p, val, re.IGNORECASE) for p in DANGER_PATTERNS):
                return False, "Prohibited script injection pattern in action selector or value."

    # 4. Target origin constraints
    for act in actions:
        if getattr(act, "action", "") == "navigate":
            dest = getattr(act, "selector", "") or getattr(act, "value", "")
            if dest and not dest.startswith("/") and not dest.startswith("#"):
                parsed = urlparse(dest)
                if parsed.scheme in {"http", "https"} and not same_origin(dest, target_origin):
                    return False, f"Unauthorized cross-origin navigation to '{dest}'."

    # 5. Mutation authorization
    is_mutation = cat in {"cart", "checkout", "mutation", "flow", "destructive"} or getattr(test_case, "destructive", False)
    if is_mutation:
        if not getattr(request, "allow_mutations", False):
            return False, f"Mutation testing disabled for category '{cat}' (allow_mutations=False)."
        if not is_workflow_mutation_authorized(request, target_url=target_origin, category=cat):
            return False, f"Mutation testing unauthorized for category '{cat}'."

    return True, ""


# ---------------------------------------------------------------------------
# Setup Prerequisite Resolution
# ---------------------------------------------------------------------------

def resolve_candidate_setup(
    candidate: PrioritizedCandidate,
    request: RunRequest,
    browser: Any = None,
    evidence_dir: Path | None = None,
    executor_fn: Callable[[TestCase, Any], None] | None = None,
) -> tuple[bool, str, int]:
    """Resolve prerequisites for a candidate requiring setup.

    Returns:
        (is_resolved, status_message, actions_executed_count)
    """
    if not candidate.requires_setup:
        return True, "No setup required.", 0

    creds = getattr(request, "credentials", None)
    user = getattr(creds, "username", "") if creds else ""
    pwd = getattr(creds, "password", "") if creds else ""
    if not (user and pwd):
        return False, "Prerequisite setup requires credentials, but none provided.", 0

    # Construct safe login setup actions
    base_url = request.url
    u_sel = getattr(creds, "username_selector", "") or "input[name*='user' i], input[type='email'], input#email, input#username"
    p_sel = getattr(creds, "password_selector", "") or "input[type='password'], input#password"
    s_sel = getattr(creds, "submit_selector", "") or "button[type='submit'], button#loginButton, input[type='submit']"
    auth_sel = getattr(creds, "authenticated_selector", "") or ""
    auth_url = getattr(creds, "authenticated_url", "") or ""
    session_cookie = getattr(creds, "session_cookie_name", "") or ""
    auth_token_key = getattr(creds, "auth_token_key", "") or ""

    actions = [
        FunctionalAction(action="navigate", selector=urljoin(base_url, "#/login")),
        FunctionalAction(action="fill", selector=u_sel, value=user),
        FunctionalAction(action="fill", selector=p_sel, value=pwd),
        FunctionalAction(action="click", selector=s_sel),
    ]

    if auth_sel:
        actions.append(
            FunctionalAction(action="assert_visible", selector=auth_sel, expected=True, description="Verify authenticated state indicator visible")
        )
    elif auth_url:
        actions.append(
            FunctionalAction(action="assert_url", selector="", expected=auth_url, description=f"Verify authenticated route {auth_url}")
        )
    elif session_cookie or auth_token_key:
        # Verified post-setup by executor via session cookie or Web Storage token in browser context
        pass
    elif executor_fn is None:
        # Fail closed if no application-specific verification signal is available to verify authentication safely
        setup_tc = TestCase(
            id=f"SETUP-{candidate.test_case.id}",
            title=f"Prerequisite Setup: Authentication for {candidate.test_case.id}",
            category="authentication",
            priority="high",
        )
        msg = "Authentication verification signal missing: configure authenticated_selector, authenticated_url, session_cookie_name, or auth_token_key on credentials to verify authenticated session safely."
        setup_tc.mark_blocked(msg)
        return False, msg, 0

    setup_tc = TestCase(
        id=f"SETUP-{candidate.test_case.id}",
        title=f"Prerequisite Setup: Authentication for {candidate.test_case.id}",
        category="authentication",
        priority="high",
        actions=actions,
    )
    planned_setup_actions = len(setup_tc.actions)

    # Validate setup actions against safety
    is_safe, reason = validate_safety_pre_execution(setup_tc, request)
    if not is_safe:
        return False, f"Setup safety check failed: {reason}", 0

    # Execute setup sequence
    if executor_fn is not None:
        try:
            executor_fn(setup_tc, browser)
        except Exception as exc:
            return False, f"Setup execution exception: {str(exc)}", planned_setup_actions
    elif browser is not None:
        from qa_agent.browsering.functional_executor import FunctionalExecutor
        ev_dir = evidence_dir or Path("artifacts")
        executor = FunctionalExecutor(request, ev_dir)
        try:
            executor._execute_single_test(setup_tc, browser)
        except Exception as exc:
            return False, f"Setup execution exception: {str(exc)}", planned_setup_actions
    else:
        # Browser is unavailable and no executor was provided
        setup_tc.mark_error("Browser unavailable for prerequisite setup.")
        return False, "Browser unavailable for prerequisite setup.", 0

    executed_count = len(getattr(setup_tc, "step_results", []) or []) or planned_setup_actions
    if setup_tc.status == "passed":
        candidate.readiness = "ready"
        candidate.test_case.setup_actions = list(setup_tc.actions)
        return True, "Setup verified and authenticated session established.", executed_count
    else:
        fail_msg = setup_tc.failure_reason or "Setup action failed"
        return False, f"Setup failed: {fail_msg}", executed_count


# ---------------------------------------------------------------------------
# Bounded Adaptive Execution Engine
# ---------------------------------------------------------------------------

class AdaptiveExecutionEngine:
    """Bounded, evidence-driven adaptive test loop."""

    def __init__(
        self,
        request: RunRequest,
        evidence_dir: Path,
        browser: Any = None,
        db_url: str | None = None,
        config: AdaptiveExecutionConfig | None = None,
        test_executor: Callable[[TestCase, Any], None] | None = None,
    ) -> None:
        self.request = request
        self.evidence_dir = Path(evidence_dir)
        self.evidence_dir.mkdir(parents=True, exist_ok=True)
        self.browser = browser
        self.db_url = db_url or request.db_url
        self.config = config or request.adaptive_config or AdaptiveExecutionConfig()
        self.test_executor = test_executor

    def run(self, result: RunResult) -> dict[str, Any]:
        """Execute the bounded adaptive testing loop against the given RunResult."""
        pages = result.pages
        base_url = self.request.url

        # 1. Build initial interaction graph
        nodes, edges = build_interaction_graph(pages, result.test_cases, base_url=base_url)

        # 2. Calculate initial coverage metrics & gaps (freeze baseline_metrics immutably)
        baseline_metrics = calculate_coverage_metrics(nodes, edges, result.test_cases)
        current_metrics = dict(baseline_metrics)
        gaps = analyze_coverage_gaps(nodes, edges, result.test_cases, pages)

        # 3. Initialize candidate pool (keyed by stable test signature)
        candidate_pool: dict[str, TestCase] = {}
        for tc in result.test_cases:
            if tc.id.startswith("FUNC-") or getattr(tc, "actions", None):
                sig = compute_test_signature(tc)
                candidate_pool[sig] = tc

        # Add initial gap-recommended candidates
        gap_tests = generate_risk_based_tests(
            gaps, self.request, pages, result.test_cases
        )
        for gt in gap_tests:
            sig = compute_test_signature(gt)
            if sig not in candidate_pool:
                candidate_pool[sig] = gt

        total_candidates_generated = len(candidate_pool)
        candidates_selected_count = 0
        executed_tests: list[TestCase] = []
        attempts_per_signature: dict[str, int] = defaultdict(int)
        history_by_sig: dict[str, list[TestExecutionAttempt]] = defaultdict(list)
        route_errors: dict[str, int] = defaultdict(int)
        persistence_errors: list[str] = []
        execution_error: str | None = None

        # Pre-populate history from database if available
        if self.db_url and self.request.application_name:
            for sig in list(candidate_pool.keys()):
                try:
                    past_attempts = get_test_execution_history(
                        self.request.application_name, sig, limit=20, db_url=self.db_url
                    )
                    if past_attempts:
                        history_by_sig[sig].extend(past_attempts)
                except Exception as exc:
                    err_msg = str(exc)
                    persistence_errors.append(f"Historical query failed for signature '{sig}': {err_msg}")
                    result.notes.append(f"Historical database query warning: {err_msg}")

        completed_iterations = 0
        total_browser_actions = 0
        consecutive_failures = 0
        total_retries = 0
        start_time = time.perf_counter()
        termination_reason = "no_eligible_candidates"
        decisions_log: list[dict[str, Any]] = []
        iteration_traces: list[dict[str, Any]] = []

        # Browser management if browser not externally supplied
        pw_instance = None
        local_browser = self.browser
        should_close_browser = False
        browser_launch_error = ""
        if (local_browser is None or not hasattr(local_browser, "new_context")) and self.test_executor is None:
            try:
                from playwright.sync_api import sync_playwright
                pw_instance = sync_playwright().start()
                local_browser = pw_instance.chromium.launch(headless=self.request.headless)
                should_close_browser = True
            except Exception as exc:
                local_browser = None
                browser_launch_error = f"Playwright browser could not be launched ({type(exc).__name__}: {str(exc)})"

        try:
            # ── Main Adaptive Loop ──────────────────────────────────────────
            while True:
                elapsed = time.perf_counter() - start_time
                remaining_time = max(0.0, self.config.max_elapsed_seconds - elapsed)

                # Check budget constraints before iteration
                if completed_iterations >= self.config.max_iterations:
                    termination_reason = "iteration_budget_exhausted"
                    break
                if len(executed_tests) >= self.config.max_executed_tests:
                    termination_reason = "test_budget_exhausted"
                    break
                if remaining_time <= 0.0 or elapsed >= self.config.max_elapsed_seconds:
                    termination_reason = "time_budget_exhausted"
                    break
                if total_browser_actions >= self.config.max_browser_actions:
                    termination_reason = "browser_action_budget_exhausted"
                    break
                if (
                    self.config.max_consecutive_failures is not None
                    and consecutive_failures >= self.config.max_consecutive_failures
                ):
                    termination_reason = "consecutive_failure_limit_reached"
                    break
                if (
                    self.config.target_coverage_pct is not None
                    and current_metrics.get("transition_coverage_pct", 0.0) >= self.config.target_coverage_pct
                ):
                    termination_reason = "coverage_target_reached"
                    break

                # Prioritize available candidates
                candidate_list = list(candidate_pool.values())
                if not candidate_list:
                    termination_reason = "no_eligible_candidates"
                    break

                current_iteration = completed_iterations + 1

                ranked = prioritize_test_cases(
                    candidates=candidate_list,
                    application_name=self.request.application_name,
                    target_origin=self.request.url,
                    nodes=nodes,
                    edges=edges,
                    gaps=gaps,
                    history=dict(history_by_sig),
                    route_errors=dict(route_errors),
                    config=PrioritizationConfig(),
                    credentials=self.request.credentials,
                    allow_mutations=self.request.allow_mutations,
                    db_url=self.db_url,
                    run_id=result.run_id,
                    iteration=current_iteration,
                    persist=bool(self.db_url and result.run_id),
                )

                # Select the highest-ranked eligible candidate that satisfies remaining execution constraints
                current_trace: list[dict[str, Any]] = []
                selected_candidate: PrioritizedCandidate | None = None
                rem_actions = max(0, self.config.max_browser_actions - total_browser_actions)
                rem_exec_time = max(0.0, self.config.max_elapsed_seconds - (time.perf_counter() - start_time))
                had_action_budget_deficits = False
                had_time_budget_deficits = False

                for candidate in ranked:
                    sig = candidate.score.test_signature
                    cand_id = candidate.test_case.id
                    score_obj = candidate.score
                    components = {
                        "risk": getattr(score_obj, "risk_score", 0.0),
                        "novelty": getattr(score_obj, "novelty_score", 0.0),
                        "uncertainty": getattr(score_obj, "uncertainty_score", 0.0),
                        "coverage": getattr(score_obj, "expected_coverage_gain", 0.0),
                        "cost_penalty": getattr(score_obj, "execution_cost_penalty", 0.0),
                    }

                    def _record_trace_entry(decision: str, reason: str, cand_rem_actions: int = rem_actions) -> None:
                        if len(current_trace) < 10:
                            current_trace.append({
                                "test_signature": sig,
                                "test_id": cand_id,
                                "total_score": round(score_obj.total_score, 4),
                                "score_components": {k: round(v, 4) for k, v in components.items()},
                                "readiness_state": getattr(candidate, "readiness", "unknown"),
                                "decision": decision,
                                "reason": reason,
                                "remaining_action_budget": cand_rem_actions,
                            })

                    # 1. Attempt limits
                    if attempts_per_signature[sig] >= self.config.max_attempts_per_signature:
                        _record_trace_entry("skipped", "attempt_limit_reached")
                        continue

                    # 2. Blocked or rejected by prioritizer/safety
                    if candidate.is_blocked_or_rejected:
                        _record_trace_entry("blocked", getattr(candidate.test_case, "failure_reason", "") or "rejected_by_prioritizer")
                        continue

                    # 3. Time limit check
                    if rem_exec_time <= 0.0:
                        had_time_budget_deficits = True
                        _record_trace_entry("deferred", "time_budget_exhausted")
                        continue

                    # 4. If setup required, attempt safe prerequisite resolution
                    if candidate.requires_setup:
                        creds_obj = getattr(self.request, "credentials", None)
                        has_auth_verif = bool(
                            getattr(creds_obj, "authenticated_selector", "")
                            or getattr(creds_obj, "authenticated_url", "")
                            or getattr(creds_obj, "session_cookie_name", "")
                            or getattr(creds_obj, "auth_token_key", "")
                        )
                        planned_setup_actions = 5 if has_auth_verif else 4
                        planned_test_actions = len(getattr(candidate.test_case, "actions", []) or [])
                        total_planned = planned_setup_actions + planned_test_actions

                        if total_planned > rem_actions:
                            had_action_budget_deficits = True
                            candidate.test_case.mark_blocked("Setup deferred: browser action budget exhausted.")
                            _record_trace_entry("deferred", f"exceeds_action_budget (planned {total_planned} > remaining {rem_actions})")
                            continue

                        resolved, setup_msg, setup_acts = resolve_candidate_setup(
                            candidate=candidate,
                            request=self.request,
                            browser=local_browser,
                            evidence_dir=self.evidence_dir,
                            executor_fn=self.test_executor,
                        )
                        total_browser_actions += setup_acts
                        rem_actions = max(0, self.config.max_browser_actions - total_browser_actions)

                        if resolved and candidate.is_executable:
                            if planned_test_actions > rem_actions:
                                had_action_budget_deficits = True
                                _record_trace_entry("deferred", f"exceeds_action_budget (planned {planned_test_actions} > remaining {rem_actions})")
                                continue

                            is_safe, safety_reason = validate_safety_pre_execution(candidate.test_case, self.request)
                            if not is_safe:
                                candidate.test_case.mark_blocked(f"Safety revalidation rejected: {safety_reason}")
                                candidate_pool.pop(sig, None)
                                _record_trace_entry("blocked", f"safety_revalidation_rejected: {safety_reason}")
                                continue

                            selected_candidate = candidate
                            _record_trace_entry("selected", "setup_resolved_and_fits_budget")
                            break
                        else:
                            candidate.test_case.mark_blocked(f"Setup resolution failed: {setup_msg}")
                            candidate_pool.pop(sig, None)
                            _record_trace_entry("blocked", f"setup_resolution_failed: {setup_msg}")
                            continue

                    # 5. Candidate is ready and executable
                    if candidate.is_executable:
                        planned_actions = len(getattr(candidate.test_case, "actions", []) or [])
                        if planned_actions > rem_actions:
                            had_action_budget_deficits = True
                            _record_trace_entry("deferred", f"exceeds_action_budget (planned {planned_actions} > remaining {rem_actions})")
                            continue

                        is_safe, safety_reason = validate_safety_pre_execution(candidate.test_case, self.request)
                        if not is_safe:
                            candidate.test_case.mark_blocked(f"Safety revalidation rejected: {safety_reason}")
                            candidate_pool.pop(sig, None)
                            _record_trace_entry("blocked", f"safety_revalidation_rejected: {safety_reason}")
                            continue

                        selected_candidate = candidate
                        _record_trace_entry("selected", "executable_and_fits_budget")
                        break

                    _record_trace_entry("skipped", f"readiness_{getattr(candidate, 'readiness', 'unknown')}")

                iteration_traces.append({
                    "iteration": current_iteration,
                    "remaining_action_budget": rem_actions,
                    "candidates": current_trace,
                })

                if selected_candidate is None:
                    if had_time_budget_deficits:
                        termination_reason = "time_budget_exhausted"
                    elif had_action_budget_deficits:
                        termination_reason = "browser_action_budget_exhausted"
                    else:
                        termination_reason = "no_eligible_candidates"
                    break

                candidates_selected_count += 1
                tc_to_run = selected_candidate.test_case
                target_sig = selected_candidate.score.test_signature

                # Execute test through Playwright executor
                attempt_num = attempts_per_signature[target_sig] + 1
                attempts_per_signature[target_sig] = attempt_num
                if attempt_num > 1:
                    total_retries += 1

                t_exec_start = time.perf_counter()
                if self.test_executor is not None:
                    self.test_executor(tc_to_run, local_browser)
                elif local_browser is not None:
                    from qa_agent.browsering.functional_executor import FunctionalExecutor
                    cur_test_timeout = max(1, int(min(30.0, rem_exec_time)))
                    executor = FunctionalExecutor(self.request, self.evidence_dir, test_timeout_seconds=cur_test_timeout)
                    executor._execute_single_test(tc_to_run, local_browser)
                else:
                    # Truthful error: browser is unavailable and no test executor was provided
                    err_msg = browser_launch_error or "Playwright browser is unavailable and no test executor was provided."
                    tc_to_run.mark_error(err_msg)
                    result.notes.append(f"Browser unavailable: {err_msg}")
                    termination_reason = "browser_unavailable"

                    # Construct and preserve attempt record with error outcome
                    attempt = TestExecutionAttempt.from_test_case(
                        test_case=tc_to_run,
                        run_id=result.run_id,
                        application_name=self.request.application_name,
                        iteration=current_iteration,
                        attempt_number=attempt_num,
                        test_signature=target_sig,
                        completed_at=datetime.now(timezone.utc).isoformat(),
                    )
                    result.execution_attempts.append(attempt)
                    history_by_sig[target_sig].append(attempt)
                    executed_tests.append(tc_to_run)
                    break

                actual_actions_executed = len(getattr(tc_to_run, "step_results", []) or []) or len(getattr(tc_to_run, "actions", []) or []) or 1
                total_browser_actions += actual_actions_executed

                # Construct and persist attempt-level evidence
                attempt = TestExecutionAttempt.from_test_case(
                    test_case=tc_to_run,
                    run_id=result.run_id,
                    application_name=self.request.application_name,
                    iteration=current_iteration,
                    attempt_number=attempt_num,
                    test_signature=target_sig,
                    completed_at=datetime.now(timezone.utc).isoformat(),
                )

                if self.db_url:
                    try:
                        save_test_execution_attempt(attempt, db_url=self.db_url)
                    except Exception as exc:
                        sanitized_err = f"{type(exc).__name__}: {str(exc).split('://')[-1]}"
                        persistence_errors.append(sanitized_err)
                        result.notes.append(f"Attempt persistence error for {attempt.attempt_id}: {sanitized_err}")

                result.execution_attempts.append(attempt)
                history_by_sig[target_sig].append(attempt)
                executed_tests.append(tc_to_run)

                # Classify outcome
                outcome_kind = classify_test_outcome(tc_to_run)
                if tc_to_run.status == "passed":
                    consecutive_failures = 0
                elif tc_to_run.status in ("failed", "error"):
                    consecutive_failures += 1
                    target_url = getattr(tc_to_run, "page_url", "")
                    if target_url:
                        route_errors[target_url] += 1

                # Reconcile newly discovered pages from executed test into pages, result.pages, and nodes
                for snap in getattr(tc_to_run, "discovered_pages", []) or []:
                    snap_norm = canonical_state_url(snap.url, base_url)
                    if snap_norm and same_origin(snap_norm, base_url):
                        if snap_norm not in {canonical_state_url(p.url, base_url) for p in pages}:
                            pages.append(snap)
                        if snap_norm not in {canonical_state_url(p.url, base_url) for p in result.pages}:
                            result.pages.append(snap)
                        if snap_norm not in nodes:
                            nodes[snap_norm] = InteractionNode(
                                id=snap_norm,
                                url=snap_norm,
                                title=snap.title or snap_norm,
                                discovered=True,
                                visited=True,
                                interactive_elements=list(snap.interactive_elements),
                                evidence_sources=[f"execution_discovery:{tc_to_run.id}"],
                            )
                        elif not nodes[snap_norm].interactive_elements and snap.interactive_elements:
                            nodes[snap_norm].interactive_elements = list(snap.interactive_elements)
                            nodes[snap_norm].visited = True

                # Update interaction graph & coverage state strictly from observed evidence
                self._update_interaction_graph(nodes, edges, tc_to_run, base_url)
                current_metrics = calculate_coverage_metrics(nodes, edges, executed_tests)
                gaps = analyze_coverage_gaps(nodes, edges, executed_tests, pages)

                # Replanning & Candidate Pool Update
                if tc_to_run.status == "passed":
                    # Successfully verified; remove from candidate pool
                    candidate_pool.pop(target_sig, None)
                elif outcome_kind == "transient_infrastructure" and self.config.retry_transient_failures:
                    # Eligible for retry if attempts budget remaining
                    if attempts_per_signature[target_sig] >= self.config.max_attempts_per_signature:
                        candidate_pool.pop(target_sig, None)
                else:
                    # Reproducible failure or blocked; remove from active pool
                    candidate_pool.pop(target_sig, None)

                # Generate follow-up candidates if new gaps or paths emerged
                new_followup_tests = generate_risk_based_tests(
                    gaps, self.request, pages, executed_tests
                )
                for nft in new_followup_tests:
                    n_sig = compute_test_signature(nft)
                    if n_sig not in candidate_pool and attempts_per_signature[n_sig] == 0:
                        candidate_pool[n_sig] = nft
                        total_candidates_generated += 1
                        # Step 3: Dynamic historical evidence retrieval
                        if n_sig not in history_by_sig and self.db_url and self.request.application_name:
                            try:
                                past_attempts = get_test_execution_history(
                                    self.request.application_name, n_sig, limit=20, db_url=self.db_url
                                )
                                if past_attempts:
                                    history_by_sig[n_sig].extend(past_attempts)
                            except Exception as exc:
                                err_msg = str(exc)
                                persistence_errors.append(f"Historical query failed for signature '{n_sig}': {err_msg}")
                                result.notes.append(f"Historical database query warning: {err_msg}")

                # Log prioritization and execution decision
                decisions_log.append({
                    "iteration": current_iteration,
                    "test_id": tc_to_run.id,
                    "test_signature": target_sig,
                    "attempt_number": attempt_num,
                    "status": tc_to_run.status,
                    "outcome_kind": outcome_kind,
                    "total_score": selected_candidate.score.total_score,
                    "explanation": selected_candidate.score.explanation,
                    "total_actions": total_browser_actions,
                    "consecutive_failures": consecutive_failures,
                })
                completed_iterations += 1

        except Exception as exc:
            execution_error = f"{type(exc).__name__}: {str(exc)}"
            if termination_reason == "no_eligible_candidates":
                termination_reason = "execution_error"
            result.notes.append(f"Adaptive loop exception: {execution_error}")
        finally:
            if should_close_browser and local_browser:
                try:
                    local_browser.close()
                except Exception:
                    pass
            if pw_instance:
                try:
                    pw_instance.stop()
                except Exception:
                    pass

            # Exception-safe finalization guaranteed to run in all exit paths
            telemetry = self._finalize_run(
                result=result,
                start_time=start_time,
                completed_iterations=completed_iterations,
                total_candidates_generated=total_candidates_generated,
                candidates_selected_count=candidates_selected_count,
                executed_tests=executed_tests,
                total_retries=total_retries,
                consecutive_failures=consecutive_failures,
                total_browser_actions=total_browser_actions,
                termination_reason=termination_reason,
                baseline_metrics=baseline_metrics,
                current_metrics=current_metrics,
                nodes=nodes,
                edges=edges,
                decisions_log=decisions_log,
                iteration_traces=iteration_traces,
                execution_error=execution_error,
                persistence_errors=persistence_errors,
            )

        return telemetry

    def _finalize_run(
        self,
        result: RunResult,
        start_time: float,
        completed_iterations: int,
        total_candidates_generated: int,
        candidates_selected_count: int,
        executed_tests: list[TestCase],
        total_retries: int,
        consecutive_failures: int,
        total_browser_actions: int,
        termination_reason: str,
        baseline_metrics: dict[str, Any],
        current_metrics: dict[str, Any],
        nodes: dict[str, InteractionNode],
        edges: dict[str, InteractionEdge],
        decisions_log: list[dict[str, Any]],
        iteration_traces: list[dict[str, Any]] | None = None,
        execution_error: str | None = None,
        persistence_errors: list[str] | None = None,
    ) -> dict[str, Any]:
        """Safely calculate metrics, assemble telemetry, and merge test cases into RunResult."""
        try:
            final_metrics = calculate_coverage_metrics(nodes, edges, executed_tests)
        except Exception:
            final_metrics = dict(current_metrics)

        final_elapsed = round(time.perf_counter() - start_time, 2)
        flaky_sigs, defect_sigs, flaky_det, defect_det, outcome_cls = classify_test_outcomes(
            result.execution_attempts, current_application_name=self.request.application_name
        )

        telemetry = {
            "enabled": True,
            "termination_reason": termination_reason,
            "iterations_completed": completed_iterations,
            "candidates_generated": total_candidates_generated,
            "candidates_selected": candidates_selected_count,
            "tests_executed": len(executed_tests),
            "attempts_count": len(result.execution_attempts),
            "retries_count": total_retries,
            "consecutive_failures": consecutive_failures,
            "execution_error": execution_error,
            "persistence_errors": list(persistence_errors or []),
            "flaky_signatures": flaky_sigs,
            "defect_signatures": defect_sigs,
            "flaky_details": flaky_det,
            "defect_details": defect_det,
            "outcome_classifications": outcome_cls,
            "iteration_traces": list(iteration_traces or []),
            "budget_consumption": {
                "iterations": f"{completed_iterations}/{self.config.max_iterations}",
                "executed_tests": f"{len(executed_tests)}/{self.config.max_executed_tests}",
                "elapsed_seconds": f"{final_elapsed:.2f}/{self.config.max_elapsed_seconds}",
                "browser_actions": f"{total_browser_actions}/{self.config.max_browser_actions}",
            },
            "coverage_delta": {
                "initial_page_coverage_pct": round(baseline_metrics.get("page_coverage_pct", 0.0), 2),
                "final_page_coverage_pct": round(final_metrics.get("page_coverage_pct", 0.0), 2),
                "initial_transition_coverage_pct": round(baseline_metrics.get("transition_coverage_pct", 0.0), 2),
                "final_transition_coverage_pct": round(final_metrics.get("transition_coverage_pct", 0.0), 2),
            },
            "prioritization_decisions": decisions_log,
        }

        # Update RunResult in-place
        result.adaptive_telemetry = telemetry
        result.metrics["adaptive_iterations"] = float(completed_iterations)
        result.metrics["adaptive_tests_executed"] = float(len(executed_tests))
        result.metrics["adaptive_attempts_count"] = float(len(result.execution_attempts))
        result.metrics["adaptive_browser_actions"] = float(total_browser_actions)
        result.metrics["adaptive_flaky_count"] = float(len(flaky_sigs))
        result.metrics["adaptive_defect_count"] = float(len(defect_sigs))

        # Merge executed test cases into result.test_cases
        existing_ids = {tc.id for tc in result.test_cases}
        for tc in executed_tests:
            if tc.id not in existing_ids:
                result.test_cases.append(tc)
                existing_ids.add(tc.id)

        return telemetry

    def _update_interaction_graph(
        self,
        nodes: dict[str, InteractionNode],
        edges: dict[str, InteractionEdge],
        test_case: TestCase,
        base_url: str = "",
    ) -> None:
        """Update node visited state and edge transition verification strictly from observed evidence."""
        target_url = canonical_state_url(getattr(test_case, "page_url", "") or base_url, base_url)
        if target_url and target_url in nodes:
            if getattr(test_case, "status", "") in ("passed", "failed"):
                nodes[target_url].visited = True

        status = getattr(test_case, "status", "")
        step_results = getattr(test_case, "step_results", []) or []
        actions = getattr(test_case, "actions", []) or []

        # If no step results exist, evidence is missing or ambiguous — leave transitions unverified
        if not step_results:
            return

        current_state = target_url or base_url

        for idx, action in enumerate(actions):
            act_name = getattr(action, "action", "")
            sel = getattr(action, "selector", "") or getattr(action, "value", "")
            if not act_name:
                continue

            # Match step result by index or action
            matched_sr = None
            if idx < len(step_results) and step_results[idx].action == act_name:
                matched_sr = step_results[idx]
            else:
                for sr in step_results:
                    if sr.action == act_name:
                        matched_sr = sr
                        break

            if not matched_sr:
                continue

            step_status = getattr(matched_sr, "status", "")
            if step_status == "passed" and status == "passed":
                new_status = "verified"
            elif step_status in ("failed", "error") or status in ("failed", "error"):
                new_status = "failed"
            elif status == "blocked" or step_status == "blocked":
                new_status = "blocked"
            else:
                new_status = "untested"

            dest_state = ""
            if act_name == "navigate" and sel:
                dest_state = canonical_state_url(sel, current_state)
            elif act_name == "click" and sel:
                if "href" in sel or current_state in nodes:
                    node_els = nodes.get(current_state, InteractionNode(id="", url="")).interactive_elements
                    matched_el = next(
                        (el for el in node_els if el.get("selector") == sel or el.get("id") == sel.lstrip("#")),
                        None
                    )
                    if matched_el and matched_el.get("href"):
                        dest_state = canonical_state_url(matched_el["href"], current_state)

            # Match existing edges strictly by source, target, action and selector
            for edge in edges.values():
                # 1. Action must match
                if edge.trigger_action != act_name:
                    continue
                # 2. Source must match current_state (if edge source is specified)
                norm_edge_src = canonical_state_url(edge.source, base_url) if edge.source else ""
                norm_curr_src = canonical_state_url(current_state, base_url) if current_state else ""
                if norm_edge_src and norm_curr_src and norm_edge_src != norm_curr_src:
                    continue
                # 3. Target must match dest_state (if dest_state was identified)
                norm_edge_tgt = canonical_state_url(edge.target, base_url) if edge.target else ""
                norm_dest_tgt = canonical_state_url(dest_state, base_url) if dest_state else ""
                if norm_dest_tgt and norm_edge_tgt and norm_edge_tgt != norm_dest_tgt:
                    continue
                # 4. If dest_state was not identified, but selector matches trigger_element
                if not dest_state and sel and edge.trigger_element and sel not in edge.trigger_element:
                    continue

                # Strict match: update with precedence
                current_rank = STATUS_PRECEDENCE.get(edge.status, 0)
                new_rank = STATUS_PRECEDENCE.get(new_status, 0)
                if new_rank >= current_rank:
                    edge.status = new_status
                    edge.evidence = f"Executed step {matched_sr.step_number} in {test_case.id}: {matched_sr.actual_state or 'Observed'}"

            # If a new destination was reached, ensure destination edge is tracked
            if dest_state:
                edge_id = f"{current_state}->{dest_state}:{act_name}:{sel}"
                if edge_id not in edges:
                    edges[edge_id] = InteractionEdge(
                        id=edge_id,
                        source=current_state,
                        target=dest_state,
                        trigger_action=act_name,
                        trigger_element=sel,
                        trigger_label=getattr(action, "description", "") or sel,
                        status=new_status,
                        evidence=f"Executed step in {test_case.id}: {matched_sr.actual_state or 'Observed'}",
                    )

            if dest_state and dest_state in nodes and new_status == "verified":
                nodes[dest_state].visited = True
                current_state = dest_state
