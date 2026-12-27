"""Deterministic State-Dependent DAG Workflow Execution Engine (Phase 7.3.4).

Executes synthesized workflow DAGs using Playwright with:
- Deterministic topological DAG scheduling with alternative step fallback support.
- Precondition and postcondition evaluation (url_matches, element_visible, element_hidden,
  text_present, element_count, attribute_equals, auth_state, natural_image_dimensions,
  no_console_errors, no_failed_requests).
- Independent Runtime Safety Gate enforcing origin, route, mutation, and consequential boundaries.
- Discrete step execution semantics for ACTION, NAVIGATION, OBSERVATION, and ASSERTION.
- State-aware transition verification via TransitionVerifier.
- Real-time step and workflow result persistence in SQLite.
- Credential and sensitive data redaction.
"""
from __future__ import annotations

import copy
import logging
import re
import time
from datetime import datetime, timezone
from typing import Any, Callable
from urllib.parse import urljoin, urlparse
from uuid import uuid4

logger = logging.getLogger(__name__)

from qa_agent.core.database import (
    clear_execution_in_flight,
    is_execution_action_in_flight,
    quarantine_execution_in_flight,
    renew_execution_lock,
    save_workflow_execution,
    save_workflow_step_execution,
    set_execution_in_flight,
    verify_execution_lock,
)
from qa_agent.core.models import (
    Credentials,
    ReadOnlyAssurance,
    SideEffectClassification,
    StepCondition,
    SynthesizedWorkflow,
    SynthesizedWorkflowStep,
    WorkflowExecutionOutcome,
    WorkflowExecutionReport,
    WorkflowStepOutcome,
    WorkflowStepExecutionRecord,
    WorkflowStepType,
)
from qa_agent.browsering.element_resolver import ElementRegistry, ElementResolver
from qa_agent.browsering.interactivity import wait_for_page_age, wait_until_interactive
from qa_agent.browsering.page_analyzer import wait_until_settled
from qa_agent.browsering.sessions import start_browser
from qa_agent.core.redaction import redact_text
from qa_agent.logic import observable_conditions
from qa_agent.logic.application_state import capture_application_state
from qa_agent.logic.functional_planner import (
    DANGER_PATTERNS,
    is_dangerous_consequential_action,
)
from qa_agent.logic.network_guard import (  # noqa: F401  (interceptor re-exported for compatibility)
    CONTEXT_OPTIONS,
    DANGEROUS_ROUTE_PATTERNS,
    WorkflowNetworkInterceptor,
    is_dangerous_route,
)
from qa_agent.logic.safety import (
    is_workflow_mutation_authorized,
    resolve_url,
    same_origin,
    validate_network_target_safety,
)
from qa_agent.logic.state_intelligence import (
    canonical_state_url,
    classify_authentication_state,
    extract_dom_context_flags,
)
from qa_agent.logic.transition_verifier import TransitionVerifier


# ===========================================================================
# 1. DAG Scheduler
# ===========================================================================

class DAGScheduler:
    """Deterministic scheduler for SynthesizedWorkflow DAG execution."""

    def __init__(self, workflow: SynthesizedWorkflow) -> None:
        self.workflow = workflow
        self.step_ids = sorted(workflow.steps.keys())
        self.roots: list[str] = []
        self.alternatives_map: dict[str, list[str]] = {}
        self.alt_to_primary: dict[str, str] = {}
        for sid, step in workflow.steps.items():
            self.alternatives_map[sid] = list(step.alternative_step_ids)
            for alt in step.alternative_step_ids:
                self.alt_to_primary[alt] = sid

    def validate(self) -> tuple[bool, str]:
        """Validate DAG acyclicity, root presence, and prerequisite existence."""
        valid, err = self.workflow.validate_dag()
        if not valid:
            return False, err
        self.roots = list(self.workflow.root_step_ids)
        return True, "Valid DAG"

    def get_ready_steps(
        self,
        completed_steps: dict[str, str],
        active_fallbacks: set[str] | None = None,
    ) -> list[str]:
        """Return deterministically sorted list of steps whose prerequisites are satisfied.
        
        Prerequisite evaluation:
        - Prerequisite P is satisfied if completed_steps[P] == PASSED.
        - Prerequisite P is also satisfied if P failed, was blocked, or was inconclusive,
          but an alternative step for P has completed with PASSED.
        - Alternative steps are scheduled sequentially if their primary step failed/blocked/inconclusive.
        """
        ready: list[str] = []
        fallbacks = active_fallbacks or set()

        for sid in self.step_ids:
            # Skip steps already executed, blocked, or skipped
            if sid in completed_steps:
                continue

            # If sid is an alternative step:
            if sid in self.alt_to_primary:
                primary_sid = self.alt_to_primary[sid]
                primary_status = completed_steps.get(primary_sid)
                # If primary succeeded, alternative is not needed
                if primary_status == WorkflowStepOutcome.PASSED.value:
                    continue
                # If primary hasn't run yet, alternative is not ready
                if primary_status is None:
                    continue
                # If primary failed, blocked, or inconclusive:
                if primary_status not in (
                    WorkflowStepOutcome.FAILED.value,
                    WorkflowStepOutcome.BLOCKED.value,
                    WorkflowStepOutcome.INCONCLUSIVE.value,
                ) or sid not in fallbacks:
                    continue

                # Deterministic sequential fallback ordering for multiple alternatives
                alts = self.alternatives_map.get(primary_sid, [])
                if sid in alts:
                    idx = alts.index(sid)
                    earlier_alts = alts[:idx]
                    # If an earlier alternative already passed, this alternative is unneeded
                    if any(completed_steps.get(a) == WorkflowStepOutcome.PASSED.value for a in earlier_alts):
                        continue
                    # If any earlier alternative has not completed yet, wait for it
                    if any(a not in completed_steps for a in earlier_alts):
                        continue

            step = self.workflow.steps[sid]
            prereqs_satisfied = True

            for p in step.prerequisites:
                p_status = completed_steps.get(p)
                if p_status == WorkflowStepOutcome.PASSED.value:
                    continue
                
                # Check if an alternative for prerequisite p passed
                p_alts = self.alternatives_map.get(p, [])
                p_alt_passed = any(completed_steps.get(alt) == WorkflowStepOutcome.PASSED.value for alt in p_alts)
                if p_alt_passed:
                    continue

                # Prerequisite not satisfied
                prereqs_satisfied = False
                break

            if prereqs_satisfied:
                ready.append(sid)

        return sorted(ready)

    def identify_blocked_steps(
        self,
        completed_steps: dict[str, str],
    ) -> dict[str, str]:
        """Identify unexecuted steps that are permanently blocked by failed prerequisites."""
        blocked: dict[str, str] = {}

        for sid in self.step_ids:
            if sid in completed_steps:
                continue
            step = self.workflow.steps[sid]
            for p in step.prerequisites:
                p_status = completed_steps.get(p)
                if p_status in (
                    WorkflowStepOutcome.FAILED.value,
                    WorkflowStepOutcome.BLOCKED.value,
                    WorkflowStepOutcome.INCONCLUSIVE.value,
                ):
                    # Check if an alternative step exists and has not yet failed
                    p_alts = self.alternatives_map.get(p, [])
                    alt_survived = any(
                        completed_steps.get(alt) not in (
                            WorkflowStepOutcome.FAILED.value,
                            WorkflowStepOutcome.BLOCKED.value,
                            WorkflowStepOutcome.INCONCLUSIVE.value,
                            WorkflowStepOutcome.SKIPPED.value,
                        )
                        for alt in p_alts
                    ) if p_alts else False

                    if not alt_survived:
                        blocked[sid] = f"Prerequisite step '{p}' failed ({p_status}) without valid alternative path."
                        break
        return blocked


def validate_target_url(url: str) -> tuple[bool, str]:
    """Validate target URL safety before browser navigation."""
    if not url or not isinstance(url, str):
        return False, "Target URL is empty or missing."
    try:
        ok_net, net_reason = validate_network_target_safety(url)
        if not ok_net:
            return False, net_reason
        path = urlparse(url.strip()).path
        if is_dangerous_route(path):
            return False, f"Target URL contains destructive route path '{path}'."
        return True, "Valid target URL"
    except Exception as exc:
        return False, f"Target URL parse error: {exc}"


# ===========================================================================
# 2. Runtime Safety Gate
# ===========================================================================

class WorkflowRuntimeSafetyGate:
    """Mandatory runtime safety gate for all executable workflow steps.
    
    Validates origin, route semantics, dangerous endpoints, mutations, and consequential operations.
    Never relies solely on workflow.read_only or step.read_only_assurance.
    """

    DANGEROUS_ROUTE_PATTERNS = DANGEROUS_ROUTE_PATTERNS

    CART_MUTATION_SELECTORS = [
        "add-to-cart", "btn-add-to-cart", "add_to_cart", "addtocart",
        "remove-from-cart", "delete-item", "empty-cart", "clear-cart",
        "update-qty", "increase-qty", "decrease-qty",
    ]

    def __init__(self, base_url: str = "", allow_mutations: bool = False) -> None:
        self.base_url = base_url
        self.allow_mutations = allow_mutations

    def evaluate_safety(
        self,
        step: SynthesizedWorkflowStep,
        current_url: str = "",
    ) -> tuple[bool, str]:
        """Perform strict multi-factor safety evaluation before any step executes."""
        action = step.action
        step_type = step.step_type

        # Pure observation or assertion steps with NO_INTERACTION:
        # Verify that claimed observation steps do not conceal interactive actions or consequential targets
        if step_type in (WorkflowStepType.OBSERVATION.value, WorkflowStepType.ASSERTION.value):
            if action and action.action in ("click", "fill", "select", "hover", "press", "navigate", "submit", "form_submit"):
                pass  # Interactive action claimed as observation must undergo full safety checks below
            elif step.side_effect == SideEffectClassification.NO_INTERACTION.value:
                sel_text = f"{action.selector if action else ''} {action.value if action else ''}".lower()
                if not any(kw in sel_text for kw in ("pay", "checkout", "buy", "transfer", "delete", "purchase")):
                    return True, "Safe: Read-only observational/assertion step."

        # Target and route resolution
        target = step.target or (action.selector if action else "") or (action.value if action else "")
        # A blank tab has no origin of its own; the authorized one is the configured target.
        eff_url = current_url if str(current_url).lower().startswith(("http://", "https://")) else (self.base_url or current_url)

        # 1. Navigation Route Safety
        if step_type == WorkflowStepType.NAVIGATION.value or (action and action.action == "navigate"):
            nav_target = action.selector or action.value or step.target
            if not nav_target:
                return False, "Blocked: Navigation action lacks target destination."

            # Dangerous protocol check
            if nav_target.lower().startswith(("javascript:", "data:", "file:", "vbscript:")):
                return False, f"Blocked: Dangerous navigation scheme '{nav_target}'."

            # Resolve relative path and enforce network target safety (SSRF, metadata, private IPs, host-gateway)
            clean_nav = nav_target.strip()
            is_strictly_relative = (
                clean_nav.startswith(("/", "#"))
                and not clean_nav.startswith(("//", "/\\"))
                and "://" not in clean_nav
            )
            resolved_target = resolve_url(eff_url, clean_nav) if eff_url and clean_nav.startswith(("/", "#")) else clean_nav
            if eff_url or not is_strictly_relative:
                ok_net, net_reason = validate_network_target_safety(resolved_target)
                if not ok_net:
                    return False, f"Blocked: {net_reason}"

                # Same-origin enforcement
                if not same_origin(resolved_target, eff_url):
                    return False, f"Blocked: Navigation to external origin '{nav_target}' prohibited without explicit cross-origin policy."

            # Dangerous route semantics check (same-origin /logout, /delete-account)
            if is_dangerous_route(resolved_target):
                return False, f"Blocked: Navigation to destructive or session-terminating route '{nav_target}' prohibited."

            return True, "Safe: Valid same-origin navigation target."

        # 2. Consequential Financial & Account Operations Check
        if action:
            if is_dangerous_consequential_action(action):
                return False, f"Blocked: Consequential financial or purchase operation '{action.action}' on '{action.selector}' is prohibited."

            sel_text = f"{action.selector or ''} {action.value or ''} {action.description or ''}".lower()
            for kw in ("pay", "checkout", "buy", "transfer", "delete", "purchase"):
                if re.search(rf"\b{kw}\b|[_-]{kw}[_-]|[_-]{kw}\b|\b{kw}[_-]", sel_text):
                    return False, f"Blocked: Consequential operation '{kw}' detected in '{action.selector}'."

            # Malicious script / DOM injection patterns
            for text_field in (action.selector, action.value, action.description):
                if text_field and any(re.search(pat, text_field, re.IGNORECASE) for pat in DANGER_PATTERNS):
                    return False, f"Blocked: Malicious injection or unsafe pattern detected in action parameter."

        # 3. Cart Mutation vs. Cart Inspection
        if action:
            sel_lower = (action.selector or "").lower()
            val_lower = (action.value or "").lower()
            if any(cm in sel_lower or cm in val_lower for cm in self.CART_MUTATION_SELECTORS):
                if not self.allow_mutations:
                    return False, f"Blocked: Cart mutation control '{action.selector}' requires explicit allow_mutations=True authorization."

        # 4. Form Submission Safety
        if action:
            is_submit_action = action.action in ("submit", "form_submit")
            is_submit_control = "submit" in (action.selector or "").lower()
            is_persistent_mutation = step.side_effect in (
                SideEffectClassification.PERSISTENT_MUTATION.value,
                SideEffectClassification.CONSEQUENTIAL.value,
            )
            if step.side_effect != SideEffectClassification.READ_ONLY_QUERY.value:
                if (is_submit_action or is_submit_control or is_persistent_mutation) and not self.allow_mutations:
                    return False, f"Blocked: Form submission or persistent mutation on '{action.selector}' requires explicit allow_mutations=True authorization."

        # 5. Unknown Side-Effects
        if step.side_effect == SideEffectClassification.UNCERTAIN_INTERACTION.value:
            # If step is an unverified search query submission, check if safe policy exists
            if step.target_capability == "search_engine":
                # Safe search query without dangerous keywords is allowed with warning
                return True, "Approved: Read-only search query execution under observed GET policy."
            return False, f"Blocked: Step '{step.step_id}' has UNCERTAIN_INTERACTION side effects without explicit safe policy."

        return True, "Safe: Action passed runtime safety gate."


# ===========================================================================
# 3. Precondition & Postcondition Evaluator
# ===========================================================================

class StepConditionEvaluator:
    """Evaluates declarative StepCondition instances against live Playwright page or DOM state."""

    def __init__(
        self,
        page: Any = None,
        console_errors: list[str] | None = None,
        failed_requests: list[str] | None = None,
        client_errors: list[str] | None = None,
        blocked_requests: list[dict[str, Any]] | None = None,
        observation: observable_conditions.ObservationContext | None = None,
    ) -> None:
        self.page = page
        self.observation = observation or observable_conditions.ObservationContext(page)
        self.console_errors = console_errors if console_errors is not None else []
        self.failed_requests = failed_requests if failed_requests is not None else []
        self.client_errors = client_errors if client_errors is not None else []
        self.blocked_requests = blocked_requests if blocked_requests is not None else []

    # Conditions about the page may become true a moment later; counters of past events cannot.
    _NEVER_AWAITED = frozenset({
        "no_console_errors", "no_failed_requests", "no_client_errors", "no_http_errors", "no_blocked_requests", "no_page_errors",
    })

    def await_condition(self, condition: StepCondition) -> dict[str, Any]:
        """Evaluate a condition, re-checking until it holds or its own timeout expires."""
        started = time.perf_counter()
        result = self.evaluate_condition(condition)
        if self.page is None or condition.condition_type in self._NEVER_AWAITED:
            return result
        deadline = started + max(0, condition.timeout_ms) / 1000.0
        while not result["passed"] and not result.get("unsupported") and time.perf_counter() < deadline:
            try:
                self.page.wait_for_timeout(80)
            except Exception:
                break
            if not isinstance(getattr(self.page, "url", None), str):
                break  # not a live page, so waiting cannot change the outcome
            result = self.evaluate_condition(condition)
        result["waited_ms"] = round((time.perf_counter() - started) * 1000.0, 1)
        return result

    def evaluate_condition(self, condition: StepCondition) -> dict[str, Any]:
        """Evaluate a single StepCondition and return structured evidence result."""
        ctype = condition.condition_type
        target = condition.target or ""
        expected = condition.expected_value
        result = {
            "condition_type": ctype,
            "target": target,
            "expected_value": expected,
            "actual_value": None,
            "passed": False,
            "evidence": "",
            "error": "",
        }

        if self.page is None:
            if ctype not in ("no_console_errors", "no_failed_requests", "no_client_errors", "no_http_errors", "no_blocked_requests"):
                result["error"] = "Playwright page context unavailable for condition evaluation."
                return result

        try:
            if ctype == "url_matches":
                actual_url = getattr(self.page, "url", "") or ""
                result["actual_value"] = actual_url
                if not target:
                    result["passed"] = True
                    result["evidence"] = f"Page URL '{actual_url}' observed."
                elif target == actual_url:
                    result["passed"] = True
                    result["evidence"] = f"Page URL exact match: {actual_url}."
                elif target.startswith(("/", "#")) and actual_url.endswith(target):
                    result["passed"] = True
                    result["evidence"] = f"Page URL matches relative target: {actual_url}."
                elif re.search(re.escape(target), actual_url, re.IGNORECASE):
                    result["passed"] = True
                    result["evidence"] = f"Page URL pattern match: {actual_url}."
                else:
                    result["passed"] = False
                    result["evidence"] = f"URL mismatch. Expected: '{target}', Actual: '{actual_url}'."

            elif ctype == "element_visible":
                if not target:
                    result["error"] = "Target selector is empty."
                    return result
                try:
                    locator = self.page.locator(target).first
                    is_vis = locator.is_visible(timeout=condition.timeout_ms)
                    # For root containers (body, html) that may have height 0 in modern SPA flex layouts:
                    if not is_vis and any(tag in target for tag in ("body", "html")):
                        try:
                            st = self.page.evaluate(
                                f"() => {{ const el = document.querySelector('{target}'); if (!el) return null; const s = window.getComputedStyle(el); return {{ display: s.display, visibility: s.visibility }}; }}"
                            )
                            if st and st.get("display") != "none" and st.get("visibility") != "hidden":
                                is_vis = True
                        except Exception:
                            pass
                    result["actual_value"] = is_vis
                    result["passed"] = bool(is_vis == expected if isinstance(expected, bool) else is_vis)
                    result["evidence"] = f"Element '{target}' visibility: {is_vis}."
                except Exception as exc:
                    result["actual_value"] = False
                    result["passed"] = False
                    result["evidence"] = f"Element '{target}' not visible or unavailable: {exc}"

            elif ctype == "element_hidden":
                if not target:
                    result["error"] = "Target selector is empty."
                    return result
                try:
                    locator = self.page.locator(target).first
                    is_vis = locator.is_visible(timeout=min(condition.timeout_ms, 1000))
                    is_hidden = not is_vis
                    result["actual_value"] = is_hidden
                    result["passed"] = bool(is_hidden == expected if isinstance(expected, bool) else is_hidden)
                    result["evidence"] = f"Element '{target}' hidden: {is_hidden}."
                except Exception:
                    result["actual_value"] = True
                    result["passed"] = True
                    result["evidence"] = f"Element '{target}' is detached/hidden."

            elif ctype == "text_present":
                is_text_search = isinstance(expected, str) and bool(expected.strip())
                target_str = str(target or "")
                found = False
                actual_text = ""
                if target_str:
                    try:
                        locator = self.page.locator(target_str).first
                        if locator.is_visible(timeout=condition.timeout_ms):
                            actual_text = locator.inner_text() or ""
                            if is_text_search:
                                found = expected.lower() in actual_text.lower()
                            else:
                                found = bool(actual_text.strip())
                    except Exception:
                        pass
                if not found:
                    try:
                        body_text = self.page.locator("body").inner_text() or ""
                        actual_text = actual_text or body_text[:200]
                        if is_text_search:
                            found = expected.lower() in body_text.lower()
                        else:
                            found = bool(body_text.strip())
                    except Exception as exc:
                        result["error"] = f"Could not inspect page text: {exc}"

                result["actual_value"] = actual_text[:100]
                result["passed"] = found
                search_repr = expected if is_text_search else f"non-empty text in '{target_str or 'body'}'"
                result["evidence"] = f"Text '{search_repr}' present: {found}."

            elif ctype == "element_count":
                try:
                    count = self.page.locator(target).count()
                    result["actual_value"] = count
                    expected_int = int(expected) if expected is not None else 1
                    result["passed"] = count >= expected_int
                    result["evidence"] = f"Element '{target}' count: {count} (expected >= {expected_int})."
                except Exception as exc:
                    result["actual_value"] = 0
                    result["error"] = str(exc)

            elif ctype == "attribute_equals":
                attr_name = condition.description or "href"
                try:
                    locator = self.page.locator(target).first
                    attr_val = locator.get_attribute(attr_name)
                    result["actual_value"] = attr_val
                    result["passed"] = bool(attr_val and (str(expected) in attr_val or attr_val == str(expected)))
                    result["evidence"] = f"Attribute '{attr_name}' on '{target}': '{attr_val}'."
                except Exception as exc:
                    result["error"] = str(exc)

            elif ctype == "natural_image_dimensions":
                try:
                    img_valid = self.page.evaluate(
                        """(sel) => {
                            const el = document.querySelector(sel);
                            return el && el.naturalWidth > 0 && el.naturalHeight > 0;
                        }""",
                        target or "img",
                    )
                    result["actual_value"] = bool(img_valid)
                    result["passed"] = bool(img_valid)
                    result["evidence"] = f"Image '{target}' natural dimensions valid: {img_valid}."
                except Exception as exc:
                    result["actual_value"] = False
                    result["error"] = str(exc)

            elif ctype == "no_console_errors":
                err_count = len(self.console_errors)
                result["actual_value"] = err_count
                result["passed"] = err_count == 0
                result["evidence"] = f"Console error count: {err_count}."

            elif ctype == "no_failed_requests":
                fail_count = len(self.failed_requests)
                result["actual_value"] = fail_count
                result["passed"] = fail_count == 0
                result["evidence"] = f"Failed HTTP 5xx request count: {fail_count}."

            elif ctype == "no_client_errors":
                c_count = len(self.client_errors)
                result["actual_value"] = c_count
                result["passed"] = c_count == 0
                result["evidence"] = f"Client HTTP 4xx error count: {c_count}."

            elif ctype == "no_http_errors":
                tot_count = len(self.failed_requests) + len(self.client_errors)
                result["actual_value"] = tot_count
                result["passed"] = tot_count == 0
                result["evidence"] = f"HTTP error count (4xx+5xx): {tot_count}."

            elif ctype == "no_blocked_requests":
                b_count = len(self.blocked_requests)
                result["actual_value"] = b_count
                result["passed"] = b_count == 0
                result["evidence"] = f"Blocked unauthorized request count: {b_count}."

            elif ctype == "auth_state":
                curr_url = getattr(self.page, "url", "")
                auth_info = classify_authentication_state(self.page, curr_url)
                actual_status = auth_info[0] if isinstance(auth_info, (tuple, list)) else "unknown"
                result["actual_value"] = actual_status
                result["passed"] = actual_status == str(expected).lower()
                result["evidence"] = f"Authentication state: {actual_status} (expected {expected})."

            elif observable_conditions.supports(ctype):
                passed, actual, evidence = observable_conditions.evaluate(condition, self.observation)
                result.update(passed=passed, actual_value=actual, evidence=redact_text(evidence))

            else:
                result["error"] = f"Unsupported condition type '{ctype}'."
                result["unsupported"] = True

        except Exception as exc:
            result["passed"] = False
            result["error"] = f"Exception evaluating condition '{ctype}': {exc}"

        return result


# ===========================================================================
# 4. Playwright Action Dispatcher
# ===========================================================================

class PlaywrightActionDispatcher:
    """Dispatches declarative FunctionalAction commands to a live Playwright page."""

    SUPPORTED_ACTIONS = {
        "navigate", "click", "dblclick", "fill", "type", "select", "select_option",
        "hover", "press", "scroll", "check", "uncheck", "record_text", "wait_for",
        "assert_visible", "assert_text", "assert_url", "assert_count", "assert_attribute",
        "assert_response", "assert_not_visible",
        "submit", "go_back", "go_forward", "reload", "scroll_to_end", "settle",
    }
    _TARGETED = {"click", "dblclick", "fill", "type", "select", "select_option", "hover", "press", "check", "uncheck", "submit"}

    def __init__(
        self,
        page: Any,
        base_url: str = "",
        default_timeout_ms: int = 5000,
        registry: ElementRegistry | None = None,
        credentials: Credentials | None = None,
        interceptor: WorkflowNetworkInterceptor | None = None,
    ) -> None:
        self.page = page
        self.base_url = base_url
        self.default_timeout = default_timeout_ms
        self.credentials = credentials
        self.interceptor = interceptor
        self.unhurried = False
        self.resolver = ElementResolver(page, registry) if registry is not None and len(registry) else None

    def _resolve_value(self, value: str) -> str:
        """Replace credential placeholders at the last moment so secrets never enter a workflow."""
        if "{{credential:" not in value or self.credentials is None:
            return value
        return value.replace("{{credential:username}}", self.credentials.username).replace("{{credential:password}}", self.credentials.password)

    def _locate(self, selector: str, timeout: int, result: dict[str, Any]) -> Any:
        """Return the element to act on, or ``None`` after recording why it must not be used."""
        if self.resolver is None:
            return self.page.locator(selector).first
        found = self.resolver.resolve(selector, timeout)
        if found is None:
            return self.page.locator(selector).first
        result["resolution"] = {
            "strategy": found.strategy, "selector": found.selector, "identity": found.identity,
            "problem": found.problem, "waited_ms": found.waited_ms,
        }
        if found.ok:
            return found.locator
        result.update(status=WorkflowStepOutcome.FAILED.value, error=f"Target not usable ({found.problem}): {found.detail}", pre_dispatch_failure=True, failure_kind=found.problem)
        return None

    def _settle(self, max_ms: int = 2500) -> None:
        """Let the page react. Driven by DOM mutations and pending requests, not by a fixed delay."""
        try:
            quiet = 600 if self.unhurried else 120  # a repeat also waits for errors that appear late
            wait_until_settled(self.page, max_ms, quiet, pending=self.interceptor.pending_data_requests if self.interceptor is not None else None)
        except Exception:
            pass

    def dispatch(self, action: FunctionalAction | None) -> dict[str, Any]:
        """Dispatch a single action and return result dictionary."""
        if not action or not action.action:
            return {"status": "skipped", "message": "No action specified"}

        act = action.action.strip().lower()
        if act not in self.SUPPORTED_ACTIONS:
            return {
                "status": WorkflowStepOutcome.UNSUPPORTED.value,
                "error": f"Unsupported action type '{act}'.",
            }

        timeout = action.timeout_ms or self.default_timeout
        selector = action.selector or ""
        value = self._resolve_value(action.value or "")

        result: dict[str, Any] = {
            "action": act,
            "selector": selector,
            "status": "passed",
            "message": "",
            "extracted_text": "",
            "dispatched": False,
            "pre_dispatch_failure": False,
            "is_timeout": False,
        }

        if self.page is None:
            result["status"] = WorkflowStepOutcome.FAILED.value
            result["error"] = "Playwright page context is None."
            result["pre_dispatch_failure"] = True
            return result

        target = None
        if act in self._TARGETED and selector and self.resolver is not None:
            target = self._locate(selector, timeout, result)
            if result["pre_dispatch_failure"]:
                return result
            if target is not None and act in ("click", "dblclick", "check", "uncheck", "press"):
                if self.unhurried:
                    wait_for_page_age(self.page, 3000)
                if act != "press":
                    result["handled"] = wait_until_interactive(self.page, target)

        try:
            if act == "navigate":
                dest = selector or value
                if dest.startswith(("/", "#")):
                    full_url = urljoin(self.base_url or getattr(self.page, "url", ""), dest)
                else:
                    full_url = dest
                result["dispatched"] = True
                self.page.goto(full_url, timeout=timeout, wait_until="domcontentloaded")
                self._settle(5000)
                result["message"] = f"Navigated to {full_url}"

            elif act in ("go_back", "go_forward", "reload"):
                result["dispatched"] = True
                getattr(self.page, act)(timeout=timeout, wait_until="domcontentloaded")
                self._settle(4000)
                result["message"] = f"Browser {act.replace('_', ' ')}"

            elif act == "settle":
                self._settle(timeout)
                result["message"] = "Waited for the page to stop changing"

            elif act == "scroll_to_end":
                result["dispatched"] = True
                self.page.evaluate("() => window.scrollTo(0, document.documentElement.scrollHeight)")
                self._settle()
                result["message"] = "Scrolled to the end of the page"

            elif act in ("click", "dblclick", "submit"):
                loc = target or self.page.locator(selector).first
                if action.optional:
                    if loc.is_visible(timeout=800):
                        result["dispatched"] = True
                        if act == "dblclick":
                            loc.dblclick(timeout=timeout)
                        else:
                            loc.click(timeout=timeout)
                        result["message"] = f"Clicked optional selector {selector}"
                    else:
                        result["message"] = f"Optional selector {selector} not visible, skipped."
                else:
                    loc.wait_for(state="visible", timeout=timeout)
                    result["dispatched"] = True
                    if act == "dblclick":
                        loc.dblclick(timeout=timeout)
                    else:
                        loc.click(timeout=timeout)
                    self._settle()
                    result["message"] = f"Clicked selector {selector}"

            elif act in ("fill", "type"):
                loc = target or self.page.locator(selector).first
                loc.wait_for(state="visible", timeout=timeout)
                result["dispatched"] = True
                loc.fill(value, timeout=timeout)
                result["message"] = f"Filled selector {selector} with text"

            elif act in ("select", "select_option"):
                loc = target or self.page.locator(selector).first
                loc.wait_for(state="visible", timeout=timeout)
                result["dispatched"] = True
                loc.select_option(value, timeout=timeout)
                result["message"] = f"Selected option '{value}' on {selector}"

            elif act == "hover":
                loc = target or self.page.locator(selector).first
                loc.wait_for(state="visible", timeout=timeout)
                result["dispatched"] = True
                loc.hover(timeout=timeout)
                result["message"] = f"Hovered over {selector}"

            elif act == "press":
                key = value or selector
                result["dispatched"] = True
                if selector and value:
                    loc = target or self.page.locator(selector).first
                    loc.press(key, timeout=timeout)
                    self._settle()
                elif selector and not value:
                    if hasattr(self.page, "keyboard"):
                        self.page.keyboard.press(key)
                    else:
                        loc = self.page.locator(selector).first
                        loc.press(key, timeout=timeout)
                elif hasattr(self.page, "keyboard"):
                    self.page.keyboard.press(key)
                result["message"] = f"Pressed key '{key}'"

            elif act in ("check", "uncheck"):
                loc = target or self.page.locator(selector).first
                loc.wait_for(state="visible", timeout=timeout)
                result["dispatched"] = True
                if act == "check":
                    loc.check(timeout=timeout)
                else:
                    loc.uncheck(timeout=timeout)
                result["message"] = f"Executed {act} on {selector}"

            elif act == "record_text":
                loc = self.page.locator(selector).first
                if loc.is_visible(timeout=timeout):
                    txt = loc.inner_text() or ""
                    result["extracted_text"] = txt[:200]
                    result["message"] = f"Observed text on {selector}: {txt[:100]}"
                else:
                    result["status"] = WorkflowStepOutcome.FAILED.value
                    result["error"] = f"Target selector '{selector}' not visible for observation."
                    result["pre_dispatch_failure"] = True

            elif act == "assert_visible":
                loc = self.page.locator(selector).first
                is_vis = loc.is_visible(timeout=timeout)
                if is_vis:
                    result["message"] = f"Element {selector} is visible"
                else:
                    result["status"] = WorkflowStepOutcome.FAILED.value
                    result["error"] = f"Element {selector} is not visible."
                    result["pre_dispatch_failure"] = True

            elif act == "wait_for":
                self.page.locator(selector).first.wait_for(state="visible", timeout=timeout)
                result["message"] = f"Waited for {selector}"

            elif act == "scroll":
                result["dispatched"] = True
                self.page.evaluate("window.scrollBy(0, 300)")
                result["message"] = "Scrolled page viewport"

            else:
                self._assert(act, action, value, timeout, result)

        except Exception as exc:
            err_str = str(exc)
            result["status"] = WorkflowStepOutcome.FAILED.value
            result["error"] = f"Playwright dispatch error on '{act}' ({selector}): {exc}"
            if "timeout" in err_str.lower():
                result["is_timeout"] = True
            if not result.get("dispatched"):
                result["pre_dispatch_failure"] = True
            elif act in ("click", "dblclick", "hover", "check", "uncheck", "submit") and _was_never_performed(err_str):
                # Playwright waited for the element to become actionable and gave up, so the
                # event was never sent. This is a known safe failure, not an uncertain outcome.
                result.update(dispatched=False, pre_dispatch_failure=True, failure_kind="obscured" if "intercepts pointer events" in err_str else "not_actionable")

        return result

    def _assert(self, act: str, action: FunctionalAction, value: str, timeout: int, result: dict[str, Any]) -> None:
        """Evaluate an assertion action for real; an unmet assertion fails the step."""
        expected = value or action.expected
        checks = {
            "assert_url": StepCondition("url_matches", action.selector or expected, True, "", timeout),
            "assert_text": StepCondition("text_present", action.selector if value or action.expected else "", expected or action.selector, "", timeout),
            "assert_count": StepCondition("element_count", action.selector, int(expected) if str(expected).isdigit() else 1, "", timeout),
            "assert_attribute": StepCondition("attribute_equals", action.selector, expected, action.attribute_name, timeout),
            "assert_not_visible": StepCondition("element_hidden", action.selector, True, "", timeout),
        }
        if act == "assert_response":
            status = getattr(self.interceptor, "last_document_status", None)
            passed, evidence = (status is None or status == action.expected_status), f"Document status {status}, expected {action.expected_status}."
        else:
            outcome = StepConditionEvaluator(self.page).await_condition(checks[act])
            passed, evidence = outcome["passed"], outcome["evidence"] or outcome["error"]
        result["message"] = evidence
        if not passed:
            result.update(status=WorkflowStepOutcome.FAILED.value, error=f"Assertion failed: {evidence}", pre_dispatch_failure=True)


def _was_never_performed(error: str) -> bool:
    """Whether Playwright's call log proves that the pointer action was not carried out."""
    lowered = error.lower()
    return "timeout" in lowered and not re.search(r"performing \w+ action|click action done|waiting for scheduled navigations|navigations have finished", lowered)


# ===========================================================================
# 5. Core Workflow Execution Engine
# ===========================================================================

class WorkflowExecutionEngine:
    """Executes SynthesizedWorkflow DAGs with deterministic state verification and SQLite persistence."""

    # Called with step, position and number of steps before each step, for example to show progress.
    on_step: Callable[[SynthesizedWorkflowStep, int, int], None] | None = None

    def __init__(
        self,
        base_url: str = "",
        db_url: str | None = None,
        allow_mutations: bool = False,
        default_step_timeout_ms: int = 5000,
        element_registry: ElementRegistry | None = None,
        interceptor: WorkflowNetworkInterceptor | None = None,
    ) -> None:
        self.element_registry = element_registry
        self.interceptor = interceptor
        # Set when a failure is repeated: the page gets time to start, so slowness is not taken for a defect.
        self.unhurried = False
        self._observations: dict[tuple[str, str], observable_conditions.ObservationContext] = {}
        self.base_url = base_url
        self.db_url = db_url
        self.allow_mutations = allow_mutations
        self.step_timeout = default_step_timeout_ms
        self.verifier = TransitionVerifier(base_url=base_url, default_timeout_ms=default_step_timeout_ms)
        self.safety_gate = WorkflowRuntimeSafetyGate(base_url=base_url, allow_mutations=allow_mutations)

    def _capture_state(self, page: Any, step: SynthesizedWorkflowStep, credentials: Credentials | None) -> dict[str, Any]:
        """Snapshot the application. Steps verified by observable conditions use the structured form."""
        if self.element_registry is not None and not step.requires_state_transition:
            return capture_application_state(page)
        try:
            return self.verifier.capture_state(page=page, credentials=credentials, base_url=self.base_url, current_action=step.action)
        except Exception:
            return {}

    def remembered_observation(self, execution_id: str, step_id: str) -> observable_conditions.ObservationContext | None:
        """The state recorded before a step acted, so its result can be judged again later."""
        return self._observations.get((execution_id, step_id))

    @staticmethod
    def _is_physical_action(step: SynthesizedWorkflowStep) -> bool:
        """Distinguish physical browser interaction from passive observation/assertion."""
        if not step or not step.action:
            return False
        if step.step_type in (WorkflowStepType.OBSERVATION.value, WorkflowStepType.ASSERTION.value):
            return False
        if step.side_effect == SideEffectClassification.NO_INTERACTION.value:
            return False
        act = (step.action.action or "").strip().lower()
        if act in (
            "wait_for", "record_text", "assert_visible", "assert_text",
            "assert_url", "assert_count", "assert_attribute",
            "assert_response", "assert_not_visible"
        ):
            return False
        return True

    def execute_workflow(
        self,
        workflow: SynthesizedWorkflow,
        page: Any = None,
        run_id: str = "",
        execution_id: str = "",
        credentials: Credentials | None = None,
        interceptor: WorkflowNetworkInterceptor | None = None,
        initial_completed_steps: dict[str, str] | None = None,
        initial_step_records: dict[str, WorkflowStepExecutionRecord] | None = None,
        execution_budget: Any = None,
        lock_token: str | None = None,
        allow_dag_fallbacks: bool = True,
    ) -> WorkflowExecutionReport:
        """Execute a synthesized workflow DAG deterministically against Playwright page."""
        # Inherit execution lineage from initial records if execution_id was omitted
        if not execution_id and initial_step_records:
            first_rec = next(iter(initial_step_records.values()), None)
            if first_rec:
                f_eid = getattr(first_rec, "execution_id", None) or (first_rec.get("execution_id") if isinstance(first_rec, dict) else None)
                if f_eid:
                    execution_id = str(f_eid)

        run_id = run_id or f"run_{uuid4().hex[:10]}"
        execution_id = execution_id or f"exec_{uuid4().hex[:12]}"
        start_iso = datetime.now(timezone.utc).isoformat()
        t0 = time.perf_counter()

        report = WorkflowExecutionReport(
            workflow_id=workflow.workflow_id,
            run_id=run_id,
            execution_id=execution_id,
            status=WorkflowExecutionOutcome.INCONCLUSIVE.value,
            started_at=start_iso,
            total_steps=len(workflow.steps),
        )

        # 1. Pre-Execution DAG Validation
        scheduler = DAGScheduler(workflow)
        valid, dag_err = scheduler.validate()
        if not valid:
            report.status = WorkflowExecutionOutcome.BLOCKED.value
            report.completed_at = datetime.now(timezone.utc).isoformat()
            report.duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            report.notes.append(f"DAG Validation Failed: {dag_err}")
            save_workflow_execution(report, self.db_url)
            return report

        # Validate initial completed steps consistency (fail-closed if missing, invalid, or inconsistent)
        if initial_completed_steps:
            inconsistent = []
            permitted_statuses = (
                WorkflowStepOutcome.PASSED.value,
                WorkflowStepOutcome.SKIPPED.value,
                "passed",
                "skipped",
            )
            for init_sid, init_status in initial_completed_steps.items():
                # 1. Step must exist in workflow
                if init_sid not in workflow.steps:
                    inconsistent.append(f"Initial completed step '{init_sid}' does not exist in workflow definition.")
                    continue

                # 2. Status must be permitted
                if init_status not in permitted_statuses:
                    inconsistent.append(f"Initial completed step '{init_sid}' has invalid/unpermitted status '{init_status}'.")
                    continue

                # 3. Execution record validation
                rec = (initial_step_records or {}).get(init_sid)
                if not rec:
                    inconsistent.append(f"Step '{init_sid}' claimed {init_status} without valid completed step execution record (missing record).")
                    continue

                rec_status = getattr(rec, "status", None) if not isinstance(rec, dict) else rec.get("status")
                rec_wf_id = getattr(rec, "workflow_id", None) if not isinstance(rec, dict) else rec.get("workflow_id")
                rec_exec_id = getattr(rec, "execution_id", None) if not isinstance(rec, dict) else rec.get("execution_id")
                rec_run_id = getattr(rec, "run_id", None) if not isinstance(rec, dict) else rec.get("run_id")
                rec_completed_at = getattr(rec, "completed_at", None) if not isinstance(rec, dict) else rec.get("completed_at")
                rec_started_at = getattr(rec, "started_at", None) if not isinstance(rec, dict) else rec.get("started_at")

                if rec_status != init_status and not (init_status == "passed" and rec_status == WorkflowStepOutcome.PASSED.value):
                    inconsistent.append(f"Step '{init_sid}' claimed {init_status} without valid completed step execution record: status '{init_status}' does not match record status '{rec_status}'.")

                if not rec_wf_id:
                    inconsistent.append(f"Step '{init_sid}' claimed {init_status} without valid completed step execution record: lacks workflow lineage (missing workflow_id).")
                elif rec_wf_id != workflow.workflow_id:
                    is_valid_ancestor = (
                        getattr(workflow, "parent_workflow_id", "") == rec_wf_id
                        or rec_wf_id in getattr(workflow, "revision_ancestry", [])
                    )
                    if not is_valid_ancestor:
                        inconsistent.append(f"Step '{init_sid}' record belongs to different workflow '{rec_wf_id}' (expected '{workflow.workflow_id}' or explicit revision ancestry).")

                if not rec_exec_id:
                    inconsistent.append(f"Step '{init_sid}' claimed {init_status} without valid completed step execution record: lacks execution lineage (missing execution_id).")
                elif execution_id and rec_exec_id != execution_id:
                    inconsistent.append(f"Step '{init_sid}' record belongs to different execution '{rec_exec_id}' (expected '{execution_id}').")

                if run_id and rec_run_id and rec_run_id != run_id:
                    inconsistent.append(f"Step '{init_sid}' record belongs to different run '{rec_run_id}' (expected '{run_id}').")

                if not rec_completed_at:
                    inconsistent.append(f"Step '{init_sid}' claimed {init_status} without valid completed step execution record: lacks completion timestamp.")
                else:
                    try:
                        c_dt = datetime.fromisoformat(str(rec_completed_at).replace("Z", "+00:00"))
                        if rec_started_at:
                            s_dt = datetime.fromisoformat(str(rec_started_at).replace("Z", "+00:00"))
                            if s_dt > c_dt:
                                inconsistent.append(f"Step '{init_sid}' record has started_at > completed_at.")
                    except ValueError:
                        inconsistent.append(f"Step '{init_sid}' record has invalid ISO completion timestamp '{rec_completed_at}'.")

            if inconsistent:
                report.status = WorkflowExecutionOutcome.BLOCKED.value
                report.completed_at = datetime.now(timezone.utc).isoformat()
                report.duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                report.notes.extend(inconsistent)
                save_workflow_execution(report, self.db_url)
                return report

        # 2. Browser Telemetry & Network Interception Monitoring
        if interceptor is None:
            # A page that is already guarded keeps its guard; a second one would observe nothing.
            interceptor = self.interceptor or WorkflowNetworkInterceptor.attached_to(page)
        if interceptor is None:
            interceptor = WorkflowNetworkInterceptor(base_url=self.base_url, allow_mutations=self.allow_mutations)
            if page is not None:
                interceptor.attach(page)

        console_errors = interceptor.console_errors
        failed_requests = interceptor.failed_5xx_responses
        client_errors = interceptor.client_4xx_responses
        blocked_requests = interceptor.blocked_requests

        if self.element_registry is not None or (credentials and credentials.username):
            dispatcher = PlaywrightActionDispatcher(page, self.base_url, self.step_timeout, registry=self.element_registry, credentials=credentials, interceptor=interceptor)
            dispatcher.unhurried = self.unhurried
        else:
            dispatcher = PlaywrightActionDispatcher(page, self.base_url, self.step_timeout)

        completed_steps: dict[str, str] = dict(initial_completed_steps or {})
        execution_order: list[str] = [sid for sid in (initial_completed_steps or {})]
        step_records: dict[str, WorkflowStepExecutionRecord] = copy.deepcopy(initial_step_records or {})
        active_fallbacks: set[str] = set()

        # 3. Dynamic DAG Scheduling Loop
        while True:
            ready_steps = scheduler.get_ready_steps(completed_steps, active_fallbacks)
            if not ready_steps:
                # Check for permanently blocked steps
                blocked_map = scheduler.identify_blocked_steps(completed_steps)
                for b_sid, b_reason in blocked_map.items():
                    completed_steps[b_sid] = WorkflowStepOutcome.BLOCKED.value
                    b_record = WorkflowStepExecutionRecord(
                        step_id=b_sid,
                        workflow_id=workflow.workflow_id,
                        run_id=run_id,
                        execution_id=execution_id,
                        step_type=workflow.steps[b_sid].step_type,
                        status=WorkflowStepOutcome.BLOCKED.value,
                        safety_decision="blocked",
                        safety_reason=b_reason,
                        error_message=b_reason,
                    )
                    step_records[b_sid] = b_record
                    save_workflow_step_execution(b_record, self.db_url)
                break

            # Deterministic: pick first sorted ready step
            sid = ready_steps[0]

            # Check execution lock fencing before dispatching step
            if lock_token and self.db_url:
                if not verify_execution_lock(execution_id, lock_token, self.db_url):
                    msg = f"Execution lock fenced during step execution: controller lost ownership of execution '{execution_id}' before step '{sid}'."
                    report.status = WorkflowExecutionOutcome.BLOCKED.value
                    report.notes.append(msg)
                    report.completed_at = datetime.now(timezone.utc).isoformat()
                    report.duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                    save_workflow_execution(report, self.db_url)
                    return report
                renew_execution_lock(execution_id, lock_token, self.db_url)

            step = workflow.steps[sid]
            execution_order.append(sid)
            if self.on_step is not None:
                self.on_step(step, len(execution_order), len(workflow.steps))
            step_t0 = time.perf_counter()
            step_start_iso = datetime.now(timezone.utc).isoformat()

            step_console_start = len(console_errors)
            step_failed_start = len(failed_requests)
            step_client_start = len(client_errors)
            step_blocked_start = len(blocked_requests)

            rec = WorkflowStepExecutionRecord(
                step_id=sid,
                workflow_id=workflow.workflow_id,
                run_id=run_id,
                execution_id=execution_id,
                step_type=step.step_type,
                action_type=step.action.action if step.action else "",
                started_at=step_start_iso,
            )

            # Evaluate Preconditions
            observation = observable_conditions.ObservationContext(
                page, interceptor, self.element_registry, event_mark=interceptor.mark() if hasattr(interceptor, "mark") else 0,
            )
            step_evaluator = StepConditionEvaluator(
                page,
                console_errors=console_errors[step_console_start:],
                failed_requests=failed_requests[step_failed_start:],
                client_errors=client_errors[step_client_start:],
                blocked_requests=blocked_requests[step_blocked_start:],
                observation=observation,
            )

            pre_failed = False
            for pre in step.preconditions:
                pre_res = step_evaluator.await_condition(pre)
                rec.preconditions_evaluated.append(pre_res)
                if not pre_res["passed"]:
                    pre_failed = True

            if pre_failed:
                rec.status = WorkflowStepOutcome.FAILED.value
                rec.error_message = "Precondition evaluation failed."
                completed_steps[sid] = WorkflowStepOutcome.FAILED.value
            else:
                # Evaluate Runtime Safety Gate
                curr_url = getattr(page, "url", "") if page else self.base_url
                safe, reason = self.safety_gate.evaluate_safety(step, current_url=curr_url)
                rec.safety_decision = "approved" if safe else "blocked"
                rec.safety_reason = reason

                if not safe:
                    rec.status = WorkflowStepOutcome.BLOCKED.value
                    rec.error_message = reason
                    completed_steps[sid] = WorkflowStepOutcome.BLOCKED.value
                else:
                    # Check execution budget before physical action dispatch
                    if execution_budget is not None and self._is_physical_action(step):
                        can_dispatch, bgt_msg = execution_budget.can_dispatch_action()
                        if not can_dispatch:
                            rec.status = WorkflowStepOutcome.BLOCKED.value
                            rec.error_message = bgt_msg
                            completed_steps[sid] = WorkflowStepOutcome.BLOCKED.value
                            rec.completed_at = datetime.now(timezone.utc).isoformat()
                            rec.duration_ms = round((time.perf_counter() - step_t0) * 1000.0, 2)
                            step_records[sid] = rec
                            save_workflow_step_execution(rec, self.db_url)
                            continue

                    # Capture Pre-State
                    if page is not None:
                        rec.pre_state = self._capture_state(page, step, credentials)

                    # Record explicit in-flight boundary before dispatch for crash consistency
                    if step.action:
                        rec.status = "in_flight"
                        rec.action_result = {"status": "dispatching", "dispatched": False}
                        save_workflow_step_execution(rec, self.db_url)
                        if execution_budget is not None and self._is_physical_action(step):
                            execution_budget.record_action_attempt()

                    # Immediate Lock Fencing Check at physical dispatch boundary
                    if lock_token and self.db_url and self._is_physical_action(step):
                        if not verify_execution_lock(execution_id, lock_token, self.db_url):
                            msg = f"Execution lock fenced at physical dispatch boundary: controller lost ownership of execution '{execution_id}' before dispatching step '{sid}'."
                            logger.error(msg)
                            rec.status = WorkflowStepOutcome.BLOCKED.value
                            rec.error_message = msg
                            rec.completed_at = datetime.now(timezone.utc).isoformat()
                            rec.duration_ms = round((time.perf_counter() - step_t0) * 1000.0, 2)
                            step_records[sid] = rec
                            completed_steps[sid] = WorkflowStepOutcome.BLOCKED.value
                            save_workflow_step_execution(rec, self.db_url)
                            report.status = WorkflowExecutionOutcome.BLOCKED.value
                            report.notes.append(msg)
                            report.completed_at = datetime.now(timezone.utc).isoformat()
                            report.duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                            save_workflow_execution(report, self.db_url)
                            return report

                        # In-flight Action Guard: Ensure no unresolved in-flight action or permanent quarantine
                        in_flight, in_flight_step, in_flight_tok = is_execution_action_in_flight(execution_id, self.db_url)
                        if in_flight and (in_flight_tok != lock_token or in_flight_step.startswith("QUARANTINED:")):
                            msg = (
                                f"Cannot dispatch step '{sid}': execution is permanently quarantined ({in_flight_step}) with unresolved in-flight action."
                                if in_flight_step.startswith("QUARANTINED:")
                                else f"Cannot dispatch step '{sid}': another controller ({in_flight_tok}) has an unresolved in-flight action on step '{in_flight_step}'."
                            )
                            logger.error(msg)
                            rec.status = WorkflowStepOutcome.BLOCKED.value
                            rec.error_message = msg
                            rec.completed_at = datetime.now(timezone.utc).isoformat()
                            rec.duration_ms = round((time.perf_counter() - step_t0) * 1000.0, 2)
                            step_records[sid] = rec
                            completed_steps[sid] = WorkflowStepOutcome.BLOCKED.value
                            save_workflow_step_execution(rec, self.db_url)
                            report.status = WorkflowExecutionOutcome.BLOCKED.value
                            report.notes.append(msg)
                            report.completed_at = datetime.now(timezone.utc).isoformat()
                            report.duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                            save_workflow_execution(report, self.db_url)
                            return report

                    # Step Execution Semantics with in-flight lifecycle
                    if lock_token and self.db_url and self._is_physical_action(step):
                        set_execution_in_flight(execution_id, sid, lock_token, self.db_url)
                    act_result = None
                    if page is not None and step.expected_postconditions:
                        earlier = self._observations.get((execution_id, sid)) if step.action and step.action.action == "settle" else None
                        if earlier is not None:
                            # Observing an earlier action again: compare with the state before that action.
                            observation.baseline, observation.event_mark = earlier.baseline, earlier.event_mark
                        else:
                            observation.baseline = observable_conditions.capture_baseline(page, step.expected_postconditions)
                            self._observations[(execution_id, sid)] = observation
                    try:
                        act_result = dispatcher.dispatch(step.action)
                    except Exception as dispatch_exc:
                        logger.error(f"Unhandled exception during physical dispatch on step '{sid}': {dispatch_exc}")
                        act_result = {
                            "status": WorkflowStepOutcome.FAILED.value,
                            "error": f"Unhandled dispatch exception: {dispatch_exc}",
                            "dispatched": True,
                            "pre_dispatch_failure": False,
                            "is_timeout": False,
                            "is_unhandled_exception": True,
                        }
                    finally:
                        if lock_token and self.db_url and self._is_physical_action(step):
                            is_uncertain = False
                            if act_result:
                                was_dispatched = bool(act_result.get("dispatched", False))
                                is_timeout = bool(act_result.get("is_timeout", False))
                                is_server_mut = bool(act_result.get("server_mutation_detected", False))
                                is_unhandled_exc = bool(act_result.get("is_unhandled_exception", False))
                                is_read_only = step.read_only_assurance == ReadOnlyAssurance.CONFIRMED_READ_ONLY.value
                                if is_server_mut or (is_unhandled_exc and not is_read_only) or (was_dispatched and is_timeout and not is_read_only):
                                    is_uncertain = True
                            else:
                                is_uncertain = True
                            if is_uncertain:
                                q_reason = (act_result or {}).get("error", "Uncertain post-dispatch timeout/mutation/exception")
                                quarantine_execution_in_flight(execution_id, sid, lock_token, reason=q_reason, db_url=self.db_url)
                            else:
                                clear_execution_in_flight(execution_id, lock_token, self.db_url)
                    rec.action_result = act_result

                    if not act_result:
                        rec.status = WorkflowStepOutcome.FAILED.value
                        rec.error_message = "Action dispatch produced no result."
                        completed_steps[sid] = WorkflowStepOutcome.FAILED.value
                    elif act_result.get("status") == WorkflowStepOutcome.UNSUPPORTED.value:
                        rec.status = WorkflowStepOutcome.UNSUPPORTED.value
                        rec.error_message = act_result.get("error", "Unsupported action.")
                        completed_steps[sid] = WorkflowStepOutcome.UNSUPPORTED.value
                    elif act_result.get("status") == WorkflowStepOutcome.FAILED.value:
                        rec.status = WorkflowStepOutcome.FAILED.value
                        rec.error_message = act_result.get("error", "Action dispatch failed.")
                        completed_steps[sid] = WorkflowStepOutcome.FAILED.value
                    else:
                        # Capture Post-State
                        if page is not None:
                            rec.post_state = self._capture_state(page, step, credentials)

                        # Transition Verification (if required)
                        trans_failed = False
                        if step.requires_state_transition and step.action:
                            if rec.pre_state and rec.post_state:
                                exp_target = ""
                                if step.step_type == WorkflowStepType.NAVIGATION.value or (step.action and step.action.action == "navigate"):
                                    exp_target = step.target or getattr(step.action, "value", "") or (step.action.selector if step.action else "")
                                    if exp_target and exp_target.startswith(("/", "#")) and self.base_url:
                                        exp_target = urljoin(self.base_url, exp_target)
                                elif step.target and (step.target.startswith("http://") or step.target.startswith("https://") or (step.target.startswith("/") and not step.target.startswith("/#"))):
                                    exp_target = urljoin(self.base_url, step.target)

                                trans_res = self.verifier.verify_transition(
                                    source_state=rec.pre_state or {},
                                    action=step.action,
                                    page=page,
                                    expected_target_url=exp_target,
                                    expected_postconditions=[p.to_dict() if hasattr(p, "to_dict") else str(p) for p in step.expected_postconditions],
                                    credentials=credentials,
                                    base_url=self.base_url,
                                )
                                rec.transition_verification = trans_res.to_dict() if hasattr(trans_res, "to_dict") else trans_res.__dict__
                                if trans_res.status not in ("verified", "untested"):
                                    trans_failed = True
                                    rec.error_message = f"Transition verification failed: {trans_res.reason or trans_res.status}"

                        if trans_failed:
                            rec.status = WorkflowStepOutcome.FAILED.value
                            completed_steps[sid] = WorkflowStepOutcome.FAILED.value
                        else:
                            # Evaluate Expected Postconditions
                            post_failed = False
                            step_post_evaluator = StepConditionEvaluator(
                                page,
                                console_errors=console_errors[step_console_start:],
                                failed_requests=failed_requests[step_failed_start:],
                                client_errors=client_errors[step_client_start:],
                                blocked_requests=blocked_requests[step_blocked_start:],
                                observation=observation,
                            )
                            for post in step.expected_postconditions:
                                post_res = step_post_evaluator.await_condition(post)
                                rec.postconditions_evaluated.append(post_res)
                                if not post_res["passed"]:
                                    post_failed = True

                            if post_failed:
                                rec.status = WorkflowStepOutcome.FAILED.value
                                unmet = next((p for p in rec.postconditions_evaluated if not p["passed"]), {})
                                rec.error_message = f"Expected postcondition check failed. {unmet.get('evidence') or unmet.get('error') or ''}".strip()
                                completed_steps[sid] = WorkflowStepOutcome.FAILED.value
                            else:
                                rec.status = WorkflowStepOutcome.PASSED.value
                                completed_steps[sid] = WorkflowStepOutcome.PASSED.value

            # Record step-scoped evidence
            step_blocked_slice = blocked_requests[step_blocked_start:]
            if step_blocked_slice:
                rec.evidence.append(
                    f"Blocked {len(step_blocked_slice)} unauthorized network requests: "
                    f"{[{'url': b['url'], 'method': b['method'], 'reason': b['reason']} for b in step_blocked_slice]}"
                )
            step_5xx_slice = failed_requests[step_failed_start:]
            if step_5xx_slice:
                rec.evidence.append(f"Recorded {len(step_5xx_slice)} HTTP 5xx failures: {step_5xx_slice}")
            step_4xx_slice = client_errors[step_client_start:]
            if step_4xx_slice:
                rec.evidence.append(f"Recorded {len(step_4xx_slice)} HTTP 4xx client errors: {step_4xx_slice}")

            rec.completed_at = datetime.now(timezone.utc).isoformat()
            rec.duration_ms = round((time.perf_counter() - step_t0) * 1000.0, 2)
            if execution_budget is not None:
                execution_budget.record_duration(rec.duration_ms)
            step_records[sid] = rec

            # Persist step execution immediately for recovery guarantees
            save_workflow_step_execution(rec, self.db_url)

            # Alternative Step Handling
            if rec.status == WorkflowStepOutcome.PASSED.value:
                # Primary step passed; skip all its alternatives
                for alt in step.alternative_step_ids:
                    if alt not in completed_steps:
                        completed_steps[alt] = WorkflowStepOutcome.SKIPPED.value
                # If this step was itself an alternative that passed, skip its sibling alternatives
                if sid in scheduler.alt_to_primary:
                    parent_primary = scheduler.alt_to_primary[sid]
                    for sibling_alt in scheduler.alternatives_map.get(parent_primary, []):
                        if sibling_alt != sid and sibling_alt not in completed_steps:
                            completed_steps[sibling_alt] = WorkflowStepOutcome.SKIPPED.value
            elif rec.status in (
                WorkflowStepOutcome.FAILED.value,
                WorkflowStepOutcome.BLOCKED.value,
                WorkflowStepOutcome.INCONCLUSIVE.value,
            ):
                # Primary step failed, blocked, or inconclusive; activate its alternatives as eligible fallbacks
                if allow_dag_fallbacks:
                    for alt in step.alternative_step_ids:
                        if alt not in completed_steps:
                            active_fallbacks.add(alt)

        # 4. Finalize Workflow Report Outcomes
        t_finish = time.perf_counter()
        report.completed_at = datetime.now(timezone.utc).isoformat()
        report.duration_ms = round((t_finish - t0) * 1000.0, 2)
        report.step_records = step_records
        report.execution_order = execution_order

        report.executed_steps = len(step_records)
        report.passed_steps = sum(1 for r in step_records.values() if r.status == WorkflowStepOutcome.PASSED.value)
        report.failed_steps = sum(1 for r in step_records.values() if r.status == WorkflowStepOutcome.FAILED.value)
        report.blocked_steps = sum(1 for r in step_records.values() if r.status == WorkflowStepOutcome.BLOCKED.value)
        report.inconclusive_steps = sum(1 for r in step_records.values() if r.status == WorkflowStepOutcome.INCONCLUSIVE.value)
        report.skipped_steps = sum(1 for r in step_records.values() if r.status == WorkflowStepOutcome.SKIPPED.value)

        # An alternative whose primary step passed was never needed, so it is not missing.
        completed_ids = {sid for sid, r in step_records.items() if r.status == WorkflowStepOutcome.PASSED.value}
        unneeded = sum(1 for alt, primary in scheduler.alt_to_primary.items() if alt not in step_records and primary in completed_ids)
        report.skipped_steps += unneeded

        # Determine overall workflow outcome
        if report.failed_steps > 0:
            report.status = WorkflowExecutionOutcome.FAILED.value
        elif report.blocked_steps > 0:
            report.status = WorkflowExecutionOutcome.BLOCKED.value
        elif report.inconclusive_steps > 0 or report.executed_steps == 0:
            report.status = WorkflowExecutionOutcome.INCONCLUSIVE.value
        elif report.passed_steps >= (report.total_steps - report.skipped_steps):
            report.status = WorkflowExecutionOutcome.PASSED.value
        else:
            report.status = WorkflowExecutionOutcome.PARTIAL_SUCCESS.value

        report.summary = {
            "total_steps": report.total_steps,
            "executed_steps": report.executed_steps,
            "passed_steps": report.passed_steps,
            "failed_steps": report.failed_steps,
            "blocked_steps": report.blocked_steps,
            "skipped_steps": report.skipped_steps,
            "final_outcome": report.status,
        }

        # Persist complete report
        save_workflow_execution(report, self.db_url)
        return report

    def execute_sub_dag(
        self,
        workflow: SynthesizedWorkflow,
        page: Any = None,
        run_id: str = "",
        execution_id: str = "",
        credentials: Credentials | None = None,
        interceptor: WorkflowNetworkInterceptor | None = None,
        completed_steps: dict[str, str] | None = None,
        existing_records: dict[str, WorkflowStepExecutionRecord] | None = None,
        execution_budget: Any = None,
        lock_token: str | None = None,
        allow_dag_fallbacks: bool = True,
    ) -> WorkflowExecutionReport:
        """Execute only the revised and uncompleted DAG steps within an existing browser context (Option A)."""
        return self.execute_workflow(
            workflow=workflow,
            page=page,
            run_id=run_id,
            execution_id=execution_id,
            credentials=credentials,
            interceptor=interceptor,
            initial_completed_steps=completed_steps,
            initial_step_records=existing_records,
            execution_budget=execution_budget,
            lock_token=lock_token,
            allow_dag_fallbacks=allow_dag_fallbacks,
        )

    def execute_with_browser(
        self,
        workflow: SynthesizedWorkflow,
        target_url: str = "",
        run_id: str = "",
        execution_id: str = "",
        credentials: Credentials | None = None,
        headless: bool = True,
    ) -> WorkflowExecutionReport:
        """Launch Playwright browser, execute synthesized workflow DAG, and close browser."""
        target = target_url or self.base_url
        if target:
            is_valid, val_reason = validate_target_url(target)
            if not is_valid:
                report = WorkflowExecutionReport(
                    workflow_id=workflow.workflow_id,
                    run_id=run_id or f"run_{uuid4().hex[:10]}",
                    execution_id=execution_id or f"exec_{uuid4().hex[:12]}",
                    status=WorkflowExecutionOutcome.BLOCKED.value,
                    notes=[f"Target URL validation failed: {val_reason}"],
                )
                save_workflow_execution(report, self.db_url)
                return report

        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            return self.execute_workflow(
                workflow,
                page=None,
                run_id=run_id,
                execution_id=execution_id,
                credentials=credentials,
            )

        with sync_playwright() as p:
            browser = start_browser(p.chromium, self.base_url or target, headless)
            context = browser.new_context(**CONTEXT_OPTIONS)
            interceptor = WorkflowNetworkInterceptor(base_url=self.base_url or target, allow_mutations=self.allow_mutations)
            interceptor.attach_context(context)
            page = context.new_page()
            interceptor.attach(page)
            try:
                if target:
                    try:
                        page.goto(target, wait_until="domcontentloaded", timeout=self.step_timeout)
                    except Exception:
                        pass
                report = self.execute_workflow(
                    workflow,
                    page=page,
                    run_id=run_id,
                    execution_id=execution_id,
                    credentials=credentials,
                    interceptor=interceptor,
                )
            finally:
                try:
                    context.close()
                    browser.close()
                except Exception:
                    pass
        return report


def recover_workflow_execution_state(
    execution_id: str,
    workflow: SynthesizedWorkflow,
    db_url: str | None = None,
) -> dict[str, Any]:
    """Inspect SQLite database and reconstruct execution state after process crash or interruption.
    
    Distinguishes:
    - Completed steps (durably recorded with PASSED status).
    - Failed or blocked steps.
    - Interrupted / in-flight steps (started but never finished due to crash).
    - Pending steps (not yet reached).
    
    Safety Guarantee:
    Does NOT auto-replay in-flight or uncheckpointed steps whose previous execution outcome is uncertain.
    """
    from qa_agent.core.database import get_workflow_execution, get_workflow_step_executions

    exec_rec = get_workflow_execution(execution_id, db_url=db_url)
    step_rows = get_workflow_step_executions(execution_id, db_url=db_url)

    persisted_by_id: dict[str, dict[str, Any]] = {}
    for r in step_rows:
        sid = r.get("step_id", "")
        persisted_by_id[sid] = r

    completed: list[str] = []
    failed: list[str] = []
    blocked: list[str] = []
    interrupted: list[str] = []
    pending: list[str] = []

    for sid in workflow.steps.keys():
        if sid in persisted_by_id:
            r = persisted_by_id[sid]
            st = r.get("status")
            has_completed_at = bool(r.get("completed_at"))
            if st == WorkflowStepOutcome.PASSED.value and has_completed_at:
                completed.append(sid)
            elif st == WorkflowStepOutcome.FAILED.value:
                failed.append(sid)
            elif st == WorkflowStepOutcome.BLOCKED.value:
                blocked.append(sid)
            else:
                interrupted.append(sid)
        else:
            pending.append(sid)

    is_interrupted = bool(interrupted) or (exec_rec is None and bool(persisted_by_id)) or (
        exec_rec is not None and exec_rec.get("status") in ("inconclusive", "running") and bool(pending)
    )

    return {
        "execution_id": execution_id,
        "workflow_id": workflow.workflow_id,
        "execution_record": exec_rec,
        "total_steps": len(workflow.steps),
        "completed_steps": sorted(completed),
        "failed_steps": sorted(failed),
        "blocked_steps": sorted(blocked),
        "interrupted_steps": sorted(interrupted),
        "pending_steps": sorted(pending),
        "is_interrupted": is_interrupted,
        "can_safely_resume": len(interrupted) == 0 and bool(pending) and not bool(failed),
        "resumption_policy": "Strict No-Blind-Replay: In-flight or uncheckpointed steps must not be automatically re-executed without operator confirmation.",
    }

