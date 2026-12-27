"""Adaptive Prioritization Engine (Phase 6.2).

Deterministic, explainable ranking of test candidates using:
1. Application risk (journey criticality and observed error density)
2. Novelty (unattempted tests, unvisited routes, unexercised elements)
3. Uncertainty (historical flakiness, conflicting outcomes, missing assertions)
4. Expected coverage gain (untested transitions and coverage gaps addressed)
5. Execution cost penalty (historical execution duration and action density)
6. Prerequisite satisfaction and execution safety policy

Mathematical invariants:
- All component scores are bounded in [0.0, 1.0].
- Total score is bounded in [0.0, 100.0].
- Prerequisite satisfaction is in [0.0, 1.0]; a score of 0.0 zeroes out total_score.
- Rankings are 100% deterministic with strict tie-breaking.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import math
import re
from typing import Any
from urllib.parse import urlparse

from qa_agent.core.models import (
    CoverageGap,
    InteractionEdge,
    InteractionNode,
    PrioritizationScore,
    RunRequest,
    TestCase,
    TestExecutionAttempt,
    compute_test_signature,
)
from qa_agent.logic.coverage import (
    extract_selector_components,
    extract_stable_element_id,
    match_element_selector,
)
from qa_agent.logic.functional_planner import (
    ALLOWED_ACTIONS,
    DANGER_PATTERNS,
    is_dangerous_consequential_action,
)
from qa_agent.logic.safety import is_workflow_mutation_authorized, same_origin
from qa_agent.logic.state_intelligence import canonical_state_url


# ---------------------------------------------------------------------------
# Safe Numeric Helpers
# ---------------------------------------------------------------------------

def _clamp_01(val: Any, default: float = 0.0) -> float:
    """Safely clamp a numeric input to the interval [0.0, 1.0]."""
    try:
        f = float(val)
        if math.isnan(f) or math.isinf(f):
            return default
        return max(0.0, min(1.0, f))
    except (TypeError, ValueError):
        return default


def _safe_weight(val: Any, default: float) -> float:
    """Safely parse non-negative float weight, falling back to default on invalid/NaN/Inf."""
    try:
        f = float(val)
        if math.isnan(f) or math.isinf(f) or f < 0.0:
            return default
        return f
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

@dataclass(slots=True)
class PrioritizationConfig:
    """Configurable weights and thresholds for adaptive candidate scoring."""
    weight_risk: float = 0.30
    weight_novelty: float = 0.25
    weight_uncertainty: float = 0.15
    weight_coverage_gain: float = 0.30
    weight_cost_penalty: float = 0.10

    # Coverage gain sub-weights
    weight_cov_gap: float = 0.35
    weight_cov_element: float = 0.35
    weight_cov_transition: float = 0.20
    weight_cov_page: float = 0.10

    # Journey risk weightings
    high_risk_categories: tuple[str, ...] = (
        "authentication", "auth", "checkout", "cart", "admin", "payment", "security", "authorization"
    )
    medium_risk_categories: tuple[str, ...] = (
        "search", "forms", "input", "profile", "account", "api", "flow"
    )

    # Cost thresholds (in milliseconds)
    cost_threshold_low_ms: float = 1000.0
    cost_threshold_high_ms: float = 5000.0

    def __post_init__(self) -> None:
        """Validate and normalize weights to prevent score clipping and numeric corruption."""
        r = _safe_weight(self.weight_risk, 0.30)
        n = _safe_weight(self.weight_novelty, 0.25)
        u = _safe_weight(self.weight_uncertainty, 0.15)
        c = _safe_weight(self.weight_coverage_gain, 0.30)
        p = min(0.50, _safe_weight(self.weight_cost_penalty, 0.10))

        pos_sum = r + n + u + c
        if pos_sum <= 0.0:
            r, n, u, c = 0.30, 0.25, 0.15, 0.30
            pos_sum = 1.0

        # Normalize positive weights so they sum to 1.0 (prevents ceiling score clipping)
        self.weight_risk = round(r / pos_sum, 4)
        self.weight_novelty = round(n / pos_sum, 4)
        self.weight_uncertainty = round(u / pos_sum, 4)
        self.weight_coverage_gain = round(c / pos_sum, 4)
        self.weight_cost_penalty = p

        # Normalize coverage gain sub-weights
        cg = _safe_weight(self.weight_cov_gap, 0.35)
        ce = _safe_weight(self.weight_cov_element, 0.35)
        ct = _safe_weight(self.weight_cov_transition, 0.20)
        cp = _safe_weight(self.weight_cov_page, 0.10)
        sub_sum = cg + ce + ct + cp
        if sub_sum <= 0.0:
            cg, ce, ct, cp = 0.35, 0.35, 0.20, 0.10
            sub_sum = 1.0
        self.weight_cov_gap = round(cg / sub_sum, 4)
        self.weight_cov_element = round(ce / sub_sum, 4)
        self.weight_cov_transition = round(ct / sub_sum, 4)
        self.weight_cov_page = round(cp / sub_sum, 4)

        # Sanitize cost thresholds
        low = _safe_weight(self.cost_threshold_low_ms, 1000.0)
        high = _safe_weight(self.cost_threshold_high_ms, 5000.0)
        if low <= 0.0 or high <= low:
            low, high = 1000.0, 5000.0
        self.cost_threshold_low_ms = low
        self.cost_threshold_high_ms = high


# ---------------------------------------------------------------------------
# Prioritized Candidate Wrapper
# ---------------------------------------------------------------------------

@dataclass(slots=True)
class PrioritizedCandidate:
    """Wrapped test case with its deterministic prioritization score and readiness."""
    test_case: TestCase
    score: PrioritizationScore
    readiness: str = "ready"  # "ready", "needs_setup", "blocked_prerequisite", "rejected_unsafe"
    rejection_reason: str = ""

    @property
    def is_executable(self) -> bool:
        """True ONLY when the candidate is safe and ready for immediate execution."""
        return self.readiness == "ready" and self.score.total_score > 0.0

    @property
    def requires_setup(self) -> bool:
        """True when the candidate is safe and feasible, but requires prerequisite resolution first."""
        return self.readiness == "needs_setup" and self.score.total_score > 0.0

    @property
    def is_blocked_or_rejected(self) -> bool:
        """True when the candidate is blocked by unmet prerequisites or rejected by safety policy."""
        return self.readiness in {"blocked_prerequisite", "rejected_unsafe"} or self.score.total_score == 0.0

    @property
    def total_score(self) -> float:
        return self.score.total_score

    def to_dict(self) -> dict[str, Any]:
        return {
            "test_case": asdict(self.test_case) if hasattr(self.test_case, "__dataclass_fields__") else self.test_case,
            "score": self.score.to_dict(),
            "readiness": self.readiness,
            "rejection_reason": self.rejection_reason,
            "is_executable": self.is_executable,
            "requires_setup": self.requires_setup,
            "is_blocked_or_rejected": self.is_blocked_or_rejected,
        }


# ---------------------------------------------------------------------------
# Prerequisite & Safety Assessor
# ---------------------------------------------------------------------------

def check_prerequisites_and_safety(
    test_case: TestCase,
    target_origin: str = "",
    allow_mutations: bool = False,
    credentials: Any | None = None,
) -> tuple[float, str, str]:
    """Evaluate candidate safety and execution readiness.

    Returns:
        (prerequisite_satisfaction, readiness, rejection_reason)
        prerequisite_satisfaction is in [0.0, 1.0].
    """
    actions = getattr(test_case, "actions", []) or []
    cat = (getattr(test_case, "category", "") or "").strip().lower()

    # 1. Reject dangerous consequential actions unconditionally
    for act in actions:
        if is_dangerous_consequential_action(act):
            return (
                0.0,
                "rejected_unsafe",
                f"Prohibited consequential action '{getattr(act, 'action', '')}' on selector '{getattr(act, 'selector', '')}'."
            )

    # 2. Reject permanently prohibited dangerous categories
    prohibited_categories = {
        "payment", "real_payment", "checkout_purchase", "order_completion",
        "payment_submission", "email", "sms", "webhook", "notification",
        "pay", "buy", "place_order", "complete_purchase",
    }
    if cat in prohibited_categories or any(term in cat for term in prohibited_categories):
        return 0.0, "rejected_unsafe", f"Permanently prohibited dangerous category '{cat}'."

    # 3. Check danger patterns (script injection, system commands)
    for field_val in (
        getattr(test_case, "title", ""),
        getattr(test_case, "description", ""),
        getattr(test_case, "expected", ""),
        getattr(test_case, "rationale", ""),
    ):
        if field_val and any(re.search(pat, field_val, re.IGNORECASE) for pat in DANGER_PATTERNS):
            return 0.0, "rejected_unsafe", "Prohibited script or shell injection pattern detected in test metadata."

    for act in actions:
        for val in (getattr(act, "selector", ""), getattr(act, "value", ""), getattr(act, "expected", "")):
            if val and any(re.search(pat, val, re.IGNORECASE) for pat in DANGER_PATTERNS):
                return 0.0, "rejected_unsafe", "Prohibited script injection pattern in action selector or value."

    # 4. Target origin enforcement
    if target_origin:
        for act in actions:
            if getattr(act, "action", "") == "navigate":
                dest = getattr(act, "selector", "") or getattr(act, "value", "")
                if dest and not dest.startswith("/") and not dest.startswith("#"):
                    parsed = urlparse(dest)
                    if parsed.scheme in {"http", "https"} and not same_origin(dest, target_origin):
                        return 0.0, "rejected_unsafe", f"Unauthorized cross-origin navigation to '{dest}'."

    # 5. Check authentication prerequisites
    has_creds = False
    if credentials:
        user = getattr(credentials, "username", "")
        pwd = getattr(credentials, "password", "")
        if isinstance(credentials, dict):
            user = credentials.get("username", "")
            pwd = credentials.get("password", "")
        has_creds = bool(user and pwd)

    preconditions = [str(p).strip().lower() for p in (getattr(test_case, "preconditions", []) or [])]

    # Explicit structured metadata check if available on test_case
    structured_requires_auth = getattr(test_case, "requires_auth", None)

    # 5a. Explicit unauthenticated / public check
    is_explicit_unauth = any(
        bool(re.search(r"\b(unauth(enticated)?|no\s+auth|not\s+logged\s+in|anonymous|guest|public|logged\s+out|without\s+auth(entication)?|unrestricted)\b", p))
        for p in preconditions
    )

    # 5b. Informational / audit inspection check (e.g. security header audits, form inspections)
    is_informational_audit = any(
        bool(re.search(r"\b(audit|inspect(ion)?|headers?|screen(ing)?|probe|display|status\s+code)\b", p))
        and not bool(re.search(r"\b(requires?\s+auth|authenticated\s+session|valid\s+credentials?|active\s+session|must\s+be\s+logged\s+in)\b", p))
        for p in preconditions
    )

    # 5c. Token-based positive authentication requirement check
    # Matches explicit session/login requirement phrases, not mere occurrences of "login" or "auth"
    AUTH_REQUIREMENT_PATTERN = re.compile(
        r"\b(requires?\s+(auth(entication)?|login|credentials?)|"
        r"authenticated\s+(user|session|state|account|client)|"
        r"active\s+(session|user\s+session|authenticated\s+session)|"
        r"valid\s+(credentials?|auth\s+token|login)|"
        r"must\s+be\s+logged\s+in|"
        r"login\s+required|"
        r"require\s+login)\b"
    )
    has_auth_requirement = any(bool(AUTH_REQUIREMENT_PATTERN.search(p)) for p in preconditions)

    if structured_requires_auth is not None:
        needs_auth = bool(structured_requires_auth)
    elif is_explicit_unauth or is_informational_audit:
        needs_auth = False
    else:
        needs_auth = has_auth_requirement or cat == "checkout"

    if needs_auth and not has_creds:
        # Check if test performs its own login inside its actions
        has_login_action = any(
            any(k in str(getattr(a, "selector", "")).lower() or k in str(getattr(a, "value", "")).lower() for k in ("input#email", "input#username", "loginbutton", "login-button"))
            for a in actions
        )
        if not has_login_action:
            return 0.0, "blocked_prerequisite", "Requires authenticated session or test credentials, but none provided."

    # 6. Mutation category authorization
    is_mutation = cat in {"cart", "checkout", "mutation", "flow", "destructive"} or getattr(test_case, "destructive", False)
    if is_mutation:
        if not allow_mutations:
            return 0.0, "blocked_prerequisite", f"Mutation testing disabled for category '{cat}' (allow_mutations=False)."
        req = RunRequest(url=target_origin or "http://localhost", allow_mutations=allow_mutations)
        if not is_workflow_mutation_authorized(req, target_url=target_origin, category=cat):
            return 0.0, "rejected_unsafe", f"Mutation testing unauthorized for category '{cat}'."

    # 7. Check if test requires setup but can proceed
    if needs_auth and has_creds:
        return 0.9, "needs_setup", "Requires test session setup; credentials are available."

    return 1.0, "ready", "Prerequisites satisfied."


# ---------------------------------------------------------------------------
# Scoring Component Calculators
# ---------------------------------------------------------------------------

def compute_risk_score(
    test_case: TestCase,
    config: PrioritizationConfig,
    route_errors: dict[str, int] | None = None,
    history: list[TestExecutionAttempt] | None = None,
) -> float:
    """Calculate normalized risk score in [0.0, 1.0]."""
    score = 0.10
    cat = (getattr(test_case, "category", "") or "").strip().lower()

    # Journey criticality
    if any(h in cat for h in config.high_risk_categories):
        score += 0.40
    elif any(m in cat for m in config.medium_risk_categories):
        score += 0.25
    else:
        score += 0.10

    # Route error density
    target_url = getattr(test_case, "page_url", "")
    if target_url and route_errors:
        errs = route_errors.get(target_url, 0)
        if errs > 0:
            score += min(0.30, errs * 0.10)

    # Historical failure signal (reproducible defect risk)
    if history:
        recent = history[:5]
        fails = sum(1 for a in recent if a.status in {"failed", "error"})
        if fails > 0:
            score += min(0.25, (fails / len(recent)) * 0.25)

    return _clamp_01(score)


def compute_novelty_score(
    test_case: TestCase,
    nodes: dict[str, InteractionNode] | None = None,
    edges: dict[str, InteractionEdge] | None = None,
    history: list[TestExecutionAttempt] | None = None,
) -> float:
    """Calculate normalized novelty score in [0.0, 1.0]."""
    # 1. Historical execution frequency
    if not history:
        base_novelty = 0.85
    else:
        attempts_count = len(history)
        if attempts_count == 1:
            base_novelty = 0.45
        elif attempts_count == 2:
            base_novelty = 0.25
        else:
            base_novelty = 0.05

    # 2. Unvisited route bonus
    route_bonus = 0.0
    tc_url = getattr(test_case, "page_url", "")
    if nodes and tc_url:
        node = nodes.get(tc_url)
        if node and not getattr(node, "visited", False):
            route_bonus = 0.15

    # 3. Untested transition bonus
    edge_bonus = 0.0
    if edges:
        for action in getattr(test_case, "actions", []) or []:
            sel = getattr(action, "selector", "") or ""
            for edge in edges.values():
                if edge.status in {"untested", "observed"} and edge.trigger_element in sel:
                    edge_bonus = 0.15
                    break

    return _clamp_01(base_novelty + route_bonus + edge_bonus)


def compute_uncertainty_score(
    test_case: TestCase,
    history: list[TestExecutionAttempt] | None = None,
) -> float:
    """Calculate normalized uncertainty score in [0.0, 1.0]."""
    if not history:
        # Tests without history have moderate uncertainty (neither proven nor disproven)
        return 0.50

    statuses = [a.status for a in history]
    passes = sum(1 for s in statuses if s == "passed")
    fails = sum(1 for s in statuses if s in {"failed", "error"})

    # Flakiness signal: both passes and failures present
    if passes > 0 and fails > 0:
        uncertainty = 0.80
    elif fails > 0:
        # Consistently fails: predictable failure
        uncertainty = 0.35
    else:
        # Consistently passes: low uncertainty
        uncertainty = max(0.05, 0.30 - (passes * 0.08))

    # Assertion check: tests with 0 assertions have higher uncertainty
    has_assertions = any(
        getattr(a, "action", "").startswith("assert_")
        for a in (getattr(test_case, "actions", []) or [])
    ) or bool(getattr(test_case, "assertion_results", []))

    if not has_assertions:
        uncertainty += 0.15

    return _clamp_01(uncertainty)


def compute_expected_coverage_gain(
    test_case: TestCase,
    nodes: dict[str, InteractionNode] | None = None,
    edges: dict[str, InteractionEdge] | None = None,
    gaps: list[CoverageGap] | None = None,
    exercised_elements: set[str] | None = None,
    config: PrioritizationConfig | None = None,
) -> float:
    """Calculate normalized expected coverage gain in [0.0, 1.0].

    Deterministically scores:
    1. Coverage gaps addressed (high, medium, low).
    2. Expected new interactive elements (unexercised elements matching test actions).
    3. Expected new transitions (unverified edges triggered by test actions).
    4. Unvisited page/route reach.
    """
    conf = config or PrioritizationConfig()
    exercised = exercised_elements or set()
    actions = getattr(test_case, "actions", []) or []
    tc_url = getattr(test_case, "page_url", "")
    if not tc_url:
        for a in actions:
            if getattr(a, "action", "") == "navigate":
                tc_url = getattr(a, "selector", "") or getattr(a, "value", "")
                break

    # 1. Addresses a recognized coverage gap
    gap_score = 0.0
    if gaps:
        tc_desc = getattr(test_case, "description", "").lower()
        tc_source = getattr(test_case, "source_observation", "")
        tc_title = getattr(test_case, "title", "").lower()

        for g in gaps:
            g_target = (getattr(g, "target", "") or "").strip()
            g_id = (getattr(g, "id", "") or "").strip()
            matched_gap = False
            if g_id and (g_id in tc_source or g_id.lower() in tc_desc):
                matched_gap = True
            elif g_target and (
                (tc_url and g_target in tc_url)
                or (tc_title and g_target.lower() in tc_title)
            ):
                matched_gap = True

            if matched_gap:
                g_prio = (getattr(g, "priority", "") or "").lower().strip()
                if g_prio == "high":
                    this_gap_val = 1.0
                elif g_prio == "medium":
                    this_gap_val = 0.70
                elif g_prio == "low":
                    this_gap_val = 0.40
                else:
                    # Fallback to numeric score if priority label is absent/unknown
                    try:
                        raw_score = float(getattr(g, "score", 0.0) or 0.0)
                    except (ValueError, TypeError):
                        raw_score = 0.0
                    norm_score = raw_score / 100.0 if raw_score > 1.0 else max(0.0, raw_score)
                    if norm_score >= 0.70:
                        this_gap_val = 1.0
                    elif norm_score >= 0.40:
                        this_gap_val = 0.70
                    else:
                        this_gap_val = 0.40
                gap_score = max(gap_score, this_gap_val)

    # 2. Targets unexercised interactive elements
    element_score = 0.0
    if nodes and actions:
        target_nodes: list[InteractionNode] = []
        if tc_url:
            norm_tc_url = canonical_state_url(tc_url)
            matching = [
                n for n in nodes.values()
                if canonical_state_url(n.url) == norm_tc_url
                or canonical_state_url(getattr(n, "id", "")) == norm_tc_url
            ]
            if matching:
                target_nodes.extend(matching)
            elif tc_url in nodes:
                target_nodes.append(nodes[tc_url])
            else:
                target_nodes = list(nodes.values())
        else:
            target_nodes = list(nodes.values())

        matched_unexercised_keys: set[str] = set()
        matched_exercised_keys: set[str] = set()

        for action in actions:
            act_type = getattr(action, "action", "")
            if act_type in ("navigate", "wait_for"):
                continue
            sel = (getattr(action, "selector", "") or "").strip()
            val = (getattr(action, "value", "") or "").strip()
            target_sel = sel or val
            if not target_sel:
                continue
            comps = extract_selector_components(target_sel)
            if not comps:
                continue

            for node in target_nodes:
                for el in node.interactive_elements:
                    el_key = extract_stable_element_id(el, node.url)
                    for comp in comps:
                        matched, _ = match_element_selector(comp, el)
                        if matched:
                            if el_key not in exercised:
                                matched_unexercised_keys.add(el_key)
                            else:
                                matched_exercised_keys.add(el_key)
                            break

        unexercised_matches = len(matched_unexercised_keys)
        already_exercised_matches = len(matched_exercised_keys)

        if unexercised_matches > 0:
            element_score = min(1.0, 0.50 + 0.25 * min(2, unexercised_matches - 1))
        elif already_exercised_matches > 0:
            element_score = 0.0

    # 3. Targets unverified transitions
    transition_score = 0.0
    if edges and actions:
        matched_unverified_edges: set[str] = set()
        for action in actions:
            act_type = (getattr(action, "action", "") or "").lower().strip()
            if not act_type or act_type in ("wait_for", "assert", "assert_text", "assert_element", "assert_visible", "screenshot"):
                continue
            sel = (getattr(action, "selector", "") or getattr(action, "value", "") or "").strip()
            if not sel:
                continue
            for edge_id, edge in edges.items():
                if edge.status != "verified" and edge.trigger_action:
                    if edge.trigger_action.lower().strip() == act_type:
                        trig_el = (edge.trigger_element or "").strip()
                        if trig_el and (trig_el in sel or sel in trig_el):
                            matched_unverified_edges.add(edge_id)
        unverified_trans_matches = len(matched_unverified_edges)
        if unverified_trans_matches > 0:
            transition_score = min(1.0, 0.60 + 0.20 * min(2, unverified_trans_matches - 1))

    # 4. Targets an unvisited node
    page_score = 0.0
    if nodes and tc_url:
        node = nodes.get(tc_url)
        if node and not getattr(node, "visited", False):
            page_score = 1.0

    # Combine signals using normalized sub-weights
    weighted_gain = (
        conf.weight_cov_gap * gap_score
        + conf.weight_cov_element * element_score
        + conf.weight_cov_transition * transition_score
        + conf.weight_cov_page * page_score
    )

    gain = 0.05 + 0.95 * weighted_gain
    return _clamp_01(gain)


def compute_execution_cost_penalty(
    test_case: TestCase,
    history: list[TestExecutionAttempt] | None = None,
    config: PrioritizationConfig | None = None,
) -> float:
    """Calculate normalized execution cost penalty in [0.0, 1.0]."""
    conf = config or PrioritizationConfig()
    durations = [a.duration_ms for a in history if a.duration_ms > 0] if history else []

    if durations:
        avg_duration = sum(durations) / len(durations)
    else:
        # Estimate from action count: 400ms per action baseline
        action_count = len(getattr(test_case, "actions", []) or [])
        avg_duration = max(300.0, action_count * 400.0)

    # Scale between low threshold and high threshold
    if avg_duration <= conf.cost_threshold_low_ms:
        penalty = 0.05 + 0.15 * (avg_duration / conf.cost_threshold_low_ms)
    elif avg_duration <= conf.cost_threshold_high_ms:
        penalty = 0.20 + 0.50 * ((avg_duration - conf.cost_threshold_low_ms) / (conf.cost_threshold_high_ms - conf.cost_threshold_low_ms))
    else:
        penalty = min(1.0, 0.70 + 0.30 * ((avg_duration - conf.cost_threshold_high_ms) / conf.cost_threshold_high_ms))

    return _clamp_01(penalty)


# ---------------------------------------------------------------------------
# Adaptive Prioritizer Service
# ---------------------------------------------------------------------------

class AdaptivePrioritizer:
    """Deterministic, explainable adaptive prioritization engine."""

    def __init__(
        self,
        config: PrioritizationConfig | None = None,
        application_name: str = "",
        target_origin: str = "",
        allow_mutations: bool = False,
        credentials: Any | None = None,
        db_url: str | None = None,
    ) -> None:
        self.config = config or PrioritizationConfig()
        self.application_name = application_name
        self.target_origin = target_origin
        self.allow_mutations = allow_mutations
        self.credentials = credentials
        self.db_url = db_url

    def score_candidate(
        self,
        test_case: TestCase,
        nodes: dict[str, InteractionNode] | None = None,
        edges: dict[str, InteractionEdge] | None = None,
        gaps: list[CoverageGap] | None = None,
        history: list[TestExecutionAttempt] | None = None,
        route_errors: dict[str, int] | None = None,
        exercised_elements: set[str] | None = None,
        run_id: str | None = None,
        iteration: int = 1,
    ) -> PrioritizedCandidate:
        """Score a single candidate test deterministically."""
        sig = compute_test_signature(test_case)

        # 1. Assess prerequisite and safety constraints
        prereq_score, readiness, rejection_reason = check_prerequisites_and_safety(
            test_case,
            target_origin=self.target_origin,
            allow_mutations=self.allow_mutations,
            credentials=self.credentials,
        )

        # 2. Compute individual components in [0.0, 1.0]
        risk = compute_risk_score(test_case, self.config, route_errors, history)
        novelty = compute_novelty_score(test_case, nodes, edges, history)
        uncertainty = compute_uncertainty_score(test_case, history)
        coverage_gain = compute_expected_coverage_gain(
            test_case,
            nodes=nodes,
            edges=edges,
            gaps=gaps,
            exercised_elements=exercised_elements,
            config=self.config,
        )
        cost_penalty = compute_execution_cost_penalty(test_case, history, self.config)

        # 3. Calculate bounded total score
        # Raw score combination
        raw_score = (
            self.config.weight_risk * risk
            + self.config.weight_novelty * novelty
            + self.config.weight_uncertainty * uncertainty
            + self.config.weight_coverage_gain * coverage_gain
            - self.config.weight_cost_penalty * cost_penalty
        )
        bounded_score = _clamp_01(raw_score)

        # If prerequisites are unmet (0.0), total score is strictly 0.0
        final_score = round(bounded_score * prereq_score * 100.0, 2)

        # 4. Build concise explanation
        if readiness == "rejected_unsafe":
            explanation = f"Disqualified (rejected_unsafe): {rejection_reason} Total score set to 0.0."
        elif readiness == "blocked_prerequisite":
            explanation = f"Deferred (blocked_prerequisite): {rejection_reason} Total score set to 0.0."
        else:
            notes: list[str] = []
            if history:
                statuses = [a.status for a in history]
                p_cnt = sum(1 for s in statuses if s == "passed")
                f_cnt = sum(1 for s in statuses if s in {"failed", "error"})
                if p_cnt > 0 and f_cnt > 0:
                    notes.append("Flakiness detected across previous attempts")
                elif f_cnt > 0:
                    notes.append(f"History contains {f_cnt} defect failures")
            if readiness == "needs_setup":
                notes.append(rejection_reason)
            note_str = f" [{'; '.join(notes)}]" if notes else ""
            prereq_str = f", prereq={prereq_score:.2f}" if 0.0 < prereq_score < 1.0 else ""
            explanation = (
                f"Ranked ({readiness}, total={final_score}): "
                f"risk={risk:.2f}, nov={novelty:.2f}, unc={uncertainty:.2f}, "
                f"cov={coverage_gain:.2f}, cost={cost_penalty:.2f}{prereq_str}.{note_str}"
            )

        score_id = f"prio-{run_id or 'dry'}-{test_case.id}-{iteration}"
        prio_score = PrioritizationScore(
            id=score_id,
            test_id=test_case.id,
            run_id=run_id or "",
            test_signature=sig,
            iteration=iteration,
            total_score=final_score,
            risk_score=risk,
            novelty_score=novelty,
            uncertainty_score=uncertainty,
            expected_coverage_gain=coverage_gain,
            execution_cost_penalty=cost_penalty,
            prerequisite_satisfaction=prereq_score,
            explanation=explanation,
        )

        return PrioritizedCandidate(
            test_case=test_case,
            score=prio_score,
            readiness=readiness,
            rejection_reason=rejection_reason,
        )

    def rank(
        self,
        candidates: list[TestCase],
        nodes: dict[str, InteractionNode] | None = None,
        edges: dict[str, InteractionEdge] | None = None,
        gaps: list[CoverageGap] | None = None,
        history: dict[str, list[TestExecutionAttempt]] | None = None,
        route_errors: dict[str, int] | None = None,
        exercised_elements: set[str] | None = None,
        run_id: str | None = None,
        iteration: int = 1,
        persist: bool = False,
    ) -> list[PrioritizedCandidate]:
        """Rank candidates using deterministic scoring and strict tie-breaking."""
        if not candidates:
            return []

        # Load history from database if not explicitly provided
        loaded_history: dict[str, list[TestExecutionAttempt]] = {}
        if history is not None:
            loaded_history = history
        elif self.db_url and self.application_name:
            from qa_agent.core.database import get_test_execution_history
            for tc in candidates:
                sig = compute_test_signature(tc)
                if sig not in loaded_history:
                    try:
                        loaded_history[sig] = get_test_execution_history(
                            self.application_name, sig, limit=50, db_url=self.db_url
                        )
                    except Exception:
                        loaded_history[sig] = []

        # Score all candidates
        scored: list[PrioritizedCandidate] = []
        for tc in candidates:
            sig = compute_test_signature(tc)
            tc_history = loaded_history.get(sig, [])
            candidate = self.score_candidate(
                tc,
                nodes=nodes,
                edges=edges,
                gaps=gaps,
                history=tc_history,
                route_errors=route_errors,
                exercised_elements=exercised_elements,
                run_id=run_id,
                iteration=iteration,
            )
            scored.append(candidate)

        # Deterministic tie-breaking sort
        pri_map = {"critical": 4, "high": 3, "medium": 2, "low": 1}

        def _sort_key(item: PrioritizedCandidate) -> tuple:
            sc = item.score
            tc = item.test_case
            tc_pri = pri_map.get((getattr(tc, "priority", "") or "").lower(), 0)
            return (
                -sc.total_score,
                -sc.expected_coverage_gain,
                -tc_pri,
                -sc.risk_score,
                -sc.novelty_score,
                sc.test_signature,
                getattr(tc, "id", ""),
            )

        scored.sort(key=_sort_key)

        # Persist scores if requested and a valid run ID is present
        if persist and run_id:
            from qa_agent.core.database import save_prioritization_scores
            save_prioritization_scores([c.score for c in scored], db_url=self.db_url)

        return scored


# ---------------------------------------------------------------------------
# Convenience Functional API
# ---------------------------------------------------------------------------

def prioritize_test_cases(
    candidates: list[TestCase],
    application_name: str = "",
    target_origin: str = "",
    nodes: dict[str, InteractionNode] | None = None,
    edges: dict[str, InteractionEdge] | None = None,
    gaps: list[CoverageGap] | None = None,
    history: dict[str, list[TestExecutionAttempt]] | None = None,
    route_errors: dict[str, int] | None = None,
    exercised_elements: set[str] | None = None,
    config: PrioritizationConfig | None = None,
    allow_mutations: bool = False,
    credentials: Any | None = None,
    run_id: str | None = None,
    iteration: int = 1,
    persist: bool = False,
    db_url: str | None = None,
) -> list[PrioritizedCandidate]:
    """Convenience wrapper for deterministic test prioritization."""
    prioritizer = AdaptivePrioritizer(
        config=config,
        application_name=application_name,
        target_origin=target_origin,
        allow_mutations=allow_mutations,
        credentials=credentials,
        db_url=db_url,
    )
    return prioritizer.rank(
        candidates,
        nodes=nodes,
        edges=edges,
        gaps=gaps,
        history=history,
        route_errors=route_errors,
        exercised_elements=exercised_elements,
        run_id=run_id,
        iteration=iteration,
        persist=persist,
    )
