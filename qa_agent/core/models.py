from __future__ import annotations

from dataclasses import asdict, dataclass, field, is_dataclass
from enum import Enum
import math
from pathlib import Path
import re
from typing import Any
from uuid import uuid4

from qa_agent.core.redaction import redact_dict
from qa_agent.core.target_url import validate_target_url


class Severity(str, Enum):
    CRITICAL = "Critical"
    HIGH = "High"
    MEDIUM = "Medium"
    LOW = "Low"
    INFORMATIONAL = "Informational"


@dataclass(slots=True)
class Credentials:
    """Authentication credentials and verification configuration.

    Verification signals are evaluated with the following deterministic precedence:
      1. authenticated_selector: DOM element visible only in authenticated state (strongest UI signal).
      2. authenticated_url: Non-root, application-specific authenticated route or SPA fragment.
      3. session_cookie_name: Cookie present in browser context with non-empty session value.
      4. auth_token_key: Token key present in localStorage or sessionStorage (presence indicates client
         possession; pairing with a route or UI selector is recommended where feasible).
    """
    username: str = ""
    password: str = ""
    username_selector: str = (
        'input[type="email"], input[name="username"], input[name="email"], '
        'input[autocomplete="username"]'
    )
    password_selector: str = 'input[type="password"]'
    submit_selector: str = 'button[type="submit"], input[type="submit"]'
    authenticated_selector: str = ""
    authenticated_url: str = ""
    session_cookie_name: str = ""
    auth_token_key: str = ""


@dataclass(slots=True)
class RoleAccount:
    """An explicitly authorised account used for role-comparison testing."""
    role: str
    credentials: Credentials
    api_headers: dict[str, str] = field(default_factory=dict)


@dataclass(slots=True)
class WorkflowStep:
    """One declarative browser action in an approved business workflow."""
    action: str
    selector: str = ""
    value: str = ""
    expected_text: str = ""
    url: str = ""


@dataclass(slots=True)
class WorkflowDefinition:
    name: str
    steps: list[WorkflowStep] = field(default_factory=list)
    destructive: bool = False


@dataclass(slots=True)
class DatabaseVerification:
    """Read-only query contract for verifying an authorised mutation outcome."""
    query: str
    expected_value: str = ""
    connection_url: str | None = None


@dataclass(slots=True)
class AdaptiveExecutionConfig:
    """Explicit hard budgets and configuration for bounded adaptive execution loop (Phase 6.3)."""
    max_iterations: int = 10
    max_executed_tests: int = 25
    max_attempts_per_signature: int = 2
    max_elapsed_seconds: float = 300.0
    max_browser_actions: int = 150
    max_consecutive_failures: int | None = 5
    target_coverage_pct: float | None = None
    retry_transient_failures: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.max_iterations, int) or self.max_iterations < 1:
            raise ValueError(f"max_iterations must be a positive integer >= 1, got {self.max_iterations!r}")
        if not isinstance(self.max_executed_tests, int) or self.max_executed_tests < 1:
            raise ValueError(f"max_executed_tests must be a positive integer >= 1, got {self.max_executed_tests!r}")
        if not isinstance(self.max_attempts_per_signature, int) or self.max_attempts_per_signature < 1:
            raise ValueError(f"max_attempts_per_signature must be a positive integer >= 1, got {self.max_attempts_per_signature!r}")
        try:
            sec = float(self.max_elapsed_seconds)
            if math.isnan(sec) or math.isinf(sec) or sec <= 0.0:
                raise ValueError()
            object.__setattr__(self, "max_elapsed_seconds", sec)
        except Exception:
            raise ValueError(f"max_elapsed_seconds must be a positive number > 0, got {self.max_elapsed_seconds!r}")
        if not isinstance(self.max_browser_actions, int) or self.max_browser_actions < 1:
            raise ValueError(f"max_browser_actions must be a positive integer >= 1, got {self.max_browser_actions!r}")
        if self.max_consecutive_failures is not None:
            if not isinstance(self.max_consecutive_failures, int) or self.max_consecutive_failures < 1:
                raise ValueError(f"max_consecutive_failures must be a positive integer >= 1 or None, got {self.max_consecutive_failures!r}")
        if self.target_coverage_pct is not None:
            try:
                cov = float(self.target_coverage_pct)
                if math.isnan(cov) or math.isinf(cov) or not (0.0 < cov <= 100.0):
                    raise ValueError()
                object.__setattr__(self, "target_coverage_pct", cov)
            except Exception:
                raise ValueError(f"target_coverage_pct must be in range (0.0, 100.0], got {self.target_coverage_pct!r}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "max_iterations": self.max_iterations,
            "max_executed_tests": self.max_executed_tests,
            "max_attempts_per_signature": self.max_attempts_per_signature,
            "max_elapsed_seconds": self.max_elapsed_seconds,
            "max_browser_actions": self.max_browser_actions,
            "max_consecutive_failures": self.max_consecutive_failures,
            "target_coverage_pct": self.target_coverage_pct,
            "retry_transient_failures": self.retry_transient_failures,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AdaptiveExecutionConfig":
        if not isinstance(data, dict):
            return cls()
        fields = {
            "max_iterations", "max_executed_tests", "max_attempts_per_signature",
            "max_elapsed_seconds", "max_browser_actions", "max_consecutive_failures",
            "target_coverage_pct", "retry_transient_failures",
        }
        kwargs = {k: v for k, v in data.items() if k in fields and v is not None}
        return cls(**kwargs)


@dataclass(slots=True)
class RunRequest:
    url: str
    application_name: str = "Web Application"
    description: str = ""
    credentials: Credentials = field(default_factory=Credentials)
    user_roles: list[str] = field(default_factory=list)
    expected_workflows: list[str] = field(default_factory=list)
    business_rules: list[str] = field(default_factory=list)
    test_priorities: list[str] = field(default_factory=list)
    environment: str = "QA"
    api_documentation_url: str | None = None
    api_base_url: str | None = None
    max_pages: int = 15
    max_depth: int = 2
    allow_mutations: bool = False
    security_authorized: bool = False
    allow_active_security_probes: bool = False
    load_test_authorized: bool = False
    load_virtual_users: int = 5
    load_duration_seconds: int = 15
    security_probe_paths: list[str] = field(default_factory=list)
    allow_api_mutations: bool = False
    browser_names: list[str] = field(default_factory=lambda: ["chromium"])
    mobile_emulation: bool = False
    baseline_dir: str = "baseline"
    axe_script_path: str | None = None
    openai_model: str | None = None
    capture_video: bool = True
    capture_har: bool = True
    jira_webhook_url: str | None = None
    notification_webhooks: list[str] = field(default_factory=list)
    allow_production: bool = False
    headless: bool = True
    # --- New fields for 100% compliance ---
    test_logout: bool = False
    test_session_timeout: bool = False
    session_idle_seconds: int = 30
    dark_mode_testing: bool = False
    parallel_browsers: bool = False
    locust_authorized: bool = False
    db_url: str | None = None
    detect_overlaps: bool = False
    test_data_persistence: bool = False
    csrf_check: bool = False
    rate_limit_check: bool = False
    file_upload_check: bool = False
    cls_threshold: float = 0.1
    tti_threshold_ms: float = 3800.0
    test_keyboard_navigation: bool = False
    role_accounts: list[RoleAccount] = field(default_factory=list)
    workflow_definitions: list[WorkflowDefinition] = field(default_factory=list)
    database_verifications: list[DatabaseVerification] = field(default_factory=list)
    api_headers: dict[str, str] = field(default_factory=dict)
    ai_metadata: dict[str, Any] = field(default_factory=dict)
    baseline_version: str = "approved"
    approve_visual_baseline: bool = False
    test_boundary_values: bool = False
    test_negative_inputs: bool = False
    test_button_functionality: bool = False
    inferred_workflows: list[str] = field(default_factory=list)
    zap_proxy: str | None = None
    locator_confidence_threshold: float = 0.2
    max_actions: int = 50
    responsive_comparison: bool = False
    timeout_seconds: int = 300
    adaptive_mode: bool = False
    adaptive_config: AdaptiveExecutionConfig | None = None

    def __post_init__(self) -> None:
        self.url = validate_target_url(self.url, source="RunRequest.url")

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RunRequest":
        payload = dict(data)
        credentials = payload.get("credentials", {})
        cred_fields = set(Credentials.__dataclass_fields__.keys())
        if isinstance(credentials, dict):
            payload["credentials"] = Credentials(**{k: v for k, v in credentials.items() if k in cred_fields})
        def parse_credentials(value: object) -> Credentials:
            return Credentials(**{k: v for k, v in (value if isinstance(value, dict) else {}).items() if k in cred_fields})
        payload["role_accounts"] = [
            RoleAccount(str(item.get("role", "")), parse_credentials(item.get("credentials")), dict(item.get("api_headers", {})))
            for item in payload.get("role_accounts", []) if isinstance(item, dict) and item.get("role")
        ]
        payload["workflow_definitions"] = [
            WorkflowDefinition(
                str(item.get("name", "")),
                [WorkflowStep(**{k: str(v) for k, v in step.items() if k in WorkflowStep.__dataclass_fields__})
                 for step in item.get("steps", []) if isinstance(step, dict)],
                bool(item.get("destructive", False)),
            ) for item in payload.get("workflow_definitions", []) if isinstance(item, dict) and item.get("name")
        ]
        payload["database_verifications"] = [
            DatabaseVerification(**{k: str(v) if v is not None else None for k, v in item.items() if k in DatabaseVerification.__dataclass_fields__})
            for item in payload.get("database_verifications", []) if isinstance(item, dict) and item.get("query")
        ]
        if "adaptive_config" in payload and isinstance(payload["adaptive_config"], dict):
            payload["adaptive_config"] = AdaptiveExecutionConfig.from_dict(payload["adaptive_config"])
        # Filter unknown keys so old JSON payloads stay compatible with new fields
        known: set[str] = set(cls.__dataclass_fields__.keys())
        payload = {k: v for k, v in payload.items() if k in known}
        return cls(**payload)


@dataclass(slots=True)
class AssertionResult:
    name: str
    assertion_type: str
    expected: Any
    actual: Any
    passed: bool
    message: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "assertion_type": self.assertion_type,
            "expected": self.expected,
            "actual": self.actual,
            "passed": self.passed,
            "message": self.message,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AssertionResult":
        return cls(
            name=str(data.get("name", "")),
            assertion_type=str(data.get("assertion_type", "")),
            expected=data.get("expected"),
            actual=data.get("actual"),
            passed=bool(data.get("passed", False)),
            message=str(data.get("message", "")),
        )


@dataclass(slots=True)
class StepResult:
    step_number: int
    description: str
    action: str
    expected_state: str
    actual_state: str
    status: str = "passed"
    duration_ms: float = 0.0
    evidence_path: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "step_number": self.step_number,
            "description": self.description,
            "action": self.action,
            "expected_state": self.expected_state,
            "actual_state": self.actual_state,
            "status": self.status,
            "duration_ms": self.duration_ms,
            "evidence_path": self.evidence_path,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "StepResult":
        return cls(
            step_number=int(data.get("step_number", 0)),
            description=str(data.get("description", "")),
            action=str(data.get("action", "")),
            expected_state=str(data.get("expected_state", "")),
            actual_state=str(data.get("actual_state", "")),
            status=str(data.get("status", "passed")),
            duration_ms=float(data.get("duration_ms", 0.0)),
            evidence_path=data.get("evidence_path"),
        )


@dataclass(slots=True)
class FunctionalAction:
    action: str
    selector: str = ""
    by: str = "css"
    value: str = ""
    expected: str = ""
    timeout_ms: int = 5000
    optional: bool = False
    attribute_name: str = ""
    expected_status: int = 200
    description: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "selector": self.selector,
            "by": self.by,
            "value": self.value,
            "expected": self.expected,
            "timeout_ms": self.timeout_ms,
            "optional": self.optional,
            "attribute_name": self.attribute_name,
            "expected_status": self.expected_status,
            "description": self.description,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "FunctionalAction":
        return cls(
            action=str(data.get("action", "")),
            selector=str(data.get("selector", "")),
            by=str(data.get("by", "css")),
            value=str(data.get("value", "")),
            expected=str(data.get("expected", "")),
            timeout_ms=int(data.get("timeout_ms", 5000)),
            optional=bool(data.get("optional", False)),
            attribute_name=str(data.get("attribute_name", "")),
            expected_status=int(data.get("expected_status", 200)),
            description=str(data.get("description", "")),
        )


@dataclass(slots=True)
class TestCase:
    __test__ = False
    id: str
    title: str
    category: str = "functional"
    priority: str = "medium"
    steps: list[str] = field(default_factory=list)
    expected: str = ""
    destructive: bool = False
    status: str = "pending"
    actual: str = ""
    evidence: list[Evidence] = field(default_factory=list)
    # Extended functional testing fields
    description: str = ""
    preconditions: list[str] = field(default_factory=list)
    actions: list[FunctionalAction] = field(default_factory=list)
    assertion_results: list[AssertionResult] = field(default_factory=list)
    step_results: list[StepResult] = field(default_factory=list)
    start_time: str | None = None
    duration_ms: float = 0.0
    page_url: str = ""
    failure_reason: str = ""
    console_errors: list[str] = field(default_factory=list)
    network_errors: list[str] = field(default_factory=list)
    linked_finding_id: str | None = None
    # Autonomous workflow lifecycle fields
    provenance: str = "predefined"
    setup_actions: list[FunctionalAction] = field(default_factory=list)
    cleanup_actions: list[FunctionalAction] = field(default_factory=list)
    cleanup_error: str = ""
    failure_diagnosis: str = ""
    rationale: str = ""
    source_observation: str = ""
    discovered_pages: list[PageSnapshot] = field(default_factory=list)

    def mark_passed(self, actual: str = "") -> None:
        self.status = "passed"
        if actual:
            self.actual = actual

    def mark_failed(self, reason: str, actual: str = "") -> None:
        self.status = "failed"
        self.failure_reason = reason
        if actual:
            self.actual = actual

    def mark_blocked(self, reason: str) -> None:
        self.status = "blocked"
        self.failure_reason = reason
        self.actual = f"Blocked: {reason}"

    def mark_error(self, reason: str) -> None:
        self.status = "error"
        self.failure_reason = reason
        self.actual = f"Error: {reason}"

    def to_dict(self) -> dict[str, Any]:
        """Serialize TestCase into a JSON-compatible, secret-redacted dictionary."""
        def _ser_action(act: Any) -> dict[str, Any]:
            if hasattr(act, "to_dict"):
                d = act.to_dict()
            elif isinstance(act, dict):
                d = dict(act)
            else:
                d = asdict(act) if is_dataclass(act) else dict(act)
            # Redact passwords/tokens from action values
            sel = str(d.get("selector", "")).lower()
            val = str(d.get("value", ""))
            if "password" in sel or "token" in sel or "secret" in sel:
                if val:
                    d["value"] = "[REDACTED]"
            return d

        return {
            "id": self.id,
            "title": self.title,
            "category": self.category,
            "priority": self.priority,
            "steps": list(self.steps),
            "expected": self.expected,
            "destructive": self.destructive,
            "status": self.status,
            "actual": self.actual,
            "evidence": [e.to_dict() if hasattr(e, "to_dict") else asdict(e) if is_dataclass(e) else dict(e) for e in self.evidence],
            "description": self.description,
            "preconditions": list(self.preconditions),
            "actions": [_ser_action(a) for a in self.actions],
            "assertion_results": [ar.to_dict() if hasattr(ar, "to_dict") else asdict(ar) if is_dataclass(ar) else dict(ar) for ar in self.assertion_results],
            "step_results": [sr.to_dict() if hasattr(sr, "to_dict") else asdict(sr) if is_dataclass(sr) else dict(sr) for sr in self.step_results],
            "start_time": self.start_time,
            "duration_ms": self.duration_ms,
            "page_url": self.page_url,
            "failure_reason": self.failure_reason,
            "console_errors": list(self.console_errors),
            "network_errors": list(self.network_errors),
            "linked_finding_id": self.linked_finding_id,
            "provenance": self.provenance,
            "setup_actions": [_ser_action(sa) for sa in self.setup_actions],
            "cleanup_actions": [_ser_action(ca) for ca in self.cleanup_actions],
            "cleanup_error": self.cleanup_error,
            "failure_diagnosis": self.failure_diagnosis,
            "rationale": self.rationale,
            "source_observation": self.source_observation,
            "discovered_pages": [
                {
                    "url": getattr(p, "url", ""),
                    "title": getattr(p, "title", ""),
                    "status": getattr(p, "status", None),
                    "interactive_elements": list(getattr(p, "interactive_elements", []) or []),
                }
                for p in self.discovered_pages
            ],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TestCase":
        raw_actions = data.get("actions") or []
        actions = [
            FunctionalAction.from_dict(a) if isinstance(a, dict) else a
            for a in raw_actions
        ]
        raw_setup = data.get("setup_actions") or []
        setup_actions = [
            FunctionalAction.from_dict(a) if isinstance(a, dict) else a
            for a in raw_setup
        ]
        raw_cleanup = data.get("cleanup_actions") or []
        cleanup_actions = [
            FunctionalAction.from_dict(a) if isinstance(a, dict) else a
            for a in raw_cleanup
        ]
        raw_ar = data.get("assertion_results") or []
        assertion_results = [
            AssertionResult.from_dict(ar) if isinstance(ar, dict) else ar
            for ar in raw_ar
        ]
        raw_sr = data.get("step_results") or []
        step_results = [
            StepResult.from_dict(sr) if isinstance(sr, dict) else sr
            for sr in raw_sr
        ]
        raw_ev = data.get("evidence") or []
        evidence = [
            Evidence.from_dict(e) if isinstance(e, dict) else e
            for e in raw_ev
        ]
        raw_dp = data.get("discovered_pages") or []
        discovered_pages = [
            p if isinstance(p, PageSnapshot) else PageSnapshot(
                url=p.get("url", ""),
                title=p.get("title", ""),
                status=p.get("status"),
                interactive_elements=list(p.get("interactive_elements") or []),
            )
            for p in raw_dp
            if isinstance(p, (PageSnapshot, dict))
        ]
        return cls(
            id=str(data.get("id", "")),
            title=str(data.get("title", "")),
            category=str(data.get("category", "functional")),
            priority=str(data.get("priority", "medium")),
            steps=list(data.get("steps") or []),
            expected=str(data.get("expected", "")),
            destructive=bool(data.get("destructive", False)),
            status=str(data.get("status", "pending")),
            actual=str(data.get("actual", "")),
            evidence=evidence,
            description=str(data.get("description", "")),
            preconditions=list(data.get("preconditions") or []),
            actions=actions,
            assertion_results=assertion_results,
            step_results=step_results,
            start_time=data.get("start_time"),
            duration_ms=float(data.get("duration_ms", 0.0) or 0.0),
            page_url=str(data.get("page_url", "")),
            failure_reason=str(data.get("failure_reason", "")),
            console_errors=list(data.get("console_errors") or []),
            network_errors=list(data.get("network_errors") or []),
            linked_finding_id=data.get("linked_finding_id"),
            provenance=str(data.get("provenance", "predefined")),
            setup_actions=setup_actions,
            cleanup_actions=cleanup_actions,
            cleanup_error=str(data.get("cleanup_error", "")),
            failure_diagnosis=str(data.get("failure_diagnosis", "")),
            rationale=str(data.get("rationale", "")),
            source_observation=str(data.get("source_observation", "")),
            discovered_pages=discovered_pages,
        )


@dataclass(slots=True)
class Evidence:
    kind: str
    path: str | None = None
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "path": self.path,
            "detail": self.detail,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Evidence":
        return cls(
            kind=str(data.get("kind", "")),
            path=data.get("path"),
            detail=str(data.get("detail", "")),
        )


def compute_test_signature(test_case: Any) -> str:
    """Generate a deterministic signature string representing the test's action sequence or identity."""
    if isinstance(test_case, dict):
        actions = test_case.get("actions") or []
        cat = str(test_case.get("category", "")).strip().lower()
        t_id = str(test_case.get("id", "")).strip()
    else:
        actions = getattr(test_case, "actions", []) or []
        cat = str(getattr(test_case, "category", "")).strip().lower()
        t_id = str(getattr(test_case, "id", "")).strip()

    if actions:
        items: list[str] = []
        for a in actions:
            if isinstance(a, dict):
                act = str(a.get("action", "")).strip().lower()
                sel = str(a.get("selector", "")).strip().lower()
                val = str(a.get("expected", "") or a.get("value", "")).strip().lower()
            else:
                act = str(getattr(a, "action", "")).strip().lower()
                sel = str(getattr(a, "selector", "")).strip().lower()
                val = str(getattr(a, "expected", "") or getattr(a, "value", "")).strip().lower()
            sel = re.sub(r"\s+", " ", sel)
            val = re.sub(r"\s+", " ", val)
            items.append(f"{act}:{sel}:{val}")
        return f"{cat}::" + "|".join(items)
    return f"{cat}::{t_id}"


@dataclass(slots=True)
class TestExecutionAttempt:
    __test__ = False
    attempt_id: str
    run_id: str
    test_id: str
    application_name: str = ""
    test_signature: str = ""
    iteration: int = 1
    attempt_number: int = 1
    status: str = "passed"
    started_at: str | None = None
    completed_at: str | None = None
    duration_ms: float = 0.0
    step_results: list[StepResult] = field(default_factory=list)
    assertion_results: list[AssertionResult] = field(default_factory=list)
    failure_reason: str = ""
    failure_diagnosis: str = ""
    console_errors: list[str] = field(default_factory=list)
    network_errors: list[str] = field(default_factory=list)
    evidence_paths: list[str] = field(default_factory=list)
    provenance: str = "predefined"
    created_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "attempt_id": self.attempt_id,
            "run_id": self.run_id,
            "test_id": self.test_id,
            "application_name": self.application_name,
            "test_signature": self.test_signature,
            "iteration": self.iteration,
            "attempt_number": self.attempt_number,
            "status": self.status,
            "started_at": self.started_at,
            "completed_at": self.completed_at,
            "duration_ms": self.duration_ms,
            "step_results": [sr.to_dict() if hasattr(sr, "to_dict") else sr for sr in self.step_results],
            "assertion_results": [ar.to_dict() if hasattr(ar, "to_dict") else ar for ar in self.assertion_results],
            "failure_reason": self.failure_reason,
            "failure_diagnosis": self.failure_diagnosis,
            "console_errors": list(self.console_errors),
            "network_errors": list(self.network_errors),
            "evidence_paths": list(self.evidence_paths),
            "provenance": self.provenance,
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TestExecutionAttempt":
        raw_sr = data.get("step_results") or []
        step_results = [
            StepResult.from_dict(item) if isinstance(item, dict) else item
            for item in raw_sr
        ]
        raw_ar = data.get("assertion_results") or []
        assertion_results = [
            AssertionResult.from_dict(item) if isinstance(item, dict) else item
            for item in raw_ar
        ]
        return cls(
            attempt_id=str(data.get("attempt_id", "")),
            run_id=str(data.get("run_id", "")),
            test_id=str(data.get("test_id", "")),
            application_name=str(data.get("application_name", "")),
            test_signature=str(data.get("test_signature", "")),
            iteration=int(data.get("iteration", 1)),
            attempt_number=int(data.get("attempt_number", 1)),
            status=str(data.get("status", "passed")),
            started_at=data.get("started_at"),
            completed_at=data.get("completed_at"),
            duration_ms=float(data.get("duration_ms", 0.0) or 0.0),
            step_results=step_results,
            assertion_results=assertion_results,
            failure_reason=str(data.get("failure_reason", "")),
            failure_diagnosis=str(data.get("failure_diagnosis", "")),
            console_errors=list(data.get("console_errors") or []),
            network_errors=list(data.get("network_errors") or []),
            evidence_paths=list(data.get("evidence_paths") or []),
            provenance=str(data.get("provenance", "predefined")),
            created_at=data.get("created_at"),
        )

    @classmethod
    def from_test_case(
        cls,
        test_case: TestCase,
        run_id: str,
        application_name: str = "",
        iteration: int = 1,
        attempt_number: int = 1,
        attempt_id: str | None = None,
        test_signature: str | None = None,
        completed_at: str | None = None,
    ) -> "TestExecutionAttempt":
        sig = test_signature if test_signature is not None else compute_test_signature(test_case)
        att_id = attempt_id or f"att-{run_id}-{test_case.id}-{iteration}-{attempt_number}-{uuid4().hex[:6]}"
        ev_paths = [e.path for e in getattr(test_case, "evidence", []) if getattr(e, "path", None)]
        return cls(
            attempt_id=att_id,
            run_id=run_id,
            test_id=test_case.id,
            application_name=application_name,
            test_signature=sig,
            iteration=iteration,
            attempt_number=attempt_number,
            status=getattr(test_case, "status", "passed"),
            started_at=getattr(test_case, "start_time", None),
            completed_at=completed_at,
            duration_ms=float(getattr(test_case, "duration_ms", 0.0) or 0.0),
            step_results=list(getattr(test_case, "step_results", []) or []),
            assertion_results=list(getattr(test_case, "assertion_results", []) or []),
            failure_reason=getattr(test_case, "failure_reason", "") or "",
            failure_diagnosis=getattr(test_case, "failure_diagnosis", "") or "",
            console_errors=list(getattr(test_case, "console_errors", []) or []),
            network_errors=list(getattr(test_case, "network_errors", []) or []),
            evidence_paths=ev_paths,
            provenance=getattr(test_case, "provenance", "predefined") or "predefined",
        )


@dataclass(slots=True)
class PrioritizationScore:
    test_id: str
    run_id: str
    test_signature: str = ""
    iteration: int = 1
    total_score: float = 0.0
    risk_score: float = 0.0
    novelty_score: float = 0.0
    uncertainty_score: float = 0.0
    expected_coverage_gain: float = 0.0
    execution_cost_penalty: float = 0.0
    prerequisite_satisfaction: float = 1.0
    explanation: str = ""
    created_at: str | None = None
    id: str = ""

    def __post_init__(self) -> None:
        if not self.id:
            self.id = f"prio-{self.run_id}-{self.test_id}-{self.iteration}-{uuid4().hex[:6]}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "test_id": self.test_id,
            "run_id": self.run_id,
            "test_signature": self.test_signature,
            "iteration": self.iteration,
            "total_score": self.total_score,
            "risk_score": self.risk_score,
            "novelty_score": self.novelty_score,
            "uncertainty_score": self.uncertainty_score,
            "expected_coverage_gain": self.expected_coverage_gain,
            "execution_cost_penalty": self.execution_cost_penalty,
            "prerequisite_satisfaction": self.prerequisite_satisfaction,
            "explanation": self.explanation,
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PrioritizationScore":
        return cls(
            id=str(data.get("id", "")),
            test_id=str(data.get("test_id", "")),
            run_id=str(data.get("run_id", "")),
            test_signature=str(data.get("test_signature", "")),
            iteration=int(data.get("iteration", 1)),
            total_score=float(data.get("total_score", 0.0) or 0.0),
            risk_score=float(data.get("risk_score", 0.0) or 0.0),
            novelty_score=float(data.get("novelty_score", 0.0) or 0.0),
            uncertainty_score=float(data.get("uncertainty_score", 0.0) or 0.0),
            expected_coverage_gain=float(data.get("expected_coverage_gain", 0.0) or 0.0),
            execution_cost_penalty=float(data.get("execution_cost_penalty", 0.0) or 0.0),
            prerequisite_satisfaction=float(data.get("prerequisite_satisfaction", 1.0) or 1.0),
            explanation=str(data.get("explanation", "")),
            created_at=data.get("created_at"),
        )


@dataclass(slots=True)
class PageSnapshot:
    url: str
    title: str = ""
    status: int | None = None
    links: list[str] = field(default_factory=list)
    forms: int = 0
    buttons: int = 0
    inputs: list[dict[str, str]] = field(default_factory=list)
    images: list[dict[str, str]] = field(default_factory=list)
    headings: list[str] = field(default_factory=list)
    has_main_landmark: bool = False
    language: str = ""
    metrics: dict[str, float] = field(default_factory=dict)
    screenshot: str | None = None
    headers: dict[str, str] = field(default_factory=dict)
    browser: str = "chromium"
    api_urls: list[str] = field(default_factory=list)
    console_errors: list[str] = field(default_factory=list)
    failed_requests: list[str] = field(default_factory=list)
    accessibility_violations: list[dict[str, str]] = field(default_factory=list)
    video_path: str | None = None
    har_path: str | None = None
    # New fields
    dark_screenshot: str | None = None
    nav_links: list[str] = field(default_factory=list)
    overlaps: list[dict] = field(default_factory=list)
    file_inputs: list[dict[str, str]] = field(default_factory=list)
    forms_detail: list[dict] = field(default_factory=list)
    # Evidence screenshots: highlighted a11y issues and post-interaction captures
    accessibility_screenshot: str | None = None
    interaction_screenshots: list[str] = field(default_factory=list)
    healing_events: list[dict[str, object]] = field(default_factory=list)
    # Action history: list of concise action records performed on this page
    action_history: list[dict[str, object]] = field(default_factory=list)
    # New fields for telemetry
    decision_events: list[dict[str, object]] = field(default_factory=list)
    exploration_state: dict[str, Any] = field(default_factory=dict)
    interactive_elements: list[dict[str, Any]] = field(default_factory=list)


@dataclass(slots=True)
class Finding:
    id: str
    title: str
    severity: Severity
    priority: str
    module: str
    steps_to_reproduce: list[str]
    expected: str
    actual: str
    suggested_root_cause: str
    suggested_fix: str
    evidence: list[Evidence] = field(default_factory=list)
    is_bug: bool = True
    confidence: float = 0.0
    category: str = ""
    classification: str = ""
    reason: str = ""


@dataclass(slots=True)
class InteractionNode:
    id: str
    url: str
    title: str = ""
    discovered: bool = True
    visited: bool = False
    interactive_elements: list[dict[str, Any]] = field(default_factory=list)
    evidence_sources: list[str] = field(default_factory=list)


@dataclass(slots=True)
class InteractionEdge:
    id: str
    source: str
    target: str
    trigger_action: str = "navigate"
    trigger_element: str = ""
    trigger_label: str = ""
    status: str = "observed"  # observed, attempted, verified, failed, blocked
    evidence: str = ""


@dataclass(slots=True)
class CoverageGap:
    id: str
    category: str
    target: str
    priority: str
    score: float
    reasons: list[str] = field(default_factory=list)
    source_observation: str = ""


@dataclass(slots=True)
class CoverageReport:
    discovered_pages: list[str] = field(default_factory=list)
    visited_pages: list[str] = field(default_factory=list)
    page_coverage_pct: float = 0.0
    observed_interactive_elements: int = 0
    exercised_interactive_elements: int = 0
    element_coverage_pct: float = 0.0
    discovered_transitions: int = 0
    attempted_transitions: int = 0
    verified_transitions: int = 0
    failed_transitions: int = 0
    blocked_transitions: int = 0
    untested_transitions: int = 0
    transition_coverage_pct: float = 0.0
    assertions_executed: int = 0
    assertions_passed: int = 0
    assertions_failed: int = 0
    assertions_skipped: int = 0
    assertions_blocked: int = 0
    infrastructure_errors: int = 0
    assertion_pass_rate_pct: float = 0.0
    interaction_nodes: list[dict[str, Any]] = field(default_factory=list)
    interaction_edges: list[dict[str, Any]] = field(default_factory=list)
    gaps: list[dict[str, Any]] = field(default_factory=list)
    recommended_tests: list[dict[str, Any]] = field(default_factory=list)
    incremental_gains: list[dict[str, Any]] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class RunResult:
    request: RunRequest
    run_id: str = field(default_factory=lambda: uuid4().hex[:12])
    status: str = "queued"
    pages: list[PageSnapshot] = field(default_factory=list)
    test_cases: list[TestCase] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    metrics: dict[str, float] = field(default_factory=dict)
    regression: dict[str, str] = field(default_factory=dict)
    flow_graph: list[list[str]] = field(default_factory=list)
    healing_events: list[dict[str, object]] = field(default_factory=list)
    decision_events: list[dict[str, object]] = field(default_factory=list)
    ai_metadata: dict[str, Any] = field(default_factory=dict)
    output_dir: str = ""
    accessibility_score: float | None = 0.0
    risk_assessment: dict[str, Any] = field(default_factory=dict)
    coverage: dict[str, Any] = field(default_factory=dict)
    execution_attempts: list[TestExecutionAttempt] = field(default_factory=list)
    adaptive_telemetry: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        orig_user = getattr(getattr(self.request, "credentials", None), "username", "")
        orig_pass = getattr(getattr(self.request, "credentials", None), "password", "")
        req_creds = payload.get("request", {}).get("credentials")
        if isinstance(req_creds, dict):
            req_creds["username"] = "[REDACTED]"
            req_creds["password"] = "[REDACTED]"
        # Redact credentials from test cases actions
        for tc in payload.get("test_cases", []):
            for act in tc.get("actions", []):
                val = str(act.get("value", ""))
                sel = str(act.get("selector", "")).lower()
                if orig_pass and orig_pass in val:
                    act["value"] = "[REDACTED]"
                if orig_user and orig_user in val:
                    act["value"] = "[REDACTED]"
                if "password" in sel:
                    act["value"] = "[REDACTED]"
        # Attach AI metadata without keys
        try:
            ai_meta = getattr(self, 'ai_metadata', None)
            if ai_meta:
                payload['ai_metadata'] = {k: v for k, v in ai_meta.items() if k != 'api_key'}
        except Exception:
            pass
        # Deep-redact sensitive keys, tokens, and cookie values
        payload = redact_dict(payload)
        return payload

    @property
    def artifact_dir(self) -> Path:
        return Path(self.output_dir) / self.run_id
