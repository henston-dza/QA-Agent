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

from qa_agent.browsering.sessions import start_browser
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
    extract_selector_components,
    extract_stable_element_id,
    generate_risk_based_tests,
    match_element_selector,
)
from qa_agent.logic.functional_planner import (
    ALLOWED_ACTIONS,
    DANGER_PATTERNS,
    is_dangerous_consequential_action,
    validate_functional_action,
    validate_functional_test_case,
)
from qa_agent.logic.safety import is_workflow_mutation_authorized, same_origin
from qa_agent.logic.state_intelligence import compute_state_fingerprint, resolve_login_controls, format_node_id, extract_node_url, InteractionNodeDict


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
    pages: list[PageSnapshot] | None = None,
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

    # Resolve login controls dynamically from observed elements, respecting explicit custom overrides
    login_elements: list[dict[str, Any]] = []
    if pages:
        for p in pages:
            if "login" in getattr(p, "url", "").lower():
                login_elements.extend(getattr(p, "interactive_elements", []) or [])

    resolved_ctrls = resolve_login_controls(login_elements, creds)
    u_sel = resolved_ctrls["username_selector"]
    p_sel = resolved_ctrls["password_selector"]
    s_sel = resolved_ctrls["submit_selector"]

    # Construct safe login setup actions
    base_url = request.url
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
        self._sequence_counter: int = 0
        # Asked before each iteration. A running test is never cut off.
        self.should_stop: Callable[[], bool] = lambda: False

    def run(self, result: RunResult) -> dict[str, Any]:
        """Execute the bounded adaptive testing loop against the given RunResult."""
        pages = result.pages
        base_url = self.request.url

        # 1. Build initial interaction graph
        nodes, edges = build_interaction_graph(
            pages,
            result.test_cases,
            base_url=base_url,
            execution_attempts=getattr(result, "execution_attempts", None),
        )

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
        consecutive_zero_gain = 0
        total_retries = 0
        start_time = time.perf_counter()
        termination_reason = "no_eligible_candidates"
        decisions_log: list[dict[str, Any]] = []
        iteration_traces: list[dict[str, Any]] = []

        # Track exercised element keys across the entire run
        exercised_element_keys: set[str] = {
            d["element_id"] for d in current_metrics.get("exercised_element_details", []) if "element_id" in d
        }
        for sig, attempts in history_by_sig.items():
            if any(a.status == "passed" for a in attempts) and sig in candidate_pool:
                hist_tc = candidate_pool[sig]
                tc_url = canonical_state_url(getattr(hist_tc, "page_url", "") or base_url, base_url)
                tc_nodes = [
                    n for n in nodes.values()
                    if canonical_state_url(getattr(n, "url", ""), base_url) == tc_url
                    or canonical_state_url(extract_node_url(getattr(n, "id", "")), base_url) == tc_url
                ]
                for act in getattr(hist_tc, "actions", []) or []:
                    sel = (getattr(act, "selector", "") or getattr(act, "value", "") or "").strip()
                    if sel and tc_nodes:
                        comps = extract_selector_components(sel)
                        for target_node in tc_nodes:
                            for el in target_node.interactive_elements:
                                for comp in comps:
                                    matched, _ = match_element_selector(comp, el)
                                    if matched:
                                        exercised_element_keys.add(extract_stable_element_id(el, target_node.url))

        self.interaction_nodes = nodes
        self.interaction_edges = edges

        # Browser management if browser not externally supplied
        pw_instance = None
        local_browser = self.browser
        should_close_browser = False
        browser_launch_error = ""
        if (local_browser is None or not hasattr(local_browser, "new_context")) and self.test_executor is None:
            try:
                from playwright.sync_api import sync_playwright
                pw_instance = sync_playwright().start()
                local_browser = start_browser(pw_instance.chromium, self.request.url, self.request.headless)
                should_close_browser = True
            except Exception as exc:
                local_browser = None
                browser_launch_error = f"Playwright browser could not be launched ({type(exc).__name__}: {str(exc)})"

        try:
            # ── Main Adaptive Loop ──────────────────────────────────────────
            while True:
                elapsed = time.perf_counter() - start_time
                remaining_time = max(0.0, self.config.max_elapsed_seconds - elapsed)

                if self.should_stop():
                    termination_reason = "cancelled"
                    break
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

                # Prioritize available candidates using coverage-gap and element signals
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
                    exercised_elements=exercised_element_keys,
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

                    # 1b. Redundant test suppression: avoid repeating tests with zero expected marginal coverage
                    # that have already executed successfully without defect or flakiness
                    prior_attempts = attempts_per_signature[sig] + len(history_by_sig.get(sig, []))
                    has_prior_pass = any(a.status == "passed" for a in history_by_sig.get(sig, []))
                    all_prior_passed = has_prior_pass and all(a.status == "passed" for a in history_by_sig.get(sig, []))
                    if (
                        prior_attempts >= 1
                        and all_prior_passed
                        and score_obj.expected_coverage_gain <= 0.05
                    ):
                        candidate_pool.pop(sig, None)
                        _record_trace_entry("skipped", "redundant_test_zero_marginal_coverage")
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
                            pages=pages,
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

                # 6. Capture pre-execution coverage snapshot for delta measurement
                pre_metrics = dict(current_metrics)
                pre_exercised_keys = set(exercised_element_keys)
                pre_verified_trans = {e_id for e_id, e in edges.items() if e.status == "verified"}
                pre_visited_routes = set(current_metrics.get("visited_pages_list", []))
                pre_observed_els = current_metrics.get("observed_interactive_elements", 0)

                # Identify targeted gaps and elements for explainability
                targeted_gaps: list[str] = []
                tc_url_val = getattr(tc_to_run, "page_url", "")
                tc_src_val = getattr(tc_to_run, "source_observation", "")
                for g in gaps:
                    if g.id in tc_src_val or (tc_url_val and g.target in tc_url_val) or (g.target and g.target in tc_url_val):
                        targeted_gaps.append(g.id)
                targeted_elements = [
                    getattr(a, "selector", "") or getattr(a, "value", "")
                    for a in getattr(tc_to_run, "actions", []) or []
                    if getattr(a, "action", "") in ("click", "fill", "select", "check")
                ]
                targeted_transitions = [
                    e.id for e in edges.values()
                    if any(
                        getattr(a, "action", "") == e.trigger_action and getattr(a, "selector", "") in e.trigger_element
                        for a in getattr(tc_to_run, "actions", []) or []
                    )
                ]

                # Execute test through Playwright executor
                attempt_num = attempts_per_signature[target_sig] + 1
                attempts_per_signature[target_sig] = attempt_num
                if attempt_num > 1:
                    total_retries += 1

                current_retry = attempt_num - 1
                tc_to_run.retry_count = current_retry
                tc_to_run.run_id = result.run_id
                assigned_exec_id = f"exec_{tc_to_run.id}_r{current_retry}_{uuid4().hex[:6]}"
                tc_to_run.execution_id = assigned_exec_id

                if attempt_num > 1:
                    tc_to_run.step_results = []
                    tc_to_run.assertion_results = []
                    tc_to_run.transition_verifications = []
                    tc_to_run.status = "pending"
                    tc_to_run.actual = ""
                    tc_to_run.failure_reason = ""

                t_exec_start = time.perf_counter()
                try:
                    if self.test_executor is not None:
                        self.test_executor(tc_to_run, local_browser)
                    elif local_browser is not None:
                        from qa_agent.browsering.functional_executor import FunctionalExecutor
                        cur_test_timeout = max(1, int(min(30.0, rem_exec_time)))
                        executor = FunctionalExecutor(
                            self.request,
                            self.evidence_dir,
                            test_timeout_seconds=cur_test_timeout,
                            sequence_counter=self._sequence_counter,
                        )
                        executor._execute_single_test(tc_to_run, local_browser, execution_id=assigned_exec_id)
                        self._sequence_counter = executor._sequence_counter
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
                except Exception as exec_exc:
                    tc_to_run.mark_error(f"Execution exception: {type(exec_exc).__name__}: {str(exec_exc)}")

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

                attempt_persisted_durably = True
                if self.db_url:
                    try:
                        save_test_execution_attempt(attempt, db_url=self.db_url)
                    except Exception as exc:
                        attempt_persisted_durably = False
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

                        snap_auth = getattr(snap, "auth_status", "") or "anonymous"
                        snap_flags = getattr(snap, "context_flags", []) or []
                        fp = compute_state_fingerprint(snap_norm, snap_auth, snap_flags, base_url=base_url)
                        snap_node_id = format_node_id(snap_norm, snap_auth, fp, base_url=base_url)

                        if snap_node_id not in nodes:
                            nodes[snap_node_id] = InteractionNode(
                                id=snap_node_id,
                                url=snap_norm,
                                title=snap.title or snap_norm,
                                discovered=True,
                                visited=True,
                                interactive_elements=list(snap.interactive_elements),
                                evidence_sources=[f"execution_discovery:{tc_to_run.id}"],
                                auth_status=snap_auth,
                                state_fingerprint=fp,
                                context_flags=list(snap_flags),
                            )
                        else:
                            curr_node = nodes.get(snap_node_id)
                            if curr_node:
                                curr_node.visited = True
                                snap_node_id = curr_node.id
                                if snap.interactive_elements:
                                    existing_keys = {
                                        extract_stable_element_id(el, snap_norm)
                                        for el in curr_node.interactive_elements
                                    }
                                    for el in snap.interactive_elements:
                                        el_key = extract_stable_element_id(el, snap_norm)
                                        if el_key not in existing_keys:
                                            existing_keys.add(el_key)
                                            curr_node.interactive_elements.append(dict(el))

                        # Discover outgoing edges and neighbor nodes from links on newly discovered page
                        for link in (getattr(snap, "links", []) or []) + (getattr(snap, "nav_links", []) or []):
                            target_norm = canonical_state_url(link, snap_norm)
                            if not target_norm or not same_origin(target_norm, base_url):
                                continue
                            fp_target = compute_state_fingerprint(target_norm, "unknown", [], base_url=base_url)
                            target_node_id = format_node_id(target_norm, "unknown", fp_target, base_url=base_url)

                            if target_node_id not in nodes:
                                nodes[target_node_id] = InteractionNode(
                                    id=target_node_id,
                                    url=target_norm,
                                    title="",
                                    discovered=True,
                                    visited=False,
                                    interactive_elements=[],
                                    evidence_sources=[f"link_from:{snap_norm}"],
                                    auth_status="unknown",
                                    state_fingerprint=fp_target,
                                )
                            else:
                                existing = nodes.get(target_node_id)
                                if existing:
                                    if f"link_from:{snap_norm}" not in existing.evidence_sources:
                                        existing.evidence_sources.append(f"link_from:{snap_norm}")
                                    target_node_id = existing.id

                            edge_id = f"{snap_node_id}->{target_node_id}:navigate:link"
                            if edge_id not in edges:
                                edges[edge_id] = InteractionEdge(
                                    id=edge_id,
                                    source=snap_node_id,
                                    target=target_node_id,
                                    trigger_action="navigate",
                                    trigger_element=f"a[href='{link}']",
                                    trigger_label=link,
                                    status="untested",
                                    evidence=f"Discovered dynamically on {snap_norm}",
                                    source_state=fp,
                                    target_state=fp_target,
                                )

                # Update interaction graph & coverage state strictly from observed evidence
                self._update_interaction_graph(nodes, edges, tc_to_run, base_url)
                current_metrics = calculate_coverage_metrics(nodes, edges, executed_tests)
                post_gaps = analyze_coverage_gaps(nodes, edges, executed_tests, pages)

                # Compute actual coverage gains strictly from execution evidence
                post_exercised_keys = {
                    d["element_id"] for d in current_metrics.get("exercised_element_details", []) if "element_id" in d
                }
                exercised_element_keys.update(post_exercised_keys)
                newly_exercised_els = sorted(list(post_exercised_keys - pre_exercised_keys))
                post_verified_trans = {e_id for e_id, e in edges.items() if e.status == "verified"}
                newly_verified_trans = sorted(list(post_verified_trans - pre_verified_trans))
                post_visited_routes = set(current_metrics.get("visited_pages_list", []))
                newly_visited_routes = sorted(list(post_visited_routes - pre_visited_routes))
                post_observed_els = current_metrics.get("observed_interactive_elements", 0)
                newly_observed_els_count = max(0, post_observed_els - pre_observed_els)

                has_coverage_gain = bool(
                    newly_exercised_els or newly_verified_trans or newly_visited_routes or newly_observed_els_count > 0
                )
                useful_evidence = (
                    has_coverage_gain
                    or bool(getattr(tc_to_run, "step_results", []))
                    or tc_to_run.status in ("passed", "failed")
                )

                if has_coverage_gain:
                    consecutive_zero_gain = 0
                else:
                    consecutive_zero_gain += 1

                # Check which targeted gaps were resolved
                post_gap_ids = {g.id for g in post_gaps}
                gaps_actually_covered = [g_id for g_id in targeted_gaps if g_id not in post_gap_ids]

                # Summarize top deferred competing candidates for decision trace
                deferred_summaries = []
                for def_c in ranked:
                    if def_c.test_case.id != tc_to_run.id and len(deferred_summaries) < 5:
                        def_reason = "Lower priority score" if def_c.is_executable else def_c.rejection_reason or "Deferred by policy"
                        deferred_summaries.append({
                            "test_id": def_c.test_case.id,
                            "total_score": round(def_c.score.total_score, 2),
                            "readiness": def_c.readiness,
                            "reason": def_reason,
                        })

                # Replanning & Candidate Pool Update
                if not attempt_persisted_durably:
                    # Critical safety control: Do not schedule retries if previous attempt failed durable persistence.
                    # A retry may proceed only after previous execution has been successfully preserved through a reliable durable mechanism.
                    candidate_pool.pop(target_sig, None)
                    result.notes.append(
                        f"Blocked retry for '{target_sig}': previous execution attempt failed durable persistence."
                    )
                elif tc_to_run.status == "passed":
                    # Successfully verified; remove from candidate pool
                    candidate_pool.pop(target_sig, None)
                elif outcome_kind == "transient_infrastructure" and self.config.retry_transient_failures:
                    # Eligible for retry if attempts budget remaining
                    if attempts_per_signature[target_sig] >= self.config.max_attempts_per_signature:
                        candidate_pool.pop(target_sig, None)
                else:
                    # Reproducible failure or blocked; remove from active pool
                    candidate_pool.pop(target_sig, None)

                # Generate follow-up candidates targeting newly discovered routes and unexercised elements
                new_followup_tests = self._generate_followup_candidates(
                    nodes=nodes,
                    edges=edges,
                    gaps=post_gaps,
                    pages=pages,
                    executed_tests=executed_tests,
                    candidate_pool=candidate_pool,
                    exercised_element_keys=exercised_element_keys,
                    base_url=base_url,
                )
                for nft in new_followup_tests:
                    n_sig = compute_test_signature(nft)
                    if n_sig not in candidate_pool and attempts_per_signature[n_sig] == 0:
                        candidate_pool[n_sig] = nft
                        total_candidates_generated += 1
                        # Dynamic historical evidence retrieval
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

                gaps = post_gaps

                # Log comprehensive prioritization and execution decision
                decisions_log.append({
                    "iteration": current_iteration,
                    "test_id": tc_to_run.id,
                    "test_signature": target_sig,
                    "attempt_number": attempt_num,
                    "status": tc_to_run.status,
                    "outcome_kind": outcome_kind,
                    "total_score": selected_candidate.score.total_score,
                    "score_breakdown": {
                        "risk": selected_candidate.score.risk_score,
                        "novelty": selected_candidate.score.novelty_score,
                        "uncertainty": selected_candidate.score.uncertainty_score,
                        "expected_coverage_gain": selected_candidate.score.expected_coverage_gain,
                        "cost_penalty": selected_candidate.score.execution_cost_penalty,
                    },
                    "selection_reason": f"Ranked highest executable candidate ({selected_candidate.readiness}) with total score {selected_candidate.score.total_score:.2f}",
                    "targeted_coverage_gaps": targeted_gaps,
                    "targeted_elements": targeted_elements,
                    "targeted_transitions": targeted_transitions,
                    "coverage_before": {
                        "page_coverage_pct": round(pre_metrics.get("page_coverage_pct", 0.0), 2),
                        "element_coverage_pct": round(pre_metrics.get("element_coverage_pct", 0.0), 2),
                        "transition_coverage_pct": round(pre_metrics.get("transition_coverage_pct", 0.0), 2),
                    },
                    "coverage_after": {
                        "page_coverage_pct": round(current_metrics.get("page_coverage_pct", 0.0), 2),
                        "element_coverage_pct": round(current_metrics.get("element_coverage_pct", 0.0), 2),
                        "transition_coverage_pct": round(current_metrics.get("transition_coverage_pct", 0.0), 2),
                    },
                    "newly_observed_elements_count": newly_observed_els_count,
                    "newly_exercised_elements": newly_exercised_els,
                    "newly_verified_transitions": newly_verified_trans,
                    "newly_visited_pages": newly_visited_routes,
                    "has_coverage_gain": has_coverage_gain,
                    "useful_evidence_produced": useful_evidence,
                    "gaps_actually_covered": gaps_actually_covered,
                    "competing_candidates_deferred": deferred_summaries,
                    "total_actions": total_browser_actions,
                    "consecutive_failures": consecutive_failures,
                    "consecutive_zero_gain": consecutive_zero_gain,
                    "explanation": selected_candidate.score.explanation,
                })
                completed_iterations += 1

                # Check budget exhaustion before no-progress stopping
                if completed_iterations >= self.config.max_iterations:
                    termination_reason = "iteration_budget_exhausted"
                    break
                if len(executed_tests) >= self.config.max_executed_tests:
                    termination_reason = "test_budget_exhausted"
                    break

                # Stop if consecutive zero coverage gain threshold reached
                if (
                    self.config.max_consecutive_zero_gain is not None
                    and consecutive_zero_gain >= self.config.max_consecutive_zero_gain
                ):
                    termination_reason = "no_marginal_coverage_gain"
                    break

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
                consecutive_zero_gain=consecutive_zero_gain,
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

    @staticmethod
    def _explain_termination(
        reason: str,
        iterations: int,
        executed_tests_count: int,
        elapsed_seconds: float,
        browser_actions: int,
        consecutive_failures: int,
        consecutive_zero_gain: int,
        config: AdaptiveExecutionConfig,
    ) -> str:
        """Provide human-readable explanation of why exploration stopped."""
        if reason == "iteration_budget_exhausted":
            return f"Exploration stopped: reached maximum configured iteration budget ({iterations}/{config.max_iterations})."
        elif reason == "test_budget_exhausted":
            return f"Exploration stopped: reached maximum configured test budget ({executed_tests_count}/{config.max_executed_tests})."
        elif reason == "time_budget_exhausted":
            return f"Exploration stopped: reached maximum elapsed time budget ({elapsed_seconds:.1f}s/{config.max_elapsed_seconds:.1f}s)."
        elif reason == "browser_action_budget_exhausted":
            return f"Exploration stopped: reached maximum browser action budget ({browser_actions}/{config.max_browser_actions})."
        elif reason == "consecutive_failure_limit_reached":
            return f"Exploration stopped: reached consecutive failure threshold ({consecutive_failures} failures)."
        elif reason == "no_marginal_coverage_gain":
            return f"Exploration stopped: {consecutive_zero_gain} consecutive executed tests produced zero marginal coverage gain."
        elif reason == "no_eligible_candidates":
            return "Exploration stopped: no further eligible candidate tests remaining in pool."
        elif reason == "coverage_target_reached":
            return f"Exploration completed: achieved target coverage threshold ({config.target_coverage_pct}%)."
        elif reason == "browser_unavailable":
            return "Exploration stopped: Playwright browser is unavailable."
        elif reason == "execution_error":
            return "Exploration stopped due to an unexpected execution error."
        return f"Exploration stopped with reason: {reason}."

    def _generate_followup_candidates(
        self,
        nodes: dict[str, InteractionNode],
        edges: dict[str, InteractionEdge],
        gaps: list[CoverageGap],
        pages: list[PageSnapshot],
        executed_tests: list[TestCase],
        candidate_pool: dict[str, TestCase],
        exercised_element_keys: set[str],
        base_url: str = "",
    ) -> list[TestCase]:
        """Synthesize safe, deduplicated follow-up tests targeting newly discovered routes and unexercised elements."""
        followups: list[TestCase] = []
        existing_signatures = {compute_test_signature(tc) for tc in executed_tests}
        existing_signatures.update(candidate_pool.keys())
        existing_ids = {tc.id for tc in executed_tests}
        existing_ids.update(tc.id for tc in candidate_pool.values())

        # 1. Gap-recommended tests from coverage analyzer
        gap_tests = generate_risk_based_tests(gaps, self.request, pages, executed_tests)
        for gt in gap_tests:
            sig = compute_test_signature(gt)
            if sig not in existing_signatures and gt.id not in existing_ids:
                existing_signatures.add(sig)
                existing_ids.add(gt.id)
                followups.append(gt)

        # 2. Follow-up tests for unvisited discovered routes
        for node_id, node in nodes.items():
            if len(followups) >= 6:
                break
            if not getattr(node, "visited", False):
                node_url = extract_node_url(node.url or node_id)
                already_targeted = any(
                    canonical_state_url(getattr(tc, "page_url", "") or "", base_url) == node_url
                    or any(canonical_state_url(getattr(a, "selector", "") or "", base_url) == node_url for a in getattr(tc, "actions", []) or [])
                    for tc in list(candidate_pool.values()) + executed_tests
                )
                if not already_targeted:
                    route_tc = TestCase(
                        id=f"FUNC-FOLLOWUP-ROUTE-{uuid4().hex[:6]}",
                        title=f"Explore discovered route {node.title or node_url}",
                        category="navigation",
                        priority="medium",
                        page_url=node_url,
                        provenance="adaptive_followup",
                        rationale=f"Addresses newly discovered application route '{node_url}'",
                        source_observation=f"Discovered state: {node_url}",
                        steps=[f"Navigate to {node_url}", "Verify container elements render without shell crash"],
                        actions=[
                            FunctionalAction(action="navigate", selector=node_url, description=f"Navigate to {node_url}"),
                            FunctionalAction(action="wait_for", selector="body", description="Wait for page body"),
                            FunctionalAction(action="assert_visible", selector="body", expected="body", description="Verify page body visible"),
                        ],
                        expected="Discovered route renders without navigation error",
                    )
                    if validate_functional_test_case(route_tc, base_url):
                        is_safe, _ = validate_safety_pre_execution(route_tc, self.request)
                        if is_safe:
                            sig = compute_test_signature(route_tc)
                            if sig not in existing_signatures and route_tc.id not in existing_ids:
                                existing_signatures.add(sig)
                                existing_ids.add(route_tc.id)
                                followups.append(route_tc)

        # 3. Follow-up tests for unexercised interactive elements on visited or newly discovered pages
        for node_id, node in nodes.items():
            if len(followups) >= 6:
                break
            node_url = extract_node_url(node.url or node_id)
            for el in getattr(node, "interactive_elements", []) or []:
                if len(followups) >= 6:
                    break
                el_key = extract_stable_element_id(el, node_url)
                if el_key in exercised_element_keys:
                    continue

                tag = (el.get("tag") or "").lower()
                sel = (el.get("selector") or "").strip()
                if not sel and el.get("id"):
                    sel = f"#{el['id']}"
                if not sel:
                    continue

                # Deduplicate: check if any candidate in pool already targets this selector on this route
                already_targets_el = any(
                    canonical_state_url(getattr(tc, "page_url", "") or "", base_url) == node_url
                    and any(getattr(a, "selector", "") == sel for a in getattr(tc, "actions", []) or [])
                    for tc in list(candidate_pool.values()) + executed_tests
                )
                if already_targets_el:
                    continue

                # Safety checks
                if not self.request.allow_mutations and tag in ("input", "textarea", "select"):
                    continue

                act_type = "fill" if tag in ("input", "textarea") else ("select" if tag == "select" else "click")
                probe_action = FunctionalAction(
                    action=act_type,
                    selector=sel,
                    value="Safe Test Input" if act_type == "fill" else "",
                    description=f"Interact with {tag} {sel}",
                )
                if is_dangerous_consequential_action(probe_action):
                    continue

                el_label = (el.get("text") or el.get("aria_label") or el.get("id") or sel)[:30]
                if act_type == "fill":
                    actions = [
                        FunctionalAction(action="navigate", selector=node_url, description=f"Navigate to {node_url}"),
                        FunctionalAction(action="wait_for", selector=sel, description=f"Wait for {sel}"),
                        FunctionalAction(action="fill", selector=sel, value="Safe Test Input", description=f"Fill {sel}"),
                        FunctionalAction(action="assert_visible", selector=sel, expected=sel, description=f"Verify {sel} visible"),
                    ]
                    cat = "flow"
                else:
                    actions = [
                        FunctionalAction(action="navigate", selector=node_url, description=f"Navigate to {node_url}"),
                        FunctionalAction(action="wait_for", selector=sel, description=f"Wait for {sel}"),
                        FunctionalAction(action="click", selector=sel, description=f"Click {sel}"),
                        FunctionalAction(action="assert_visible", selector="body", expected="body", description="Verify interface responsive"),
                    ]
                    cat = "ui"

                followup_tc = TestCase(
                    id=f"FUNC-FOLLOWUP-EL-{uuid4().hex[:6]}",
                    title=f"Interact with {tag} '{el_label}' on {node_url}",
                    category=cat,
                    priority="medium",
                    page_url=node_url,
                    provenance="adaptive_followup",
                    rationale=f"Targets unexercised interactive element {el_key}",
                    source_observation=f"Observed element: {el_key}",
                    steps=[f"Navigate to {node_url}", f"Interact with {sel}", "Verify interface responsiveness"],
                    actions=actions,
                    expected=f"Element {sel} interaction succeeds without unhandled application error",
                )

                if validate_functional_test_case(followup_tc, base_url):
                    is_safe, _ = validate_safety_pre_execution(followup_tc, self.request)
                    if is_safe:
                        sig = compute_test_signature(followup_tc)
                        if sig not in existing_signatures and followup_tc.id not in existing_ids:
                            existing_signatures.add(sig)
                            existing_ids.add(followup_tc.id)
                            followups.append(followup_tc)

        return followups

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
        consecutive_zero_gain: int = 0,
        total_browser_actions: int = 0,
        termination_reason: str = "no_eligible_candidates",
        baseline_metrics: dict[str, Any] | None = None,
        current_metrics: dict[str, Any] | None = None,
        nodes: dict[str, InteractionNode] | None = None,
        edges: dict[str, InteractionEdge] | None = None,
        decisions_log: list[dict[str, Any]] | None = None,
        iteration_traces: list[dict[str, Any]] | None = None,
        execution_error: str | None = None,
        persistence_errors: list[str] | None = None,
    ) -> dict[str, Any]:
        """Safely calculate metrics, assemble telemetry, and merge test cases into RunResult."""
        b_metrics = baseline_metrics or {}
        c_metrics = current_metrics or {}
        curr_nodes = nodes or {}
        curr_edges = edges or {}
        try:
            final_metrics = calculate_coverage_metrics(curr_nodes, curr_edges, executed_tests)
        except Exception:
            final_metrics = dict(c_metrics)

        final_elapsed = round(time.perf_counter() - start_time, 2)
        flaky_sigs, defect_sigs, flaky_det, defect_det, outcome_cls = classify_test_outcomes(
            result.execution_attempts, current_application_name=self.request.application_name
        )

        termination_expl = self._explain_termination(
            reason=termination_reason,
            iterations=completed_iterations,
            executed_tests_count=len(executed_tests),
            elapsed_seconds=final_elapsed,
            browser_actions=total_browser_actions,
            consecutive_failures=consecutive_failures,
            consecutive_zero_gain=consecutive_zero_gain,
            config=self.config,
        )

        telemetry = {
            "enabled": True,
            "termination_reason": termination_reason,
            "termination_explanation": termination_expl,
            "iterations_completed": completed_iterations,
            "candidates_generated": total_candidates_generated,
            "candidates_selected": candidates_selected_count,
            "tests_executed": len(executed_tests),
            "attempts_count": len(result.execution_attempts),
            "retries_count": total_retries,
            "consecutive_failures": consecutive_failures,
            "consecutive_zero_gain": consecutive_zero_gain,
            "execution_error": execution_error,
            "persistence_errors": list(persistence_errors or []),
            "persistence_status": "incomplete" if persistence_errors else "durable",
            "durable_checkpoint_verified": False if persistence_errors else True,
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
                "initial_page_coverage_pct": round(b_metrics.get("page_coverage_pct", 0.0), 2),
                "final_page_coverage_pct": round(final_metrics.get("page_coverage_pct", 0.0), 2),
                "initial_element_coverage_pct": round(b_metrics.get("element_coverage_pct", 0.0), 2),
                "final_element_coverage_pct": round(final_metrics.get("element_coverage_pct", 0.0), 2),
                "initial_transition_coverage_pct": round(b_metrics.get("transition_coverage_pct", 0.0), 2),
                "final_transition_coverage_pct": round(final_metrics.get("transition_coverage_pct", 0.0), 2),
                "total_newly_exercised_elements": max(0, final_metrics.get("exercised_interactive_elements", 0) - b_metrics.get("exercised_interactive_elements", 0)),
                "total_newly_verified_transitions": max(0, final_metrics.get("verified_transitions", 0) - b_metrics.get("verified_transitions", 0)),
            },
            "prioritization_decisions": list(decisions_log or []),
            "decisions_log": list(decisions_log or []),
            "browser_actions_executed": total_browser_actions,
            "initial_coverage": b_metrics,
            "final_coverage": final_metrics,
            "iterations_executed": completed_iterations,
            "max_iterations": self.config.max_iterations,
            "max_browser_actions": self.config.max_browser_actions,
            "time_elapsed_seconds": final_elapsed,
            "max_execution_time_seconds": self.config.max_elapsed_seconds,
            "candidates_selected_count": candidates_selected_count,
            "total_candidates_generated": total_candidates_generated,
        }

        # Update RunResult in-place
        if persistence_errors:
            result.notes.append("Incomplete persistence: 1 or more execution attempts failed durable storage.")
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

        # Merge all attempts' transition_verifications from result.execution_attempts onto result.test_cases
        attempts_by_test: dict[str, list[TransitionVerificationResult]] = defaultdict(list)
        for att in getattr(result, "execution_attempts", []) or []:
            if att.test_id and getattr(att, "transition_verifications", None):
                attempts_by_test[att.test_id].extend(att.transition_verifications)

        for tc in result.test_cases:
            if tc.id in attempts_by_test:
                seen_att_ids: set[str] = set()
                merged_tvs: list[TransitionVerificationResult] = []
                for tv in attempts_by_test[tc.id]:
                    tv_att_id = getattr(tv, "attempt_id", "") or getattr(tv, "transition_id", "") or id(tv)
                    if tv_att_id not in seen_att_ids:
                        seen_att_ids.add(tv_att_id)
                        merged_tvs.append(tv)
                for tv in getattr(tc, "transition_verifications", []) or []:
                    tv_att_id = getattr(tv, "attempt_id", "") or getattr(tv, "transition_id", "") or id(tv)
                    if tv_att_id not in seen_att_ids:
                        seen_att_ids.add(tv_att_id)
                        merged_tvs.append(tv)
                tc.transition_verifications = merged_tvs
                if merged_tvs:
                    tc.retry_count = merged_tvs[-1].retry_count
                    tc.execution_id = merged_tvs[-1].execution_id
                    if merged_tvs[0].sequence_idx is not None:
                        tc.sequence_idx = merged_tvs[0].sequence_idx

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
        tc_auth = getattr(test_case, "auth_status", "anonymous") or "anonymous"
        target_node = ((nodes.find_node(target_url, auth_status=tc_auth) if hasattr(nodes, 'find_node') else nodes.get(target_url)) or nodes.get(target_url)) if target_url else None
        if target_node:
            if getattr(test_case, "status", "") in ("passed", "failed"):
                target_node.visited = True

        status = getattr(test_case, "status", "")
        step_results = getattr(test_case, "step_results", []) or []
        actions = getattr(test_case, "actions", []) or []

        # If no step results exist, evidence is missing or ambiguous — leave transitions unverified
        if not step_results:
            return

        current_state = target_node.id if target_node else (target_url or base_url)
        transition_verifications = getattr(test_case, "transition_verifications", []) or []

        for idx, action in enumerate(actions):
            act_name = getattr(action, "action", "")
            sel = getattr(action, "selector", "") or getattr(action, "value", "")
            if not act_name:
                continue

            matched_tv = None
            if transition_verifications:
                for tv in transition_verifications:
                    tv_step = getattr(tv, "step_index", None) if hasattr(tv, "step_index") else (tv.get("step_index") if isinstance(tv, dict) else None)
                    tv_act = getattr(tv, "action_type", None) or getattr(tv, "action", "") or (tv.get("action_type") or tv.get("action") if isinstance(tv, dict) else "")
                    if tv_step is not None and tv_step == (idx + 1):
                        matched_tv = tv
                        break
                    elif tv_act == act_name:
                        matched_tv = tv
                        break

            # Match step result by index or action
            matched_sr = None
            if idx < len(step_results) and step_results[idx].action == act_name:
                matched_sr = step_results[idx]
            else:
                for sr in step_results:
                    if sr.action == act_name:
                        matched_sr = sr
                        break

            if not matched_sr and not matched_tv:
                continue

            if matched_tv:
                new_status = getattr(matched_tv, "status", "") or (matched_tv.get("status") if isinstance(matched_tv, dict) else "")
                tv_ev = getattr(matched_tv, "evidence", []) or (matched_tv.get("evidence") if isinstance(matched_tv, dict) else [])
                evidence_text = "; ".join(tv_ev) if isinstance(tv_ev, list) else str(tv_ev)
                tv_src = getattr(matched_tv, "source_state", "") or (matched_tv.get("source_state") if isinstance(matched_tv, dict) else "")
                if tv_src:
                    current_state = tv_src
            else:
                step_status = getattr(matched_sr, "status", "")
                if step_status == "passed" and status == "passed":
                    new_status = "verified"
                elif step_status in ("failed", "error") or status in ("failed", "error"):
                    new_status = "failed"
                elif status == "blocked" or step_status == "blocked":
                    new_status = "blocked"
                else:
                    new_status = "untested"
                evidence_text = f"Executed step {matched_sr.step_number} in {test_case.id}: {matched_sr.actual_state or 'Observed'}"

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

            if not dest_state and matched_tv:
                dest_state = getattr(matched_tv, "target_state", "") or (matched_tv.get("target_state") if isinstance(matched_tv, dict) else "")

            if dest_state:
                edge_id = f"{current_state}->{dest_state}:{act_name}:{sel}"
                target_edge = edges.get(edge_id)
                if not target_edge:
                    for e in edges.values():
                        if e.trigger_action == act_name:
                            norm_e_src = extract_node_url(e.source)
                            norm_c_src = extract_node_url(current_state)
                            norm_e_tgt = extract_node_url(e.target)
                            norm_d_tgt = extract_node_url(dest_state)
                            if norm_e_src and norm_c_src and norm_e_src == norm_c_src and norm_e_tgt and norm_d_tgt and norm_e_tgt == norm_d_tgt:
                                target_edge = e
                                break

                t_run = getattr(test_case, "run_id", "") or (getattr(matched_tv, "run_id", "") if matched_tv else "") or getattr(self.request, "run_id", "")
                t_retry = int(getattr(test_case, "retry_count", 0) or (getattr(matched_tv, "retry_count", 0) if matched_tv else 0) or 0)
                t_exec_id = getattr(test_case, "execution_id", "") or (getattr(matched_tv, "execution_id", "") if matched_tv else "")
                t_seq = getattr(matched_tv, "sequence_idx", None) if matched_tv else getattr(test_case, "sequence_idx", None)
                t_step = getattr(matched_tv, "step_index", None) if matched_tv else (getattr(matched_sr, "step_number", None) if matched_sr else None)
                t_id = (getattr(matched_tv, "attempt_id", "") or getattr(matched_tv, "transition_id", "")) if matched_tv else ""
                if not t_id and t_step is not None:
                    t_id = f"{t_run}:{test_case.id}:{t_exec_id}:{t_step}" if t_exec_id else (f"{t_run}_{test_case.id}_retry_{t_retry}_step_{t_step}" if t_retry > 0 else f"{t_run}_{test_case.id}_step_{t_step}")

                attempt_record = {
                    "attempt_id": t_id,
                    "step_index": t_step,
                    "retry_count": t_retry,
                    "run_id": t_run,
                    "execution_id": t_exec_id,
                    "sequence_idx": t_seq,
                    "test_id": test_case.id,
                    "source_state": current_state,
                    "target_state": dest_state,
                    "action": act_name,
                    "selector": sel,
                    "status": new_status,
                    "evidence": evidence_text,
                    "timestamp": getattr(matched_tv, "timestamp", "") if matched_tv else "",
                }
                if target_edge is not None:
                    target_edge.record_attempt(attempt_record)
                else:
                    new_edge = InteractionEdge(
                        id=edge_id,
                        source=current_state,
                        target=dest_state,
                        trigger_action=act_name,
                        trigger_element=sel,
                        trigger_label=getattr(action, "description", "") or sel,
                        status=new_status,
                        evidence=evidence_text,
                    )
                    new_edge.record_attempt(attempt_record)
                    edges[edge_id] = new_edge

                if dest_state in nodes and new_status == "verified":
                    nodes[dest_state].visited = True
                    current_state = dest_state
            elif sel:
                # If no destination state was identified, match existing edges strictly by action and selector
                for edge in edges.values():
                    if edge.trigger_action != act_name:
                        continue
                    norm_edge_src = canonical_state_url(edge.source, base_url) if edge.source else ""
                    norm_curr_src = canonical_state_url(current_state, base_url) if current_state else ""
                    if norm_edge_src and norm_curr_src and norm_edge_src != norm_curr_src:
                        continue
                    if edge.trigger_element and (sel == edge.trigger_element or edge.trigger_element in sel or sel in edge.trigger_element):
                        t_run = getattr(test_case, "run_id", "") or (getattr(matched_tv, "run_id", "") if matched_tv else "") or getattr(self.request, "run_id", "")
                        t_retry = int(getattr(test_case, "retry_count", 0) or (getattr(matched_tv, "retry_count", 0) if matched_tv else 0) or 0)
                        t_exec_id = getattr(test_case, "execution_id", "") or (getattr(matched_tv, "execution_id", "") if matched_tv else "")
                        t_seq = getattr(matched_tv, "sequence_idx", None) if matched_tv else getattr(test_case, "sequence_idx", None)
                        t_step = getattr(matched_tv, "step_index", None) if matched_tv else (getattr(matched_sr, "step_number", None) if matched_sr else None)
                        t_id = (getattr(matched_tv, "attempt_id", "") or getattr(matched_tv, "transition_id", "")) if matched_tv else ""
                        if not t_id and t_step is not None:
                            t_id = f"{t_run}:{test_case.id}:{t_exec_id}:{t_step}" if t_exec_id else (f"{t_run}_{test_case.id}_retry_{t_retry}_step_{t_step}" if t_retry > 0 else f"{t_run}_{test_case.id}_step_{t_step}")

                        attempt_record = {
                            "attempt_id": t_id,
                            "step_index": t_step,
                            "retry_count": t_retry,
                            "run_id": t_run,
                            "execution_id": t_exec_id,
                            "sequence_idx": t_seq,
                            "test_id": test_case.id,
                            "source_state": edge.source,
                            "target_state": edge.target,
                            "action": act_name,
                            "selector": sel,
                            "status": new_status,
                            "evidence": f"Executed step {matched_sr.step_number} in {test_case.id}: {matched_sr.actual_state or 'Observed'}",
                            "timestamp": getattr(matched_tv, "timestamp", "") if matched_tv else "",
                        }
                        edge.record_attempt(attempt_record)
