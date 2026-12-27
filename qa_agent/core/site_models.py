"""Structured models for domain-agnostic website understanding.

These dataclasses describe *observations* of a live website and the test scenarios derived
from them. They contain no site-specific knowledge: every value originates from a rendered
page, a network event, or an execution record.

They are persisted inside the existing ``ai_metadata`` / ``adaptive_telemetry`` JSON columns,
so no database schema change is required.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any

from qa_agent.core.models import SynthesizedWorkflow


class PageType(str, Enum):
    """Generic page purposes. Non-exhaustive by design; ``UNKNOWN`` is a valid answer."""

    LANDING = "landing"
    LOGIN = "login"
    REGISTRATION = "registration"
    DASHBOARD = "dashboard"
    FORM = "form"
    LISTING = "listing"
    DETAIL = "detail"
    PRODUCT = "product"
    PROFILE = "profile"
    SETTINGS = "settings"
    SEARCH = "search"
    DATA_MANAGEMENT = "data_management"
    ARTICLE = "article"
    CONTACT = "contact"
    HELP = "help"
    PRICING = "pricing"
    CART = "cart"
    CHECKOUT = "checkout"
    ERROR = "error"
    UNKNOWN = "unknown"


class ScenarioPolarity(str, Enum):
    POSITIVE = "positive"
    NEGATIVE = "negative"


class ScenarioOutcome(str, Enum):
    PASSED = "passed"
    FAILED = "failed"
    BLOCKED = "blocked"
    INCONCLUSIVE = "inconclusive"
    NOT_RUN = "not_run"


class IssueClass(str, Enum):
    """Mutually exclusive verdicts for anything that did not go as expected."""

    CONFIRMED_DEFECT = "confirmed_defect"
    SUSPECTED_DEFECT = "suspected_defect"
    TEST_EXECUTION_FAILURE = "test_execution_failure"
    ENVIRONMENT_ISSUE = "environment_issue"
    POLICY_LIMITATION = "policy_limitation"
    UNSUPPORTED = "unsupported"
    INCONCLUSIVE = "inconclusive"


class DefectCategory(str, Enum):
    FUNCTIONAL = "functional"
    NAVIGATION = "navigation"
    FORM_VALIDATION = "form_validation"
    BROKEN_LINK = "broken_link"
    UI_RENDERING = "ui_rendering"
    JAVASCRIPT_ERROR = "javascript_error"
    CONSOLE_ERROR = "console_error"
    NETWORK_FAILURE = "network_failure"
    UNEXPECTED_STATE = "unexpected_state"
    ACCESSIBILITY = "accessibility"


@dataclass(slots=True)
class LocatorCandidate:
    """One way of addressing an element, with the reason it is trusted."""

    strategy: str  # role, test_id, label, placeholder, text, id, name, css, xpath
    selector: str  # any selector string accepted by Playwright's ``page.locator``
    unique: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class ElementDescriptor:
    """What an element *is* and how it relates to the page, independent of any one selector."""

    element_id: str
    tag: str = ""
    input_type: str = ""
    role: str = ""
    name: str = ""
    name_source: str = ""
    text: str = ""
    label: str = ""
    placeholder: str = ""
    title: str = ""
    dom_id: str = ""
    name_attr: str = ""
    test_id: str = ""
    href: str = ""
    opens_new_tab: bool = False
    download: bool = False
    required: bool = False
    disabled: bool = False
    readonly: bool = False
    checked: bool | None = None
    expanded: bool | None = None
    selected: bool | None = None
    pressed: bool | None = None
    current: bool = False
    haspopup: str = ""
    controls: str = ""
    autocomplete: str = ""
    pattern: str = ""
    minimum: str = ""
    maximum: str = ""
    min_length: int = -1
    max_length: int = -1
    options: list[dict[str, str]] = field(default_factory=list)
    visible: bool = True
    occluded: bool = False
    in_shadow: bool = False
    semantic: bool = True
    bbox: list[float] = field(default_factory=list)
    landmark: str = ""
    section: str = ""
    form_index: int = -1
    dialog_index: int = -1
    list_index: int = -1
    table_index: int = -1
    purpose: str = ""
    risk: str = "safe"
    revealed_by: str = ""
    frame: str = ""  # selector of the frame the element lives in; empty for the page itself
    locators: list[LocatorCandidate] = field(default_factory=list)

    @property
    def primary_selector(self) -> str:
        return self.locators[0].selector if self.locators else ""

    @property
    def display_name(self) -> str:
        return self.name or self.label or self.placeholder or self.text or self.name_attr or self.dom_id or f"<{self.tag}>"

    def to_dict(self, compact: bool = False) -> dict[str, Any]:
        data = asdict(self)
        if compact:
            data = {
                k: v for k, v in data.items()
                if v not in ("", None, [], False, -1) or k in ("element_id", "visible")
            }
            data["options"] = [o.get("label", "") for o in self.options[:6]] if self.options else []
            if not data["options"]:
                data.pop("options")
        return data


@dataclass(slots=True)
class FormModel:
    index: int
    name: str = ""
    purpose: str = "generic"
    method: str = ""
    method_declared: bool = False
    action: str = ""
    novalidate: bool = False
    is_native_form: bool = True
    selector: str = ""
    field_ids: list[str] = field(default_factory=list)
    submit_id: str = ""
    required_field_ids: list[str] = field(default_factory=list)
    natively_valid_when_empty: bool = True
    revealed_by: str = ""
    frame: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class DialogModel:
    index: int
    selector: str = ""
    title: str = ""
    modal: bool = False
    viewport_ratio: float = 0.0
    controls: list[dict[str, str]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class CollectionModel:
    """A repeated structure: table rows, cards, list items."""

    index: int
    kind: str  # table, list, grid
    selector: str = ""
    item_selector: str = ""
    count: int = 0
    headers: list[str] = field(default_factory=list)
    sortable_ids: list[str] = field(default_factory=list)
    sample_texts: list[str] = field(default_factory=list)
    top: float = 0.0  # distance from the start of the page, to tell which list belongs to a search box

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class PageClassification:
    page_type: str = PageType.UNKNOWN.value
    confidence: float = 0.0
    scores: dict[str, float] = field(default_factory=dict)
    evidence: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class PageUnderstanding:
    url: str
    title: str = ""
    http_status: int | None = None
    language: str = ""
    route_template: str = ""
    signature: str = ""
    depth: int = 0
    reached_via: str = ""
    classification: PageClassification = field(default_factory=PageClassification)
    headings: list[dict[str, Any]] = field(default_factory=list)
    landmarks: list[str] = field(default_factory=list)
    elements: list[ElementDescriptor] = field(default_factory=list)
    forms: list[FormModel] = field(default_factory=list)
    dialogs: list[DialogModel] = field(default_factory=list)
    collections: list[CollectionModel] = field(default_factory=list)
    alerts: list[dict[str, str]] = field(default_factory=list)
    images: list[dict[str, Any]] = field(default_factory=list)
    frames: list[dict[str, Any]] = field(default_factory=list)
    loading: bool = False
    settled: bool = True
    frameworks: list[str] = field(default_factory=list)
    accessibility_issues: list[dict[str, Any]] = field(default_factory=list)
    rendering_issues: list[dict[str, Any]] = field(default_factory=list)
    behaviours: list[dict[str, Any]] = field(default_factory=list)
    # Steps of forms that continue in place: {id, control, values: {field id: value}, previous}. What a
    # step makes visible carries the step's id in ``revealed_by``.
    form_steps: list[dict[str, Any]] = field(default_factory=list)
    infinite_scroll: bool = False
    text_sample: str = ""
    screenshot: str = ""
    load_ms: float = 0.0
    truncated: bool = False
    requires_auth: bool = False

    def element(self, element_id: str) -> ElementDescriptor | None:
        return next((e for e in self.elements if e.element_id == element_id), None)

    def form_step(self, step_id: str) -> dict[str, Any] | None:
        return next((s for s in self.form_steps if s["id"] == step_id), None)

    def visible_elements(self) -> list[ElementDescriptor]:
        return [e for e in self.elements if e.visible]

    def to_dict(self, max_elements: int = 80) -> dict[str, Any]:
        data = {
            f: getattr(self, f)
            for f in (
                "url", "title", "http_status", "language", "route_template", "signature", "depth",
                "reached_via", "headings", "landmarks", "alerts", "images", "frames", "loading",
                "settled", "frameworks", "accessibility_issues", "rendering_issues", "behaviours",
                "infinite_scroll", "screenshot", "load_ms", "truncated", "requires_auth",
            )
        }
        data["classification"] = self.classification.to_dict()
        data["element_count"] = len(self.elements)
        data["visible_element_count"] = len(self.visible_elements())
        data["elements"] = [e.to_dict(compact=True) for e in self.elements[:max_elements]]
        data["forms"] = [f.to_dict() for f in self.forms]
        data["dialogs"] = [d.to_dict() for d in self.dialogs]
        data["collections"] = [c.to_dict() for c in self.collections]
        return data


@dataclass(slots=True)
class LinkCheck:
    url: str
    status: int = 0
    ok: bool = True
    error: str = ""
    source_url: str = ""
    link_text: str = ""
    attempts: int = 1
    checked: bool = True

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class RuntimeEvent:
    """A timestamped browser observation, kept with enough context to attribute it."""

    kind: str  # http_error, request_failed, console_error, page_error, policy_block, js_dialog
    message: str
    url: str = ""
    page_url: str = ""
    method: str = ""
    status: int = 0
    resource_type: str = ""
    first_party: bool = True
    policy_related: bool = False
    timestamp: str = ""
    sequence: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class SiteModel:
    base_url: str
    pages: list[PageUnderstanding] = field(default_factory=list)
    navigation_graph: list[list[str]] = field(default_factory=list)
    link_checks: list[LinkCheck] = field(default_factory=list)
    frameworks: list[str] = field(default_factory=list)
    is_spa: bool = False
    capabilities: dict[str, dict[str, Any]] = field(default_factory=dict)
    not_explored: list[dict[str, str]] = field(default_factory=list)
    stop_reason: str = ""
    duration_ms: float = 0.0
    analyses_reused: int = 0
    dismissed_overlays: list[dict[str, str]] = field(default_factory=list)

    def page(self, url: str) -> PageUnderstanding | None:
        return next((p for p in self.pages if p.url == url), None)

    def to_dict(self) -> dict[str, Any]:
        return {
            "base_url": self.base_url,
            "pages": [p.to_dict() for p in self.pages],
            "navigation_graph": self.navigation_graph,
            "link_checks": [c.to_dict() for c in self.link_checks],
            "frameworks": self.frameworks,
            "is_spa": self.is_spa,
            "capabilities": self.capabilities,
            "not_explored": self.not_explored,
            "stop_reason": self.stop_reason,
            "duration_ms": self.duration_ms,
            "analyses_reused": self.analyses_reused,
            "dismissed_overlays": self.dismissed_overlays,
            "totals": {
                "pages": len(self.pages),
                "elements": sum(len(p.elements) for p in self.pages),
                "forms": sum(len(p.forms) for p in self.pages),
                "links_checked": sum(1 for c in self.link_checks if c.checked),
            },
        }


@dataclass(slots=True)
class ScenarioRisk:
    level: str = "low"  # low, medium, high
    side_effect: str = "none"
    requires_mutation_authorization: bool = False
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class TestScenario:
    """A test derived from functionality that was actually observed on the site."""

    __test__ = False
    scenario_id: str
    name: str
    objective: str
    category: str
    polarity: str = ScenarioPolarity.POSITIVE.value
    page_url: str = ""
    page_type: str = PageType.UNKNOWN.value
    preconditions: list[str] = field(default_factory=list)
    required_state: dict[str, Any] = field(default_factory=dict)
    steps: list[str] = field(default_factory=list)
    expected_results: list[str] = field(default_factory=list)
    validation_criteria: list[str] = field(default_factory=list)
    risk: ScenarioRisk = field(default_factory=ScenarioRisk)
    priority: int = 50
    # How strongly the site itself promises the expected result: strong expectations come from
    # explicit contracts (href, required, aria-*); weak ones are only reasonable assumptions.
    expectation_strength: str = "strong"
    source_element_ids: list[str] = field(default_factory=list)
    source_evidence: str = ""
    blocked_reason: str = ""
    workflow: SynthesizedWorkflow | None = None
    # Filled during execution
    outcome: str = ScenarioOutcome.NOT_RUN.value
    outcome_reason: str = ""
    execution_id: str = ""
    duration_ms: float = 0.0
    recovery_attempts: list[dict[str, Any]] = field(default_factory=list)
    recovered: bool = False
    step_results: list[dict[str, Any]] = field(default_factory=list)
    screenshot: str = ""
    issue_class: str = ""
    reproduced: bool | None = None
    defect_ids: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        data = {
            f: getattr(self, f)
            for f in self.__dataclass_fields__
            if f not in ("workflow", "risk")
        }
        data["risk"] = self.risk.to_dict()
        data["workflow_id"] = self.workflow.workflow_id if self.workflow else ""
        data["step_count"] = len(self.workflow.steps) if self.workflow else 0
        data["workflow_steps"] = [
            {
                "step_id": s.step_id, "name": s.name, "type": s.step_type, "action": s.action.action if s.action else "", "depends_on": list(s.prerequisites), "alternatives": list(s.alternative_step_ids),
                "expects": [c.condition_type for c in s.expected_postconditions],
            }
            for s in (self.workflow.steps.values() if self.workflow else ())
        ]
        return data


@dataclass(slots=True)
class RecoveryAnalysis:
    """Answers to the questions that must be settled before any recovery is attempted."""

    what_failed: str = ""
    why: str = ""
    failure_kind: str = "unknown"
    page_state: dict[str, Any] = field(default_factory=dict)
    application_changed: bool = False
    change_summary: str = ""
    element_available: bool | None = None
    element_state: str = "unknown"  # absent, hidden, disabled, obscured, ready, unknown
    safe_to_retry: bool = False
    retry_reason: str = ""
    objective_already_met: bool = False
    equivalent_elements: list[dict[str, Any]] = field(default_factory=list)
    equivalent_routes: list[dict[str, Any]] = field(default_factory=list)
    dom_observations: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class DefectRecord:
    """A site problem with the evidence that supports the verdict."""

    defect_id: str
    title: str
    description: str
    category: str
    severity: str
    classification: str
    url: str
    steps_to_reproduce: list[str] = field(default_factory=list)
    expected: str = ""
    actual: str = ""
    evidence: list[dict[str, str]] = field(default_factory=list)
    screenshot: str = ""
    timestamp: str = ""
    observations: int = 1
    confidence: float = 0.0
    reason: str = ""
    scenario_id: str = ""
    affected_urls: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
