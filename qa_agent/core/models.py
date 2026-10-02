from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any
from uuid import uuid4

from qa_agent.core.target_url import validate_target_url


class Severity(str, Enum):
    CRITICAL = "Critical"
    HIGH = "High"
    MEDIUM = "Medium"
    LOW = "Low"
    INFORMATIONAL = "Informational"


@dataclass(slots=True)
class Credentials:
    username: str = ""
    password: str = ""
    username_selector: str = (
        'input[type="email"], input[name="username"], input[name="email"], '
        'input[autocomplete="username"]'
    )
    password_selector: str = 'input[type="password"]'
    submit_selector: str = 'button[type="submit"], input[type="submit"]'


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

    def __post_init__(self) -> None:
        self.url = validate_target_url(self.url, source="RunRequest.url")

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RunRequest":
        payload = dict(data)
        credentials = payload.get("credentials", {})
        if isinstance(credentials, dict):
            cred_fields = {"username", "password", "username_selector", "password_selector", "submit_selector"}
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
        # Filter unknown keys so old JSON payloads stay compatible with new fields
        known: set[str] = set(cls.__dataclass_fields__.keys())
        payload = {k: v for k, v in payload.items() if k in known}
        return cls(**payload)


@dataclass(slots=True)
class TestCase:
    id: str
    title: str
    category: str
    priority: str
    steps: list[str]
    expected: str
    destructive: bool = False


@dataclass(slots=True)
class Evidence:
    kind: str
    path: str | None = None
    detail: str = ""


@dataclass(slots=True)
class PageSnapshot:
    url: str
    title: str
    status: int | None
    links: list[str]
    forms: int
    buttons: int
    inputs: list[dict[str, str]]
    images: list[dict[str, str]]
    headings: list[str]
    has_main_landmark: bool
    language: str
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

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["request"]["credentials"]["username"] = "[REDACTED]"
        payload["request"]["credentials"]["password"] = "[REDACTED]"
        # Attach AI metadata without keys
        try:
            ai_meta = getattr(self, 'ai_metadata', None)
            if ai_meta:
                payload['ai_metadata'] = {k: v for k, v in ai_meta.items() if k != 'api_key'}
        except Exception:
            pass
        return payload

    @property
    def artifact_dir(self) -> Path:
        return Path(self.output_dir) / self.run_id
