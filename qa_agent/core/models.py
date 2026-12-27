from __future__ import annotations

from dataclasses import asdict, dataclass, field, is_dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
import math
from pathlib import Path
import re
import threading
from typing import Any
from uuid import uuid4

from qa_agent.core.redaction import REDACTED, Secrets, confidential_headers, redact_dict, redact_text, without_path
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


class CapabilityType(str, Enum):
    NAVIGATION_MENU = "navigation_menu"
    INTERNAL_LINKS = "internal_links"
    EXTERNAL_LINKS = "external_links"
    CONTENT_SECTIONS = "content_sections"
    MEDIA_GALLERY = "media_gallery"
    INPUT_FORMS = "input_forms"
    SEARCH_ENGINE = "search_engine"
    AUTHENTICATION = "authentication"
    DASHBOARD_PANELS = "dashboard_panels"
    DATA_TABLES = "data_tables"
    INTERACTIVE_WIDGETS = "interactive_widgets"
    SHOPPING_CART = "shopping_cart"
    CHECKOUT_FLOW = "checkout_flow"


ALL_CAPABILITY_TYPES: list[str] = [c.value for c in CapabilityType]


@dataclass(slots=True)
class DiscoveredCapability:
    capability_type: str
    confidence: float = 0.0
    evidence_sources: list[str] = field(default_factory=list)
    discovered_at_url: str = ""
    attributes: dict[str, Any] = field(default_factory=dict)
    requires_auth: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "capability_type": str(self.capability_type if not isinstance(self.capability_type, Enum) else self.capability_type.value),
            "confidence": float(self.confidence),
            "evidence_sources": list(self.evidence_sources),
            "discovered_at_url": str(self.discovered_at_url),
            "attributes": dict(self.attributes),
            "requires_auth": bool(self.requires_auth),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> DiscoveredCapability:
        if not isinstance(data, dict):
            return cls(capability_type="unknown", confidence=0.0)
        return cls(
            capability_type=str(data.get("capability_type", "unknown")),
            confidence=float(data.get("confidence", 0.0) or 0.0),
            evidence_sources=list(data.get("evidence_sources") or []),
            discovered_at_url=str(data.get("discovered_at_url", "")),
            attributes=dict(data.get("attributes") or {}),
            requires_auth=bool(data.get("requires_auth", False)),
        )


@dataclass(slots=True)
class ApplicationCapabilityProfile:
    primary_category: str = "generic_web"
    category_confidences: dict[str, float] = field(default_factory=dict)
    capabilities: dict[str, DiscoveredCapability] = field(default_factory=dict)
    is_spa: bool = False
    spa_confidence: float = 0.0
    spa_indicators: list[str] = field(default_factory=list)
    base_url: str = ""
    discovered_routes: list[str] = field(default_factory=list)
    total_interactive_elements: int = 0
    read_only_suitable: bool = True
    unknown_capabilities: list[str] = field(default_factory=lambda: list(ALL_CAPABILITY_TYPES))

    def get_capability(self, cap_type: CapabilityType | str) -> DiscoveredCapability | None:
        key = cap_type.value if isinstance(cap_type, Enum) else str(cap_type)
        return self.capabilities.get(key)

    def has_capability(self, cap_type: CapabilityType | str, min_confidence: float = 0.60) -> bool:
        cap = self.get_capability(cap_type)
        return cap is not None and cap.confidence >= min_confidence

    def is_unknown(self, cap_type: CapabilityType | str) -> bool:
        key = cap_type.value if isinstance(cap_type, Enum) else str(cap_type)
        return key in self.unknown_capabilities and key not in self.capabilities

    def update_capability(self, capability: DiscoveredCapability) -> None:
        key = capability.capability_type if not isinstance(capability.capability_type, Enum) else capability.capability_type.value
        if key in self.unknown_capabilities:
            self.unknown_capabilities = [c for c in self.unknown_capabilities if c != key]
        if key in self.capabilities:
            existing = self.capabilities[key]
            combined_evidence = list(dict.fromkeys(existing.evidence_sources + capability.evidence_sources))
            boost = 0.05 if (capability.confidence > 0.5 and existing.confidence > 0.5) else 0.0
            new_conf = min(1.0, max(existing.confidence, capability.confidence) + boost)
            merged_attr = dict(existing.attributes)
            merged_attr.update(capability.attributes)
            self.capabilities[key] = DiscoveredCapability(
                capability_type=key,
                confidence=round(new_conf, 3),
                evidence_sources=combined_evidence,
                discovered_at_url=existing.discovered_at_url or capability.discovered_at_url,
                attributes=merged_attr,
                requires_auth=existing.requires_auth or capability.requires_auth,
            )
        else:
            self.capabilities[key] = capability

    def to_dict(self) -> dict[str, Any]:
        return {
            "primary_category": self.primary_category,
            "category_confidences": dict(self.category_confidences),
            "capabilities": {k: v.to_dict() for k, v in self.capabilities.items()},
            "is_spa": self.is_spa,
            "spa_confidence": self.spa_confidence,
            "spa_indicators": list(self.spa_indicators),
            "base_url": self.base_url,
            "discovered_routes": list(self.discovered_routes),
            "total_interactive_elements": self.total_interactive_elements,
            "read_only_suitable": self.read_only_suitable,
            "unknown_capabilities": list(self.unknown_capabilities),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ApplicationCapabilityProfile:
        if not isinstance(data, dict):
            return cls()
        raw_caps = data.get("capabilities") or {}
        caps = {
            k: DiscoveredCapability.from_dict(v) if isinstance(v, dict) else v
            for k, v in raw_caps.items()
        }
        unknown = data.get("unknown_capabilities")
        if unknown is None:
            unknown = [c for c in ALL_CAPABILITY_TYPES if c not in caps]
        return cls(
            primary_category=str(data.get("primary_category", "generic_web")),
            category_confidences={str(k): float(v) for k, v in (data.get("category_confidences") or {}).items()},
            capabilities=caps,
            is_spa=bool(data.get("is_spa", False)),
            spa_confidence=float(data.get("spa_confidence", 0.0) or 0.0),
            spa_indicators=list(data.get("spa_indicators") or []),
            base_url=str(data.get("base_url", "")),
            discovered_routes=list(data.get("discovered_routes") or []),
            total_interactive_elements=int(data.get("total_interactive_elements", 0) or 0),
            read_only_suitable=bool(data.get("read_only_suitable", True)),
            unknown_capabilities=list(unknown),
        )


class WorkflowStepType(str, Enum):
    ACTION = "action"            # Performs an allowed browser interaction (click, fill, select)
    OBSERVATION = "observation"  # Inspects current application state without requiring mutation
    ASSERTION = "assertion"      # Verifies an explicit condition using evidence
    NAVIGATION = "navigation"    # Performs permitted same-origin navigation


class SideEffectClassification(str, Enum):
    NO_INTERACTION = "no_interaction"              # Pure observation/assertion; no event dispatched to browser
    LOCATION_CHANGE = "location_change"            # Navigation/route transition; browser location updates
    EPHEMERAL_UI = "ephemeral_ui"                  # Temporary frontend UI state (tab switch, focus/blur, accordion, dialog toggle)
    READ_ONLY_QUERY = "read_only_query"            # Confirmed GET query/search retrieving data without database mutation
    UNCERTAIN_INTERACTION = "uncertain_interaction" # Unverified query or state-altering interaction requiring runtime verification
    PERSISTENT_MUTATION = "persistent_mutation"    # Application data mutation (POST/PUT/DELETE, record created/updated/deleted)
    CONSEQUENTIAL = "consequential"                # Irreversible operation (payment, checkout, destructive deletion)


class ReadOnlyAssurance(str, Enum):
    OBSERVED_GET_ONLY = "observed_get_only"          # HTTP method observed as GET, but endpoint behavior not independently established
    CANDIDATE_READ_ONLY = "candidate_read_only"      # Query matches read-only patterns (safe search, navigation) but unconfirmed
    CONFIRMED_READ_ONLY = "confirmed_read_only"      # Established safe policy or verified idempotent endpoint
    UNCERTAIN_INTERACTION = "uncertain_interaction"  # Unknown/unverified endpoint behavior
    PERSISTENT_MUTATION = "persistent_mutation"      # Known to modify application data
    CONSEQUENTIAL_OPERATION = "consequential_operation" # High-risk irreversible operation (payment, checkout, delete)


@dataclass(slots=True)
class StepCondition:
    condition_type: str  # url_matches, element_visible, element_hidden, text_present, element_count, attribute_equals, auth_state, natural_image_dimensions, no_console_errors, no_failed_requests
    target: str = ""     # URL, CSS selector, attribute name, or regex pattern
    expected_value: Any = True
    description: str = ""
    timeout_ms: int = 3000

    def to_dict(self) -> dict[str, Any]:
        return {
            "condition_type": self.condition_type,
            "target": self.target,
            "expected_value": self.expected_value,
            "description": self.description,
            "timeout_ms": self.timeout_ms,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> StepCondition:
        if not isinstance(data, dict):
            return cls(condition_type="unknown")
        cond_type = data.get("condition_type") or data.get("type") or "unknown"
        expected = data.get("expected_value") if "expected_value" in data else data.get("expected", True)
        return cls(
            condition_type=str(cond_type),
            target=str(data.get("target", "")),
            expected_value=expected,
            description=str(data.get("description", "")),
            timeout_ms=int(data.get("timeout_ms", 3000)),
        )

    def __eq__(self, other: Any) -> bool:
        if isinstance(other, dict):
            cond_type = other.get("condition_type") or other.get("type")
            expected = other.get("expected_value") if "expected_value" in other else other.get("expected", True)
            target = other.get("target", "")
            return self.condition_type == cond_type and self.expected_value == expected and (not target or self.target == target)
        if isinstance(other, StepCondition):
            return (
                self.condition_type == other.condition_type
                and self.target == other.target
                and self.expected_value == other.expected_value
                and self.timeout_ms == other.timeout_ms
            )
        return False


@dataclass(slots=True)
class SynthesizedWorkflowStep:
    step_id: str
    name: str
    step_type: str = WorkflowStepType.ACTION.value
    action: FunctionalAction | None = None
    prerequisites: list[str] = field(default_factory=list)
    preconditions: list[StepCondition] = field(default_factory=list)
    expected_postconditions: list[StepCondition] = field(default_factory=list)
    alternative_step_ids: list[str] = field(default_factory=list)
    target: str = ""
    description: str = ""
    target_capability: str = ""
    requires_auth: bool = False
    requires_state_transition: bool = True
    side_effect: str = SideEffectClassification.NO_INTERACTION.value
    read_only_assurance: str = ReadOnlyAssurance.UNCERTAIN_INTERACTION.value

    def __post_init__(self) -> None:
        if self.step_type in (WorkflowStepType.OBSERVATION.value, WorkflowStepType.ASSERTION.value):
            self.requires_state_transition = False
            if not self.side_effect or self.side_effect == SideEffectClassification.NO_INTERACTION.value:
                self.side_effect = SideEffectClassification.NO_INTERACTION.value
            if not self.read_only_assurance or self.read_only_assurance == ReadOnlyAssurance.UNCERTAIN_INTERACTION.value:
                self.read_only_assurance = ReadOnlyAssurance.CONFIRMED_READ_ONLY.value
        elif self.step_type == WorkflowStepType.NAVIGATION.value:
            if not self.side_effect or self.side_effect == SideEffectClassification.NO_INTERACTION.value:
                self.side_effect = SideEffectClassification.LOCATION_CHANGE.value
            if not self.read_only_assurance or self.read_only_assurance == ReadOnlyAssurance.UNCERTAIN_INTERACTION.value:
                self.read_only_assurance = ReadOnlyAssurance.CONFIRMED_READ_ONLY.value
        elif self.step_type == WorkflowStepType.ACTION.value:
            if not self.side_effect or self.side_effect == SideEffectClassification.NO_INTERACTION.value:
                self.side_effect = SideEffectClassification.EPHEMERAL_UI.value
            if self.side_effect in (
                SideEffectClassification.EPHEMERAL_UI.value,
                SideEffectClassification.READ_ONLY_QUERY.value,
                SideEffectClassification.LOCATION_CHANGE.value,
            ):
                if not self.read_only_assurance or self.read_only_assurance == ReadOnlyAssurance.UNCERTAIN_INTERACTION.value:
                    self.read_only_assurance = ReadOnlyAssurance.CONFIRMED_READ_ONLY.value
            elif self.side_effect == SideEffectClassification.PERSISTENT_MUTATION.value:
                if not self.read_only_assurance or self.read_only_assurance == ReadOnlyAssurance.UNCERTAIN_INTERACTION.value:
                    self.read_only_assurance = ReadOnlyAssurance.PERSISTENT_MUTATION.value
            elif self.side_effect == SideEffectClassification.CONSEQUENTIAL.value:
                if not self.read_only_assurance or self.read_only_assurance == ReadOnlyAssurance.UNCERTAIN_INTERACTION.value:
                    self.read_only_assurance = ReadOnlyAssurance.CONSEQUENTIAL_OPERATION.value

    def to_dict(self) -> dict[str, Any]:
        return {
            "step_id": self.step_id,
            "name": self.name,
            "step_type": str(self.step_type if not isinstance(self.step_type, Enum) else self.step_type.value),
            "action": self.action.to_dict() if self.action is not None else None,
            "prerequisites": list(self.prerequisites),
            "preconditions": [c.to_dict() if hasattr(c, "to_dict") else c for c in self.preconditions],
            "expected_postconditions": [c.to_dict() if hasattr(c, "to_dict") else c for c in self.expected_postconditions],
            "alternative_step_ids": list(self.alternative_step_ids),
            "target": self.target,
            "description": self.description,
            "target_capability": self.target_capability,
            "requires_auth": self.requires_auth,
            "requires_state_transition": self.requires_state_transition,
            "side_effect": str(self.side_effect if not isinstance(self.side_effect, Enum) else self.side_effect.value),
            "read_only_assurance": str(self.read_only_assurance if not isinstance(self.read_only_assurance, Enum) else self.read_only_assurance.value),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SynthesizedWorkflowStep:
        if not isinstance(data, dict):
            return cls(step_id="", name="")
        raw_action = data.get("action")
        action = FunctionalAction.from_dict(raw_action) if isinstance(raw_action, dict) else None
        pre_conds = [
            StepCondition.from_dict(c) if isinstance(c, dict) else c
            for c in (data.get("preconditions") or [])
        ]
        post_conds = [
            StepCondition.from_dict(c) if isinstance(c, dict) else c
            for c in (data.get("expected_postconditions") or [])
        ]
        step_type = str(data.get("step_type", WorkflowStepType.ACTION.value))
        requires_transition = data.get("requires_state_transition")
        if requires_transition is None:
            requires_transition = step_type in (WorkflowStepType.ACTION.value, WorkflowStepType.NAVIGATION.value)
        side_effect = str(data.get("side_effect", SideEffectClassification.NO_INTERACTION.value))
        read_only_assurance = str(data.get("read_only_assurance", ReadOnlyAssurance.UNCERTAIN_INTERACTION.value))
        return cls(
            step_id=str(data.get("step_id", "")),
            name=str(data.get("name", "")),
            step_type=step_type,
            action=action,
            prerequisites=list(data.get("prerequisites") or []),
            preconditions=pre_conds,
            expected_postconditions=post_conds,
            alternative_step_ids=list(data.get("alternative_step_ids") or []),
            target=str(data.get("target", "")),
            description=str(data.get("description", "")),
            target_capability=str(data.get("target_capability", "")),
            requires_auth=bool(data.get("requires_auth", False)),
            requires_state_transition=bool(requires_transition),
            side_effect=side_effect,
            read_only_assurance=read_only_assurance,
        )


@dataclass(slots=True)
class SynthesizedWorkflow:
    workflow_id: str
    name: str
    description: str
    objective: str
    category: str
    target_capabilities: list[str] = field(default_factory=list)
    read_only: bool = True
    steps: dict[str, SynthesizedWorkflowStep] = field(default_factory=dict)
    root_step_ids: list[str] = field(default_factory=list)
    expected_final_objective: str = ""
    provenance: str = "synthesized"
    estimated_cost_ms: int = 5000
    risk_level: str = "low"
    template_id: str = ""
    app_identity: str = ""
    relevant_routes: list[str] = field(default_factory=list)
    read_only_assurance: str = ReadOnlyAssurance.UNCERTAIN_INTERACTION.value
    parent_workflow_id: str = ""
    revision_number: int = 0
    revision_id: str = ""
    revision_ancestry: list[str] = field(default_factory=list)

    def validate_dag(self) -> tuple[bool, str]:
        """Validate DAG invariants: all prerequisites and alternatives exist, root steps identified, acyclic, non-empty."""
        if not self.steps:
            return False, "Workflow contains no steps"
        if not self.objective:
            return False, "Workflow lacks a defined objective"

        step_ids = set(self.steps.keys())
        roots = []

        # 1. Verify existence of all referenced prerequisites and alternative steps
        for step_id, step in self.steps.items():
            for prereq in step.prerequisites:
                if prereq not in step_ids:
                    return False, f"Step '{step_id}' references non-existent prerequisite '{prereq}'"
                if prereq == step_id:
                    return False, f"Step '{step_id}' cannot depend on itself"
            for alt in step.alternative_step_ids:
                if alt not in step_ids:
                    return False, f"Step '{step_id}' references non-existent alternative '{alt}'"
                if alt == step_id:
                    return False, f"Step '{step_id}' cannot specify itself as an alternative"
                if step_id in self.steps[alt].alternative_step_ids:
                    return False, f"Mutual alternative cycle detected between '{step_id}' and '{alt}'"
                if step_id in self.steps[alt].prerequisites:
                    return False, f"Alternative step '{alt}' cannot require primary step '{step_id}' as prerequisite"
            if not step.prerequisites:
                roots.append(step_id)

        if not roots:
            return False, "Workflow DAG has no root step (all steps have prerequisites, cycle detected)"

        # 2. Cycle detection using Kahn's algorithm (topological sort)
        in_degree = {sid: len(s.prerequisites) for sid, s in self.steps.items()}
        adj: dict[str, list[str]] = {sid: [] for sid in step_ids}
        for sid, s in self.steps.items():
            for p in s.prerequisites:
                adj[p].append(sid)

        queue = [sid for sid in step_ids if in_degree[sid] == 0]
        visited_count = 0

        while queue:
            curr = queue.pop(0)
            visited_count += 1
            for neighbor in adj[curr]:
                in_degree[neighbor] -= 1
                if in_degree[neighbor] == 0:
                    queue.append(neighbor)

        if visited_count != len(step_ids):
            return False, f"Cycle detected in workflow DAG ({visited_count}/{len(step_ids)} reachable steps)"

        self.root_step_ids = sorted(roots)
        self.reconcile_semantics()
        return True, "Valid DAG"

    def reconcile_semantics(self) -> None:
        """Enforce semantic consistency between step-level side effects/assurances and workflow-level metadata."""
        if not self.steps:
            return

        has_consequential = any(
            s.side_effect == SideEffectClassification.CONSEQUENTIAL.value
            or s.read_only_assurance == ReadOnlyAssurance.CONSEQUENTIAL_OPERATION.value
            for s in self.steps.values()
        )
        has_persistent_mutation = any(
            s.side_effect == SideEffectClassification.PERSISTENT_MUTATION.value
            or s.read_only_assurance == ReadOnlyAssurance.PERSISTENT_MUTATION.value
            for s in self.steps.values()
        )
        has_observed_get = any(
            s.read_only_assurance == ReadOnlyAssurance.OBSERVED_GET_ONLY.value
            for s in self.steps.values()
        )
        has_candidate = any(
            s.read_only_assurance == ReadOnlyAssurance.CANDIDATE_READ_ONLY.value
            for s in self.steps.values()
        )
        has_uncertain = any(
            (
                s.side_effect == SideEffectClassification.UNCERTAIN_INTERACTION.value
                or s.read_only_assurance == ReadOnlyAssurance.UNCERTAIN_INTERACTION.value
            )
            and s.read_only_assurance not in (
                ReadOnlyAssurance.OBSERVED_GET_ONLY.value,
                ReadOnlyAssurance.CANDIDATE_READ_ONLY.value,
            )
            for s in self.steps.values()
        )

        if has_consequential:
            self.read_only_assurance = ReadOnlyAssurance.CONSEQUENTIAL_OPERATION.value
            self.read_only = False
            self.risk_level = "high"
        elif has_persistent_mutation:
            self.read_only_assurance = ReadOnlyAssurance.PERSISTENT_MUTATION.value
            self.read_only = False
            self.risk_level = "high"
        elif has_observed_get:
            self.read_only_assurance = ReadOnlyAssurance.OBSERVED_GET_ONLY.value
            self.read_only = False
            self.risk_level = "medium"
        elif has_candidate:
            self.read_only_assurance = ReadOnlyAssurance.CANDIDATE_READ_ONLY.value
            self.read_only = False
            self.risk_level = "medium"
        elif has_uncertain:
            self.read_only_assurance = ReadOnlyAssurance.UNCERTAIN_INTERACTION.value
            self.read_only = False
            self.risk_level = "medium"
        else:
            self.read_only_assurance = ReadOnlyAssurance.CONFIRMED_READ_ONLY.value
            self.read_only = True
            self.risk_level = "low"

    def to_dict(self) -> dict[str, Any]:
        return {
            "workflow_id": self.workflow_id,
            "name": self.name,
            "description": self.description,
            "objective": self.objective,
            "category": self.category,
            "target_capabilities": list(self.target_capabilities),
            "read_only": self.read_only,
            "steps": {k: v.to_dict() for k, v in self.steps.items()},
            "root_step_ids": list(self.root_step_ids),
            "expected_final_objective": self.expected_final_objective,
            "provenance": self.provenance,
            "estimated_cost_ms": self.estimated_cost_ms,
            "risk_level": self.risk_level,
            "template_id": self.template_id,
            "app_identity": self.app_identity,
            "relevant_routes": list(self.relevant_routes),
            "read_only_assurance": str(self.read_only_assurance if not isinstance(self.read_only_assurance, Enum) else self.read_only_assurance.value),
            "parent_workflow_id": self.parent_workflow_id,
            "revision_number": self.revision_number,
            "revision_id": self.revision_id,
            "revision_ancestry": list(self.revision_ancestry),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SynthesizedWorkflow:
        if not isinstance(data, dict):
            return cls(workflow_id="", name="", description="", objective="", category="")
        raw_steps = data.get("steps") or {}
        steps = {
            k: SynthesizedWorkflowStep.from_dict(v) if isinstance(v, dict) else v
            for k, v in raw_steps.items()
        }
        read_only_assurance = str(data.get("read_only_assurance", ReadOnlyAssurance.UNCERTAIN_INTERACTION.value))
        return cls(
            workflow_id=str(data.get("workflow_id", "")),
            name=str(data.get("name", "")),
            description=str(data.get("description", "")),
            objective=str(data.get("objective", "")),
            category=str(data.get("category", "")),
            target_capabilities=list(data.get("target_capabilities") or []),
            read_only=bool(data.get("read_only", True)),
            steps=steps,
            root_step_ids=list(data.get("root_step_ids") or []),
            expected_final_objective=str(data.get("expected_final_objective", "")),
            provenance=str(data.get("provenance", "synthesized")),
            estimated_cost_ms=int(data.get("estimated_cost_ms", 5000)),
            risk_level=str(data.get("risk_level", "low")),
            template_id=str(data.get("template_id", "")),
            app_identity=str(data.get("app_identity", "")),
            relevant_routes=list(data.get("relevant_routes") or []),
            read_only_assurance=read_only_assurance,
            parent_workflow_id=str(data.get("parent_workflow_id", "")),
            revision_number=int(data.get("revision_number", 0)),
            revision_id=str(data.get("revision_id", "")),
            revision_ancestry=list(data.get("revision_ancestry") or []),
        )


class WorkflowStepOutcome(str, Enum):
    """Discrete execution outcomes for synthesized workflow steps (Phase 7.3.4)."""
    PASSED = "passed"
    FAILED = "failed"
    BLOCKED = "blocked"
    INCONCLUSIVE = "inconclusive"
    SKIPPED = "skipped"
    UNSUPPORTED = "unsupported"


class WorkflowExecutionOutcome(str, Enum):
    """Aggregate execution outcomes for synthesized workflows (Phase 7.3.4)."""
    PASSED = "passed"
    FAILED = "failed"
    BLOCKED = "blocked"
    INCONCLUSIVE = "inconclusive"
    PARTIAL_SUCCESS = "partial_success"


@dataclass(slots=True)
class WorkflowStepExecutionRecord:
    """Detailed evidence-grounded execution record for a single workflow step (Phase 7.3.4)."""
    step_id: str
    workflow_id: str
    run_id: str = ""
    execution_id: str = ""
    attempt_number: int = 1
    step_type: str = ""
    action_type: str = ""
    status: str = WorkflowStepOutcome.INCONCLUSIVE.value
    started_at: str = ""
    completed_at: str = ""
    duration_ms: float = 0.0
    pre_state: dict[str, Any] = field(default_factory=dict)
    post_state: dict[str, Any] = field(default_factory=dict)
    preconditions_evaluated: list[dict[str, Any]] = field(default_factory=list)
    postconditions_evaluated: list[dict[str, Any]] = field(default_factory=list)
    safety_decision: str = "approved"
    safety_reason: str = ""
    action_result: dict[str, Any] = field(default_factory=dict)
    transition_verification: dict[str, Any] | None = None
    evidence: list[str] = field(default_factory=list)
    error_message: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "step_id": self.step_id,
            "workflow_id": self.workflow_id,
            "run_id": self.run_id,
            "execution_id": self.execution_id,
            "attempt_number": self.attempt_number,
            "step_type": self.step_type,
            "action_type": self.action_type,
            "status": str(self.status if not isinstance(self.status, Enum) else self.status.value),
            "started_at": self.started_at,
            "completed_at": self.completed_at,
            "duration_ms": self.duration_ms,
            "pre_state": dict(self.pre_state),
            "post_state": dict(self.post_state),
            "preconditions_evaluated": list(self.preconditions_evaluated),
            "postconditions_evaluated": list(self.postconditions_evaluated),
            "safety_decision": self.safety_decision,
            "safety_reason": self.safety_reason,
            "action_result": dict(self.action_result),
            "transition_verification": dict(self.transition_verification) if self.transition_verification else None,
            "evidence": list(self.evidence),
            "error_message": self.error_message,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> WorkflowStepExecutionRecord:
        if not isinstance(data, dict):
            return cls(step_id="", workflow_id="")
        return cls(
            step_id=str(data.get("step_id", "")),
            workflow_id=str(data.get("workflow_id", "")),
            run_id=str(data.get("run_id", "")),
            execution_id=str(data.get("execution_id", "")),
            attempt_number=int(data.get("attempt_number", 1)),
            step_type=str(data.get("step_type", "")),
            action_type=str(data.get("action_type", "")),
            status=str(data.get("status", WorkflowStepOutcome.INCONCLUSIVE.value)),
            started_at=str(data.get("started_at", "")),
            completed_at=str(data.get("completed_at", "")),
            duration_ms=float(data.get("duration_ms", 0.0)),
            pre_state=dict(data.get("pre_state") or {}),
            post_state=dict(data.get("post_state") or {}),
            preconditions_evaluated=list(data.get("preconditions_evaluated") or []),
            postconditions_evaluated=list(data.get("postconditions_evaluated") or []),
            safety_decision=str(data.get("safety_decision", "approved")),
            safety_reason=str(data.get("safety_reason", "")),
            action_result=dict(data.get("action_result") or {}),
            transition_verification=dict(data.get("transition_verification")) if isinstance(data.get("transition_verification"), dict) else None,
            evidence=list(data.get("evidence") or []),
            error_message=str(data.get("error_message", "")),
        )


@dataclass(slots=True)
class WorkflowExecutionReport:
    """Comprehensive execution report for a synthesized workflow DAG (Phase 7.3.4)."""
    workflow_id: str
    run_id: str = ""
    execution_id: str = ""
    status: str = WorkflowExecutionOutcome.INCONCLUSIVE.value
    started_at: str = ""
    completed_at: str = ""
    duration_ms: float = 0.0
    total_steps: int = 0
    executed_steps: int = 0
    passed_steps: int = 0
    failed_steps: int = 0
    blocked_steps: int = 0
    inconclusive_steps: int = 0
    skipped_steps: int = 0
    step_records: dict[str, WorkflowStepExecutionRecord] = field(default_factory=dict)
    execution_order: list[str] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "workflow_id": self.workflow_id,
            "run_id": self.run_id,
            "execution_id": self.execution_id,
            "status": str(self.status if not isinstance(self.status, Enum) else self.status.value),
            "started_at": self.started_at,
            "completed_at": self.completed_at,
            "duration_ms": self.duration_ms,
            "total_steps": self.total_steps,
            "executed_steps": self.executed_steps,
            "passed_steps": self.passed_steps,
            "failed_steps": self.failed_steps,
            "blocked_steps": self.blocked_steps,
            "inconclusive_steps": self.inconclusive_steps,
            "skipped_steps": self.skipped_steps,
            "step_records": {k: v.to_dict() for k, v in self.step_records.items()},
            "execution_order": list(self.execution_order),
            "summary": dict(self.summary),
            "notes": list(self.notes),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> WorkflowExecutionReport:
        if not isinstance(data, dict):
            return cls(workflow_id="")
        raw_steps = data.get("step_records") or {}
        steps = {
            k: WorkflowStepExecutionRecord.from_dict(v) if isinstance(v, dict) else v
            for k, v in raw_steps.items()
        }
        return cls(
            workflow_id=str(data.get("workflow_id", "")),
            run_id=str(data.get("run_id", "")),
            execution_id=str(data.get("execution_id", "")),
            status=str(data.get("status", WorkflowExecutionOutcome.INCONCLUSIVE.value)),
            started_at=str(data.get("started_at", "")),
            completed_at=str(data.get("completed_at", "")),
            duration_ms=float(data.get("duration_ms", 0.0)),
            total_steps=int(data.get("total_steps", 0)),
            executed_steps=int(data.get("executed_steps", 0)),
            passed_steps=int(data.get("passed_steps", 0)),
            failed_steps=int(data.get("failed_steps", 0)),
            blocked_steps=int(data.get("blocked_steps", 0)),
            inconclusive_steps=int(data.get("inconclusive_steps", 0)),
            skipped_steps=int(data.get("skipped_steps", 0)),
            step_records=steps,
            execution_order=list(data.get("execution_order") or []),
            summary=dict(data.get("summary") or {}),
            notes=list(data.get("notes") or []),
        )


# ===========================================================================
# Phase 7.3.5.2: State Assessment and Deviation Evidence Models
# ===========================================================================

class DeviationType(str, Enum):
    """Classifications of runtime application state deviations (Phase 7.3.5.2)."""
    NONE = "none"
    BENIGN_DOM_VARIATION = "benign_dom_variation"
    SELECTOR_NOT_FOUND = "selector_not_found"
    SELECTOR_INTERACTION_BLOCKED = "selector_interaction_blocked"
    EPHEMERAL_MODAL_PRESENT = "ephemeral_modal_present"
    UNEXPECTED_NAVIGATION = "unexpected_navigation"
    AUTHENTICATION_LOST = "authentication_lost"
    POSTCONDITION_FAILED = "postcondition_failed"
    SERVER_FAULT_5XX = "server_fault_5xx"
    ACTION_TIMEOUT = "action_timeout"
    SAFETY_GATE_REJECTION = "safety_gate_rejection"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"


class DeviationSeverity(str, Enum):
    """Severity ratings for detected state deviations."""
    NONE = "none"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


@dataclass(slots=True)
class ModalControl:
    """Diagnostic model of a potential control within a dialog or modal."""
    selector: str
    text: str = ""
    role: str = ""
    aria_label: str = ""
    is_safe_dismissal: bool = False
    prohibited_consent: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "selector": self.selector,
            "text": self.text,
            "role": self.role,
            "aria_label": self.aria_label,
            "is_safe_dismissal": self.is_safe_dismissal,
            "prohibited_consent": self.prohibited_consent,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ModalControl:
        if not isinstance(data, dict):
            return cls(selector="")
        return cls(
            selector=str(data.get("selector", "")),
            text=str(data.get("text", "")),
            role=str(data.get("role", "")),
            aria_label=str(data.get("aria_label", "")),
            is_safe_dismissal=bool(data.get("is_safe_dismissal", False)),
            prohibited_consent=bool(data.get("prohibited_consent", False)),
        )


@dataclass(slots=True)
class ModalObservation:
    """Diagnostic observation of an identified dialog or modal overlay."""
    dialog_selector: str
    title: str = ""
    is_visible: bool = True
    blocks_interaction: bool = False
    dismissal_controls: list[ModalControl] = field(default_factory=list)
    prohibited_controls: list[ModalControl] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "dialog_selector": self.dialog_selector,
            "title": self.title,
            "is_visible": self.is_visible,
            "blocks_interaction": self.blocks_interaction,
            "dismissal_controls": [c.to_dict() for c in self.dismissal_controls],
            "prohibited_controls": [c.to_dict() for c in self.prohibited_controls],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ModalObservation:
        if not isinstance(data, dict):
            return cls(dialog_selector="")
        raw_dismiss = data.get("dismissal_controls") or []
        raw_prohib = data.get("prohibited_controls") or []
        return cls(
            dialog_selector=str(data.get("dialog_selector", "")),
            title=str(data.get("title", "")),
            is_visible=bool(data.get("is_visible", True)),
            blocks_interaction=bool(data.get("blocks_interaction", False)),
            dismissal_controls=[ModalControl.from_dict(c) if isinstance(c, dict) else c for c in raw_dismiss],
            prohibited_controls=[ModalControl.from_dict(c) if isinstance(c, dict) else c for c in raw_prohib],
        )


@dataclass(slots=True)
class StateDeviationReport:
    """Structured report of runtime application state deviation (Phase 7.3.5.2)."""
    step_id: str
    deviation_type: str = DeviationType.NONE.value
    severity: str = DeviationSeverity.NONE.value
    confidence: float = 1.0
    is_meaningful: bool = False
    has_sufficient_evidence: bool = True
    is_potentially_recoverable: bool = True
    expected_state: dict[str, Any] = field(default_factory=dict)
    observed_state: dict[str, Any] = field(default_factory=dict)
    evidence_references: list[str] = field(default_factory=list)
    explanation: str = ""
    evidence_fingerprint: str = ""
    blocking_modal: dict[str, Any] | None = None
    remediation_hints: list[str] = field(default_factory=list)
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def to_dict(self) -> dict[str, Any]:
        return {
            "step_id": self.step_id,
            "deviation_type": str(self.deviation_type if not isinstance(self.deviation_type, Enum) else self.deviation_type.value),
            "severity": str(self.severity if not isinstance(self.severity, Enum) else self.severity.value),
            "confidence": round(self.confidence, 4),
            "is_meaningful": self.is_meaningful,
            "has_sufficient_evidence": self.has_sufficient_evidence,
            "is_potentially_recoverable": self.is_potentially_recoverable,
            "expected_state": dict(self.expected_state),
            "observed_state": dict(self.observed_state),
            "evidence_references": list(self.evidence_references),
            "explanation": self.explanation,
            "evidence_fingerprint": self.evidence_fingerprint,
            "blocking_modal": dict(self.blocking_modal) if self.blocking_modal else None,
            "remediation_hints": list(self.remediation_hints),
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> StateDeviationReport:
        if not isinstance(data, dict):
            return cls(step_id="")
        return cls(
            step_id=str(data.get("step_id", "")),
            deviation_type=str(data.get("deviation_type", DeviationType.NONE.value)),
            severity=str(data.get("severity", DeviationSeverity.NONE.value)),
            confidence=float(data.get("confidence", 1.0)),
            is_meaningful=bool(data.get("is_meaningful", False)),
            has_sufficient_evidence=bool(data.get("has_sufficient_evidence", True)),
            is_potentially_recoverable=bool(data.get("is_potentially_recoverable", True)),
            expected_state=dict(data.get("expected_state") or {}),
            observed_state=dict(data.get("observed_state") or {}),
            evidence_references=list(data.get("evidence_references") or []),
            explanation=str(data.get("explanation", "")),
            evidence_fingerprint=str(data.get("evidence_fingerprint", "")),
            blocking_modal=dict(data.get("blocking_modal")) if isinstance(data.get("blocking_modal"), dict) else None,
            remediation_hints=list(data.get("remediation_hints") or []),
            created_at=str(data.get("created_at", "")),
        )


@dataclass(slots=True)
class DeviationEvidenceInput:
    """Structured evidence bundle provided to RuntimeStateAssessment."""
    step_id: str
    expected_state: dict[str, Any] = field(default_factory=dict)
    actual_state: dict[str, Any] = field(default_factory=dict)
    step: SynthesizedWorkflowStep | None = None
    transition_verification: TransitionVerificationResult | dict[str, Any] | None = None
    action_result: dict[str, Any] = field(default_factory=dict)
    console_errors: list[str] = field(default_factory=list)
    network_errors_5xx: list[dict[str, Any] | str] = field(default_factory=list)
    client_errors_4xx: list[dict[str, Any] | str] = field(default_factory=list)
    aborted_requests: list[dict[str, Any] | str] = field(default_factory=list)
    dom_observations: dict[str, Any] = field(default_factory=dict)
    capability_profile: ApplicationCapabilityProfile | None = None
    safety_decision: str = "approved"
    safety_reason: str = ""


# ===========================================================================
# Phase 7.3.5.3: Adaptive Workflow Replanning & Revision Models
# ===========================================================================

class ReplanningStrategy(str, Enum):
    """Categorized strategies for adaptive workflow revision (Phase 7.3.5.3)."""
    SELECTOR_SUBSTITUTION = "selector_substitution"
    EPHEMERAL_OBSTRUCTION_MITIGATION = "ephemeral_obstruction_mitigation"
    ALTERNATIVE_NAVIGATION_PATH = "alternative_navigation_path"
    DYNAMIC_SETTLING = "dynamic_settling"
    NO_REPLANNING_UNRECOVERABLE = "no_replanning_unrecoverable"


@dataclass(slots=True)
class WorkflowRevision:
    """Structured representation of a proposed or adopted workflow revision (Phase 7.3.5.3)."""
    revision_id: str
    workflow_id: str
    parent_revision_id: str | None = None
    revision_number: int = 1
    modified_step_ids: list[str] = field(default_factory=list)
    inserted_step_ids: list[str] = field(default_factory=list)
    removed_step_ids: list[str] = field(default_factory=list)
    strategy_applied: str = ReplanningStrategy.NO_REPLANNING_UNRECOVERABLE.value
    rationale: str = ""
    supporting_evidence: list[str] = field(default_factory=list)
    evidence_fingerprint: str = ""
    candidate_fingerprint: str = ""
    revised_workflow: SynthesizedWorkflow | None = None
    validation_status: str = "valid"  # "valid", "rejected"
    rejection_reasons: list[str] = field(default_factory=list)
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def to_dict(self) -> dict[str, Any]:
        return {
            "revision_id": self.revision_id,
            "workflow_id": self.workflow_id,
            "parent_revision_id": self.parent_revision_id,
            "revision_number": self.revision_number,
            "modified_step_ids": list(self.modified_step_ids),
            "inserted_step_ids": list(self.inserted_step_ids),
            "removed_step_ids": list(self.removed_step_ids),
            "strategy_applied": str(self.strategy_applied if not isinstance(self.strategy_applied, Enum) else self.strategy_applied.value),
            "rationale": self.rationale,
            "supporting_evidence": list(self.supporting_evidence),
            "evidence_fingerprint": self.evidence_fingerprint,
            "candidate_fingerprint": self.candidate_fingerprint,
            "revised_workflow": self.revised_workflow.to_dict() if self.revised_workflow else None,
            "validation_status": self.validation_status,
            "rejection_reasons": list(self.rejection_reasons),
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> WorkflowRevision:
        if not isinstance(data, dict):
            return cls(revision_id="", workflow_id="")
        wf_raw = data.get("revised_workflow")
        rev_wf = SynthesizedWorkflow.from_dict(wf_raw) if isinstance(wf_raw, dict) else None
        return cls(
            revision_id=str(data.get("revision_id", "")),
            workflow_id=str(data.get("workflow_id", "")),
            parent_revision_id=data.get("parent_revision_id"),
            revision_number=int(data.get("revision_number", 1)),
            modified_step_ids=list(data.get("modified_step_ids") or []),
            inserted_step_ids=list(data.get("inserted_step_ids") or []),
            removed_step_ids=list(data.get("removed_step_ids") or []),
            strategy_applied=str(data.get("strategy_applied", ReplanningStrategy.NO_REPLANNING_UNRECOVERABLE.value)),
            rationale=str(data.get("rationale", "")),
            supporting_evidence=list(data.get("supporting_evidence") or []),
            evidence_fingerprint=str(data.get("evidence_fingerprint", "")),
            candidate_fingerprint=str(data.get("candidate_fingerprint", "")),
            revised_workflow=rev_wf,
            validation_status=str(data.get("validation_status", "valid")),
            rejection_reasons=list(data.get("rejection_reasons") or []),
            created_at=str(data.get("created_at", "")),
        )


@dataclass(slots=True)
class AdaptivePlanningBudget:
    """Configurable global limits and tracking for adaptive replanning loops (Phase 7.3.5.3)."""
    max_replanning_cycles: int = 3
    max_retries_per_step: int = 2
    max_total_actions: int = 30
    max_total_duration_ms: int = 90_000
    max_alternative_attempts: int = 2
    max_modal_dismissal_proposals: int = 2
    consumed_cycles: int = 0
    step_retry_counts: dict[str, int] = field(default_factory=dict)
    alternative_attempt_counts: dict[str, int] = field(default_factory=dict)
    modal_dismissal_proposals: int = 0
    total_actions_evaluated: int = 0

    def can_replan(self) -> tuple[bool, str]:
        if self.consumed_cycles >= self.max_replanning_cycles:
            return False, f"Replanning cycle budget exhausted ({self.consumed_cycles}/{self.max_replanning_cycles})"
        return True, "Replanning cycle permitted"

    def can_retry_step(self, step_id: str) -> tuple[bool, str]:
        cnt = self.step_retry_counts.get(step_id, 0)
        if cnt >= self.max_retries_per_step:
            return False, f"Step '{step_id}' retry limit reached ({cnt}/{self.max_retries_per_step})"
        return True, "Step retry permitted"

    def can_attempt_alternative(self, branch_key: str) -> tuple[bool, str]:
        cnt = self.alternative_attempt_counts.get(branch_key, 0)
        if cnt >= self.max_alternative_attempts:
            return False, f"Alternative branch '{branch_key}' attempt limit reached ({cnt}/{self.max_alternative_attempts})"
        return True, "Alternative attempt permitted"

    def can_propose_modal_dismissal(self) -> tuple[bool, str]:
        if self.modal_dismissal_proposals >= self.max_modal_dismissal_proposals:
            return False, f"Modal dismissal proposal limit reached ({self.modal_dismissal_proposals}/{self.max_modal_dismissal_proposals})"
        return True, "Modal dismissal proposal permitted"

    def consume_cycle(self) -> None:
        self.consumed_cycles += 1

    def record_step_retry(self, step_id: str) -> None:
        self.step_retry_counts[step_id] = self.step_retry_counts.get(step_id, 0) + 1

    def record_alternative_attempt(self, branch_key: str) -> None:
        self.alternative_attempt_counts[branch_key] = self.alternative_attempt_counts.get(branch_key, 0) + 1

    def record_modal_dismissal_proposal(self) -> None:
        self.modal_dismissal_proposals += 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "max_replanning_cycles": self.max_replanning_cycles,
            "max_retries_per_step": self.max_retries_per_step,
            "max_total_actions": self.max_total_actions,
            "max_total_duration_ms": self.max_total_duration_ms,
            "max_alternative_attempts": self.max_alternative_attempts,
            "max_modal_dismissal_proposals": self.max_modal_dismissal_proposals,
            "consumed_cycles": self.consumed_cycles,
            "step_retry_counts": dict(self.step_retry_counts),
            "alternative_attempt_counts": dict(self.alternative_attempt_counts),
            "modal_dismissal_proposals": self.modal_dismissal_proposals,
            "total_actions_evaluated": self.total_actions_evaluated,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AdaptivePlanningBudget:
        if not isinstance(data, dict):
            return cls()
        return cls(
            max_replanning_cycles=int(data.get("max_replanning_cycles", 3)),
            max_retries_per_step=int(data.get("max_retries_per_step", 2)),
            max_total_actions=int(data.get("max_total_actions", 30)),
            max_total_duration_ms=int(data.get("max_total_duration_ms", 90_000)),
            max_alternative_attempts=int(data.get("max_alternative_attempts", 2)),
            max_modal_dismissal_proposals=int(data.get("max_modal_dismissal_proposals", 2)),
            consumed_cycles=int(data.get("consumed_cycles", 0)),
            step_retry_counts={str(k): int(v) for k, v in (data.get("step_retry_counts") or {}).items()},
            alternative_attempt_counts={str(k): int(v) for k, v in (data.get("alternative_attempt_counts") or {}).items()},
            modal_dismissal_proposals=int(data.get("modal_dismissal_proposals", 0)),
            total_actions_evaluated=int(data.get("total_actions_evaluated", 0)),
        )


@dataclass(slots=True)
class AdaptiveExecutionBudget:
    """Configurable global limits and tracking for runtime browser execution (Phase 7.3.5.4)."""
    max_total_actions: int = 30
    max_total_duration_ms: float = 90_000.0
    max_browser_restarts: int = 2
    max_adaptive_cycles: int = 3
    actions_attempted: int = 0
    duration_ms: float = 0.0
    browser_restarts: int = 0
    adaptive_cycles_consumed: int = 0

    def can_dispatch_action(self) -> tuple[bool, str]:
        if self.actions_attempted >= self.max_total_actions:
            return False, f"Execution budget exhausted: action limit reached ({self.actions_attempted}/{self.max_total_actions})"
        if self.duration_ms >= self.max_total_duration_ms:
            return False, f"Execution budget exhausted: duration limit reached ({self.duration_ms:.1f}ms/{self.max_total_duration_ms:.1f}ms)"
        return True, "Action dispatch permitted"

    def can_restart_browser(self) -> tuple[bool, str]:
        if self.browser_restarts >= self.max_browser_restarts:
            return False, f"Execution budget exhausted: browser restart limit reached ({self.browser_restarts}/{self.max_browser_restarts})"
        return True, "Browser restart permitted"

    def can_continue_adaptive_cycle(self) -> tuple[bool, str]:
        if self.adaptive_cycles_consumed >= self.max_adaptive_cycles:
            return False, f"Execution budget exhausted: adaptive cycle limit reached ({self.adaptive_cycles_consumed}/{self.max_adaptive_cycles})"
        return True, "Adaptive cycle permitted"

    def record_action_attempt(self) -> None:
        self.actions_attempted += 1

    def record_browser_restart(self) -> None:
        self.browser_restarts += 1

    def record_adaptive_cycle(self) -> None:
        self.adaptive_cycles_consumed += 1

    def record_duration(self, ms: float) -> None:
        self.duration_ms += max(0.0, ms)

    def to_dict(self) -> dict[str, Any]:
        return {
            "max_total_actions": self.max_total_actions,
            "max_total_duration_ms": self.max_total_duration_ms,
            "max_browser_restarts": self.max_browser_restarts,
            "max_adaptive_cycles": self.max_adaptive_cycles,
            "actions_attempted": self.actions_attempted,
            "duration_ms": self.duration_ms,
            "browser_restarts": self.browser_restarts,
            "adaptive_cycles_consumed": self.adaptive_cycles_consumed,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AdaptiveExecutionBudget:
        if not isinstance(data, dict):
            return cls()
        return cls(
            max_total_actions=int(data.get("max_total_actions", 30)),
            max_total_duration_ms=float(data.get("max_total_duration_ms", 90_000.0)),
            max_browser_restarts=int(data.get("max_browser_restarts", 2)),
            max_adaptive_cycles=int(data.get("max_adaptive_cycles", 3)),
            actions_attempted=int(data.get("actions_attempted", 0)),
            duration_ms=float(data.get("duration_ms", 0.0)),
            browser_restarts=int(data.get("browser_restarts", 0)),
            adaptive_cycles_consumed=int(data.get("adaptive_cycles_consumed", 0)),
        )


@dataclass(slots=True)
class WorkflowReplanningDecision:
    """Audit record of an adaptive replanning decision (Phase 7.3.5.4)."""
    decision_id: str
    execution_id: str
    failed_step_id: str
    deviation_type: str
    strategy_chosen: str
    chosen_revision_id: str | None = None
    rejected_revisions: list[dict[str, Any]] = field(default_factory=list)
    budget_consumed: dict[str, Any] = field(default_factory=dict)
    rationale: str = ""
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def to_dict(self) -> dict[str, Any]:
        return {
            "decision_id": self.decision_id,
            "execution_id": self.execution_id,
            "failed_step_id": self.failed_step_id,
            "deviation_type": self.deviation_type,
            "strategy_chosen": self.strategy_chosen,
            "chosen_revision_id": self.chosen_revision_id,
            "rejected_revisions": list(self.rejected_revisions),
            "budget_consumed": dict(self.budget_consumed),
            "rationale": self.rationale,
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> WorkflowReplanningDecision:
        if not isinstance(data, dict):
            return cls(decision_id="", execution_id="", failed_step_id="", deviation_type="", strategy_chosen="")
        return cls(
            decision_id=str(data.get("decision_id", "")),
            execution_id=str(data.get("execution_id", "")),
            failed_step_id=str(data.get("failed_step_id", "")),
            deviation_type=str(data.get("deviation_type", "")),
            strategy_chosen=str(data.get("strategy_chosen", "")),
            chosen_revision_id=data.get("chosen_revision_id"),
            rejected_revisions=list(data.get("rejected_revisions") or []),
            budget_consumed=dict(data.get("budget_consumed") or {}),
            rationale=str(data.get("rationale", "")),
            created_at=str(data.get("created_at", "")),
        )


class RecoveryStatus(str, Enum):
    """Execution recovery classifications (Phase 7.3.5.4)."""
    COMPLETED = "completed"
    FAILED = "failed"
    PENDING = "pending"
    INTERRUPTED = "interrupted"
    QUARANTINED_INTERRUPTED = "quarantined_interrupted"
    BLOCKED_INTERRUPTED = "blocked_interrupted"


@dataclass(slots=True)
class WorkflowRecoveryAttempt:
    """Record of an execution state inspection and recovery evaluation (Phase 7.3.5.4)."""
    recovery_id: str
    execution_id: str
    interrupted_step_id: str | None = None
    recovery_status: str = RecoveryStatus.PENDING.value
    quarantine_reason: str = ""
    recovered_state: dict[str, Any] = field(default_factory=dict)
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def to_dict(self) -> dict[str, Any]:
        return {
            "recovery_id": self.recovery_id,
            "execution_id": self.execution_id,
            "interrupted_step_id": self.interrupted_step_id,
            "recovery_status": str(self.recovery_status if not isinstance(self.recovery_status, Enum) else self.recovery_status.value),
            "quarantine_reason": self.quarantine_reason,
            "recovered_state": dict(self.recovered_state),
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> WorkflowRecoveryAttempt:
        if not isinstance(data, dict):
            return cls(recovery_id="", execution_id="")
        return cls(
            recovery_id=str(data.get("recovery_id", "")),
            execution_id=str(data.get("execution_id", "")),
            interrupted_step_id=data.get("interrupted_step_id"),
            recovery_status=str(data.get("recovery_status", RecoveryStatus.PENDING.value)),
            quarantine_reason=str(data.get("quarantine_reason", "")),
            recovered_state=dict(data.get("recovered_state") or {}),
            created_at=str(data.get("created_at", "")),
        )


@dataclass(slots=True)
class AdaptiveExecutionState:
    """Durable execution state tracking revisions, progress, and locks (Phase 7.3.5.4)."""
    execution_id: str
    run_id: str = ""
    workflow_id: str = ""
    current_revision_id: str | None = None
    original_workflow_snapshot: dict[str, Any] = field(default_factory=dict)
    completed_step_ids: list[str] = field(default_factory=list)
    invalidated_step_ids: list[str] = field(default_factory=list)
    replanning_cycles_consumed: int = 0
    step_retry_counts: dict[str, int] = field(default_factory=dict)
    alternative_attempts: dict[str, int] = field(default_factory=dict)
    modal_proposal_counts: int = 0
    actual_actions_attempted: int = 0
    total_duration_ms: float = 0.0
    browser_restarts: int = 0
    final_execution_status: str = "inconclusive"
    lock_token: str | None = None
    locked_at: str | None = None
    updated_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def to_dict(self) -> dict[str, Any]:
        return {
            "execution_id": self.execution_id,
            "run_id": self.run_id,
            "workflow_id": self.workflow_id,
            "current_revision_id": self.current_revision_id,
            "original_workflow_snapshot": dict(self.original_workflow_snapshot),
            "completed_step_ids": list(self.completed_step_ids),
            "invalidated_step_ids": list(self.invalidated_step_ids),
            "replanning_cycles_consumed": self.replanning_cycles_consumed,
            "step_retry_counts": dict(self.step_retry_counts),
            "alternative_attempts": dict(self.alternative_attempts),
            "modal_proposal_counts": self.modal_proposal_counts,
            "actual_actions_attempted": self.actual_actions_attempted,
            "total_duration_ms": self.total_duration_ms,
            "browser_restarts": self.browser_restarts,
            "final_execution_status": self.final_execution_status,
            "lock_token": self.lock_token,
            "locked_at": self.locked_at,
            "updated_at": self.updated_at,
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AdaptiveExecutionState:
        if not isinstance(data, dict):
            return cls(execution_id="")
        return cls(
            execution_id=str(data.get("execution_id", "")),
            run_id=str(data.get("run_id", "")),
            workflow_id=str(data.get("workflow_id", "")),
            current_revision_id=data.get("current_revision_id"),
            original_workflow_snapshot=dict(data.get("original_workflow_snapshot") or {}),
            completed_step_ids=list(data.get("completed_step_ids") or []),
            invalidated_step_ids=list(data.get("invalidated_step_ids") or []),
            replanning_cycles_consumed=int(data.get("replanning_cycles_consumed", 0)),
            step_retry_counts={str(k): int(v) for k, v in (data.get("step_retry_counts") or {}).items()},
            alternative_attempts={str(k): int(v) for k, v in (data.get("alternative_attempts") or {}).items()},
            modal_proposal_counts=int(data.get("modal_proposal_counts", 0)),
            actual_actions_attempted=int(data.get("actual_actions_attempted", 0)),
            total_duration_ms=float(data.get("total_duration_ms", 0.0)),
            browser_restarts=int(data.get("browser_restarts", 0)),
            final_execution_status=str(data.get("final_execution_status", "inconclusive")),
            lock_token=data.get("lock_token"),
            locked_at=data.get("locked_at"),
            updated_at=str(data.get("updated_at", "")),
            created_at=str(data.get("created_at", "")),
        )


@dataclass(slots=True)
class AdaptiveExecutionReport:
    """Comprehensive final report produced by AdaptiveExecutionController (Phase 7.3.5.4)."""
    execution_id: str
    workflow_id: str
    run_id: str = ""
    final_status: str = "inconclusive"
    termination_reason: str = ""
    revisions_applied: list[WorkflowRevision] = field(default_factory=list)
    replanning_decisions: list[WorkflowReplanningDecision] = field(default_factory=list)
    completed_steps: list[str] = field(default_factory=list)
    invalidated_steps: list[str] = field(default_factory=list)
    total_actions_dispatched: int = 0
    total_duration_ms: float = 0.0
    planning_budget: dict[str, Any] = field(default_factory=dict)
    execution_budget: dict[str, Any] = field(default_factory=dict)
    step_records: dict[str, WorkflowStepExecutionRecord] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "execution_id": self.execution_id,
            "workflow_id": self.workflow_id,
            "run_id": self.run_id,
            "final_status": self.final_status,
            "termination_reason": self.termination_reason,
            "revisions_applied": [r.to_dict() for r in self.revisions_applied],
            "replanning_decisions": [d.to_dict() for d in self.replanning_decisions],
            "completed_steps": list(self.completed_steps),
            "invalidated_steps": list(self.invalidated_steps),
            "total_actions_dispatched": self.total_actions_dispatched,
            "total_duration_ms": self.total_duration_ms,
            "planning_budget": dict(self.planning_budget),
            "execution_budget": dict(self.execution_budget),
            "step_records": {k: v.to_dict() for k, v in self.step_records.items()},
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AdaptiveExecutionReport:
        if not isinstance(data, dict):
            return cls(execution_id="", workflow_id="")
        revs = [WorkflowRevision.from_dict(r) for r in (data.get("revisions_applied") or [])]
        decs = [WorkflowReplanningDecision.from_dict(d) for d in (data.get("replanning_decisions") or [])]
        recs = {str(k): WorkflowStepExecutionRecord.from_dict(v) for k, v in (data.get("step_records") or {}).items()}
        return cls(
            execution_id=str(data.get("execution_id", "")),
            workflow_id=str(data.get("workflow_id", "")),
            run_id=str(data.get("run_id", "")),
            final_status=str(data.get("final_status", "inconclusive")),
            termination_reason=str(data.get("termination_reason", "")),
            revisions_applied=revs,
            replanning_decisions=decs,
            completed_steps=list(data.get("completed_steps") or []),
            invalidated_steps=list(data.get("invalidated_steps") or []),
            total_actions_dispatched=int(data.get("total_actions_dispatched", 0)),
            total_duration_ms=float(data.get("total_duration_ms", 0.0)),
            planning_budget=dict(data.get("planning_budget") or {}),
            execution_budget=dict(data.get("execution_budget") or {}),
            step_records=recs,
        )


class StrategyRiskLevel(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class OrchestrationStatus(str, Enum):
    IN_PROGRESS = "in_progress"
    SUCCESS = "success"
    PARTIAL_SUCCESS = "partial_success"
    SAFE_FAILURE = "safe_failure"
    BLOCKED = "blocked"
    QUARANTINED = "quarantined"
    EXHAUSTED = "exhausted"


@dataclass(slots=True)
class StrategyApplicability:
    strategy_id: str
    is_applicable: bool = False
    confidence: float = 0.0
    expected_benefit: float = 0.0
    risk_level: str = StrategyRiskLevel.MEDIUM.value
    estimated_cost: int = 1
    reason: str = ""
    required_evidence: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "strategy_id": self.strategy_id,
            "is_applicable": self.is_applicable,
            "confidence": self.confidence,
            "expected_benefit": self.expected_benefit,
            "risk_level": self.risk_level,
            "estimated_cost": self.estimated_cost,
            "reason": self.reason,
            "required_evidence": list(self.required_evidence),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> StrategyApplicability:
        if not isinstance(data, dict):
            return cls(strategy_id="unknown")
        return cls(
            strategy_id=str(data.get("strategy_id", "unknown")),
            is_applicable=bool(data.get("is_applicable", False)),
            confidence=float(data.get("confidence", 0.0)),
            expected_benefit=float(data.get("expected_benefit", 0.0)),
            risk_level=str(data.get("risk_level", StrategyRiskLevel.MEDIUM.value)),
            estimated_cost=int(data.get("estimated_cost", 1)),
            reason=str(data.get("reason", "")),
            required_evidence=list(data.get("required_evidence") or []),
        )


@dataclass(slots=True)
class CandidateRanking:
    strategy_id: str
    score: float
    rank: int
    risk_level: str
    confidence: float
    estimated_cost: int
    expected_benefit: float
    rationale: str
    is_eligible: bool = True
    ineligibility_reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "strategy_id": self.strategy_id,
            "score": round(self.score, 4),
            "rank": self.rank,
            "risk_level": self.risk_level,
            "confidence": round(self.confidence, 4),
            "estimated_cost": self.estimated_cost,
            "expected_benefit": round(self.expected_benefit, 4),
            "rationale": self.rationale,
            "is_eligible": self.is_eligible,
            "ineligibility_reason": self.ineligibility_reason,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CandidateRanking:
        if not isinstance(data, dict):
            return cls(strategy_id="unknown", score=0.0, rank=999, risk_level="high", confidence=0.0, estimated_cost=999, expected_benefit=0.0, rationale="")
        return cls(
            strategy_id=str(data.get("strategy_id", "unknown")),
            score=float(data.get("score", 0.0)),
            rank=int(data.get("rank", 999)),
            risk_level=str(data.get("risk_level", "medium")),
            confidence=float(data.get("confidence", 0.0)),
            estimated_cost=int(data.get("estimated_cost", 1)),
            expected_benefit=float(data.get("expected_benefit", 0.0)),
            rationale=str(data.get("rationale", "")),
            is_eligible=bool(data.get("is_eligible", True)),
            ineligibility_reason=str(data.get("ineligibility_reason", "")),
        )


@dataclass(slots=True)
class StrategyExecutionAttempt:
    attempt_number: int
    strategy_id: str
    revision_id: str | None = None
    validation_status: str = "pending"
    execution_outcome: str = "pending"
    transition_verification_outcome: str | None = None
    budget_consumed: dict[str, Any] = field(default_factory=dict)
    error_message: str = ""
    duration_ms: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "attempt_number": self.attempt_number,
            "strategy_id": self.strategy_id,
            "revision_id": self.revision_id,
            "validation_status": self.validation_status,
            "execution_outcome": self.execution_outcome,
            "status": self.execution_outcome,
            "transition_verification_outcome": self.transition_verification_outcome,
            "budget_consumed": dict(self.budget_consumed),
            "error_message": self.error_message,
            "duration_ms": self.duration_ms,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> StrategyExecutionAttempt:
        if not isinstance(data, dict):
            return cls(attempt_number=0, strategy_id="unknown")
        return cls(
            attempt_number=int(data.get("attempt_number", 0)),
            strategy_id=str(data.get("strategy_id", "unknown")),
            revision_id=data.get("revision_id"),
            validation_status=str(data.get("validation_status", "pending")),
            execution_outcome=str(data.get("execution_outcome", "pending")),
            transition_verification_outcome=data.get("transition_verification_outcome"),
            budget_consumed=dict(data.get("budget_consumed") or {}),
            error_message=str(data.get("error_message", "")),
            duration_ms=float(data.get("duration_ms", 0.0)),
        )


@dataclass(slots=True)
class WorkflowOrchestrationRecord:
    orchestration_id: str
    execution_id: str
    run_id: str = ""
    workflow_id: str = ""
    current_strategy: str = ""
    status: str = OrchestrationStatus.IN_PROGRESS.value
    deviation: dict[str, Any] = field(default_factory=dict)
    candidate_rankings: list[dict[str, Any]] = field(default_factory=list)
    strategy_history: list[dict[str, Any]] = field(default_factory=list)
    selected_revisions: list[str] = field(default_factory=list)
    final_status: str = ""
    remaining_budget: dict[str, Any] = field(default_factory=dict)
    quarantine_reason: str = ""
    created_at: str = ""
    updated_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "orchestration_id": self.orchestration_id,
            "execution_id": self.execution_id,
            "run_id": self.run_id,
            "workflow_id": self.workflow_id,
            "current_strategy": self.current_strategy,
            "status": self.status,
            "deviation": dict(self.deviation),
            "candidate_rankings": list(self.candidate_rankings),
            "strategy_history": list(self.strategy_history),
            "selected_revisions": list(self.selected_revisions),
            "final_status": self.final_status,
            "remaining_budget": dict(self.remaining_budget),
            "quarantine_reason": self.quarantine_reason,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> WorkflowOrchestrationRecord:
        if not isinstance(data, dict):
            return cls(orchestration_id="", execution_id="")
        return cls(
            orchestration_id=str(data.get("orchestration_id", "")),
            execution_id=str(data.get("execution_id", "")),
            run_id=str(data.get("run_id", "")),
            workflow_id=str(data.get("workflow_id", "")),
            current_strategy=str(data.get("current_strategy", "")),
            status=str(data.get("status", OrchestrationStatus.IN_PROGRESS.value)),
            deviation=dict(data.get("deviation") or {}),
            candidate_rankings=list(data.get("candidate_rankings") or []),
            strategy_history=list(data.get("strategy_history") or []),
            selected_revisions=list(data.get("selected_revisions") or []),
            final_status=str(data.get("final_status", "")),
            remaining_budget=dict(data.get("remaining_budget") or {}),
            quarantine_reason=str(data.get("quarantine_reason", "")),
            created_at=str(data.get("created_at", "")),
            updated_at=str(data.get("updated_at", "")),
        )


@dataclass(slots=True)
class AdaptiveExecutionConfig:
    """Explicit hard budgets and configuration for bounded adaptive execution loop (Phase 6.3)."""
    max_iterations: int = 10
    max_executed_tests: int = 25
    max_attempts_per_signature: int = 2
    max_elapsed_seconds: float = 300.0
    max_browser_actions: int = 150
    max_consecutive_failures: int | None = 5
    max_consecutive_zero_gain: int | None = None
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
        if self.max_consecutive_zero_gain is not None:
            if not isinstance(self.max_consecutive_zero_gain, int) or self.max_consecutive_zero_gain < 1:
                raise ValueError(f"max_consecutive_zero_gain must be a positive integer >= 1 or None, got {self.max_consecutive_zero_gain!r}")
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
            "max_consecutive_zero_gain": self.max_consecutive_zero_gain,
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
            "max_consecutive_zero_gain", "target_coverage_pct", "retry_transient_failures",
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
    run_id: str = ""
    workflow_mode: str = "exploratory"
    # Addresses the agent must not open or request, for example "/admin" or "/reports/*".
    excluded_paths: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.url = validate_target_url(self.url, source="RunRequest.url")
        if isinstance(self.excluded_paths, str):
            self.excluded_paths = [p.strip() for p in self.excluded_paths.replace(",", "\n").splitlines() if p.strip()]
        if not self.run_id or self.run_id == "default":
            self.run_id = f"run_{uuid4().hex[:12]}"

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
        mode = str(payload.get("workflow_mode") or "").strip().lower()
        if not mode:
            if payload.get("autonomous") or payload.get("autonomous_mode"):
                mode = "autonomous"
            else:
                mode = "exploratory"
        if mode not in ("exploratory", "autonomous"):
            mode = "exploratory"
        payload["workflow_mode"] = mode
        # Filter unknown keys so old JSON payloads stay compatible with new fields
        known: set[str] = set(cls.__dataclass_fields__.keys())
        payload = {k: v for k, v in payload.items() if k in known}
        return cls(**payload)

    @classmethod
    def from_input(cls, data: Any) -> "RunRequest":
        """Like ``from_dict``, for what a person or another program wrote.

        A value of the wrong kind is refused with ``ValueError``: the text "false" would count as a permission, and a
        text where a number belongs would only fail in the middle of the run.
        """
        if not isinstance(data, dict):
            raise ValueError("A test request must be an object with fields such as 'url'.")
        data = {name: value for name, value in data.items() if value is not None}  # as if it had been left out
        for name, spec in cls.__dataclass_fields__.items():
            if name in data:
                _check_kind(name, data[name], spec.type)
        for role in data.get("role_accounts", []):
            _check_kind("credentials", role.get("credentials") or {}, "Credentials")
            _check_kind("api_headers", role.get("api_headers") or {}, "dict[str, str]")
        for workflow in data.get("workflow_definitions", []):
            _check_kind("steps", workflow.get("steps") or [], "list[WorkflowStep]")
            _check_kind("destructive", workflow.get("destructive", False), "bool")
        return cls.from_dict(data)

    def secrets(self) -> Secrets:
        """What a run is told in confidence. It must not appear in anything the run leaves behind."""
        typed = [step.value for workflow in self.workflow_definitions for step in workflow.steps if _HOLDS_A_SECRET.search(step.selector)]
        return Secrets([self.credentials.password, *(role.credentials.password for role in self.role_accounts), *typed, *confidential_headers(self.api_headers, *(role.api_headers for role in self.role_accounts))])


def public_request(request: dict[str, Any]) -> dict[str, Any]:
    """The request as everybody may see it who can open the results: header names and webhook hosts, but not their values and paths."""
    shown = {**request}
    for name in ("api_headers", "role_accounts", "workflow_definitions"):
        shown[name] = _without_secret_values(request.get(name), name == "api_headers")
    if isinstance(request.get("notification_webhooks"), list):
        shown["notification_webhooks"] = [without_path(url) for url in request["notification_webhooks"]]
    if request.get("jira_webhook_url"):
        shown["jira_webhook_url"] = without_path(request["jira_webhook_url"])
    return redact_dict({name: value for name, value in shown.items() if name in request})


def _without_secret_values(node: Any, is_headers: bool = False) -> Any:
    """Accounts and planned steps without the values of their headers and of what they type into password fields."""
    if isinstance(node, list):
        return [_without_secret_values(entry) for entry in node]
    if not isinstance(node, dict):
        return node
    if is_headers:
        return dict.fromkeys(node, REDACTED)
    shown = {key: _without_secret_values(value, key == "api_headers") for key, value in node.items()}
    if shown.get("value") and _HOLDS_A_SECRET.search(str(node.get("selector", ""))):
        shown["value"] = REDACTED
    return shown


_HOLDS_A_SECRET = re.compile(r"(?i)passw|passphrase|passcode|secret|token|\botp\b|\bpin\b")
_KINDS: dict[str, tuple[tuple[type, ...], str]] = {
    "bool": ((bool,), "true or false"), "int": ((int,), "a whole number"), "float": ((int, float), "a number"), "str": ((str,), "a text"), "list": ((list,), "a list"),
}


def _check_kind(name: str, value: Any, declared: str) -> None:
    """Compare a value from outside with the type a field was declared with, for example ``list[str]``."""
    kind, _, inner = declared.replace(" | None", "").partition("[")
    accepted, words = _KINDS.get(kind, ((dict,), "an object"))
    if name == "excluded_paths" and isinstance(value, str):  # one address per line
        return
    if not isinstance(value, accepted) or (isinstance(value, bool) and bool not in accepted):
        raise ValueError(f"'{name}' must be {words}")
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError(f"'{name}' must be a number")
    if kind == "list":
        texts = inner == "str]"
        if any(not isinstance(entry, str if texts else dict) for entry in value):
            raise ValueError(f"'{name}' must be a list of {'texts' if texts else 'objects'}")
    elif name in ("api_headers", "credentials") and any(not isinstance(entry, (str, type(None))) for entry in value.values()):
        raise ValueError(f"'{name}' must be an object with texts")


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
    auth_status: str = "anonymous"
    transition_verifications: list[TransitionVerificationResult] = field(default_factory=list)
    run_id: str = ""
    retry_count: int = 0
    execution_id: str = ""
    sequence_idx: int | None = None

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
            "transition_verifications": [
                tv.to_dict() if hasattr(tv, "to_dict") else tv
                for tv in self.transition_verifications
            ],
            "discovered_pages": [
                {
                    "url": getattr(p, "url", ""),
                    "title": getattr(p, "title", ""),
                    "status": getattr(p, "status", None),
                    "interactive_elements": list(getattr(p, "interactive_elements", []) or []),
                }
                for p in self.discovered_pages
            ],
            "run_id": self.run_id,
            "retry_count": self.retry_count,
            "execution_id": self.execution_id,
            "sequence_idx": self.sequence_idx,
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
        raw_tv = data.get("transition_verifications") or []
        transition_verifications = [
            TransitionVerificationResult.from_dict(tv) if isinstance(tv, dict) else tv
            for tv in raw_tv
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
            transition_verifications=transition_verifications,
            discovered_pages=discovered_pages,
            run_id=str(data.get("run_id", "") or ""),
            retry_count=int(data.get("retry_count", 0) or 0),
            execution_id=str(data.get("execution_id", "") or ""),
            sequence_idx=data.get("sequence_idx"),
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
    execution_id: str = ""
    retry_count: int = 0
    transition_verifications: list[TransitionVerificationResult] = field(default_factory=list)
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
            "execution_id": self.execution_id,
            "retry_count": self.retry_count,
            "transition_verifications": [tv.to_dict() if hasattr(tv, "to_dict") else tv for tv in self.transition_verifications],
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
        raw_tv = data.get("transition_verifications") or []
        transition_verifications = [
            TransitionVerificationResult.from_dict(item) if isinstance(item, dict) else item
            for item in raw_tv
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
            execution_id=str(data.get("execution_id", "") or ""),
            retry_count=int(data.get("retry_count", 0) or 0),
            transition_verifications=transition_verifications,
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
        tvs = list(getattr(test_case, "transition_verifications", []) or [])
        exec_id = getattr(test_case, "execution_id", "") or ""
        ret_cnt = int(getattr(test_case, "retry_count", 0) or 0)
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
            execution_id=exec_id,
            retry_count=ret_cnt,
            transition_verifications=tvs,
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
    context_flags: list[str] = field(default_factory=list)
    auth_status: str = "unknown"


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
class ApplicationState:
    url: str
    auth_status: str = "unknown"  # anonymous, authenticated, session_expired, unknown
    context_flags: list[str] = field(default_factory=list)
    state_fingerprint: str = ""
    evidence: list[str] = field(default_factory=list)
    confidence: float = 0.0
    verification_status: str = "unverified"  # unverified, verified, expired, conflicting

    def to_dict(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "auth_status": self.auth_status,
            "context_flags": list(self.context_flags),
            "state_fingerprint": self.state_fingerprint,
            "evidence": list(self.evidence),
            "confidence": self.confidence,
            "verification_status": self.verification_status,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ApplicationState":
        if not isinstance(data, dict):
            return cls(url="")
        return cls(
            url=str(data.get("url", "")),
            auth_status=str(data.get("auth_status", "unknown")),
            context_flags=list(data.get("context_flags") or []),
            state_fingerprint=str(data.get("state_fingerprint", "")),
            evidence=list(data.get("evidence") or []),
            confidence=float(data.get("confidence", 0.0) or 0.0),
            verification_status=str(data.get("verification_status", "unverified")),
        )

_instants = threading.Lock()
_last_instant = datetime.min.replace(tzinfo=timezone.utc)


def _new_instant() -> str:
    """The time now, but never twice the same: attempts are put in order by it, and before Python 3.13 the clock of Windows stands still for up to 16 ms."""
    global _last_instant
    with _instants:
        now = datetime.now(timezone.utc)
        if timedelta(0) <= _last_instant - now < timedelta(seconds=1):  # a clock that was set back is followed
            now = _last_instant + timedelta(microseconds=1)
        _last_instant = now
    return now.isoformat()


@dataclass(slots=True)
class TransitionVerificationResult:
    source_state: str
    action_type: str
    action_selector: str = ""
    target_state: str = ""
    status: str = "inconclusive"  # verified, failed, blocked, inconclusive, unexpected_transition, untested
    confidence: float = 0.0
    expected_postconditions: list[str] = field(default_factory=list)
    observed_postconditions: list[str] = field(default_factory=list)
    evidence: list[str] = field(default_factory=list)
    reason: str = ""
    timestamp: str = field(default_factory=_new_instant)
    step_index: int | None = None
    transition_id: str = ""
    attempt_id: str = ""
    retry_count: int = 0
    run_id: str = ""
    execution_id: str = ""
    sequence_idx: int | None = None

    def __post_init__(self) -> None:
        if self.attempt_id and not self.transition_id:
            self.transition_id = self.attempt_id
        elif self.transition_id and not self.attempt_id:
            self.attempt_id = self.transition_id

    @property
    def action(self) -> str:
        return self.action_type

    @property
    def selector(self) -> str:
        return self.action_selector

    @property
    def failure_reason(self) -> str:
        return self.reason

    @property
    def source_state_id(self) -> str:
        return self.source_state

    @property
    def destination_state_id(self) -> str:
        return self.target_state

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_state": self.source_state,
            "target_state": self.target_state,
            "action_type": self.action_type,
            "action_selector": self.action_selector,
            "status": self.status,
            "confidence": self.confidence,
            "expected_postconditions": list(self.expected_postconditions),
            "observed_postconditions": list(self.observed_postconditions),
            "evidence": list(self.evidence),
            "reason": self.reason,
            "timestamp": self.timestamp,
            "step_index": self.step_index,
            "transition_id": self.transition_id,
            "attempt_id": self.attempt_id,
            "retry_count": self.retry_count,
            "run_id": self.run_id,
            "execution_id": self.execution_id,
            "sequence_idx": self.sequence_idx,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TransitionVerificationResult":
        if not isinstance(data, dict):
            return cls(source_state="", action_type="")
        att_id = str(data.get("attempt_id") or data.get("transition_id") or "")
        return cls(
            source_state=str(data.get("source_state") or data.get("source_state_id") or ""),
            target_state=str(data.get("target_state") or data.get("destination_state_id") or ""),
            action_type=str(data.get("action_type") or data.get("action") or ""),
            action_selector=str(data.get("action_selector") or data.get("selector") or ""),
            status=str(data.get("status", "inconclusive")),
            confidence=float(data.get("confidence", 0.0) or 0.0),
            expected_postconditions=list(data.get("expected_postconditions") or []),
            observed_postconditions=list(data.get("observed_postconditions") or []),
            evidence=list(data.get("evidence") or []),
            reason=str(data.get("reason") or data.get("failure_reason") or ""),
            timestamp=str(data.get("timestamp", "")),
            step_index=data.get("step_index"),
            transition_id=att_id,
            attempt_id=att_id,
            retry_count=int(data.get("retry_count", 0) or 0),
            run_id=str(data.get("run_id", "") or ""),
            execution_id=str(data.get("execution_id", "") or ""),
            sequence_idx=data.get("sequence_idx"),
        )


@dataclass(slots=True)
class InteractionNode:
    id: str
    url: str
    title: str = ""
    discovered: bool = True
    visited: bool = False
    interactive_elements: list[dict[str, Any]] = field(default_factory=list)
    evidence_sources: list[str] = field(default_factory=list)
    auth_status: str = "unknown"
    state_fingerprint: str = ""
    context_flags: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "url": self.url,
            "title": self.title,
            "discovered": self.discovered,
            "visited": self.visited,
            "interactive_elements": self.interactive_elements,
            "evidence_sources": list(self.evidence_sources),
            "auth_status": self.auth_status,
            "state_fingerprint": self.state_fingerprint,
            "context_flags": list(self.context_flags),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "InteractionNode":
        if not isinstance(data, dict):
            return cls(id="", url="")
        return cls(
            id=str(data.get("id", "")),
            url=str(data.get("url", "")),
            title=str(data.get("title", "")),
            discovered=bool(data.get("discovered", True)),
            visited=bool(data.get("visited", False)),
            interactive_elements=list(data.get("interactive_elements") or []),
            evidence_sources=list(data.get("evidence_sources") or []),
            auth_status=str(data.get("auth_status") or "unknown"),
            state_fingerprint=str(data.get("state_fingerprint", "")),
            context_flags=list(data.get("context_flags") or []),
        )


class TimestampClassification(str, Enum):
    AWARE_UTC = "aware_utc"
    NAIVE_UTC_CONTRACT = "naive_utc_contract"
    AMBIGUOUS_NAIVE = "ambiguous_naive"
    MISSING = "missing"
    MALFORMED = "malformed"


def classify_timestamp(ts: Any, trusted_utc: bool | None = None) -> tuple[TimestampClassification, datetime | None]:
    """Classify and normalize an attempt timestamp.
    
    Classes:
    - AWARE_UTC: Timezone-aware timestamp (or Unix epoch), normalized to UTC.
    - NAIVE_UTC_CONTRACT: Naive timestamp adhering to ISO format with verified UTC generation contract.
    - AMBIGUOUS_NAIVE: Naive timestamp without verified UTC producer provenance.
    - MISSING: None or empty string.
    - MALFORMED: String or value that cannot be parsed into a datetime.

    UTC Producer Contract:
    To be considered NAIVE_UTC_CONTRACT, the caller or producer must explicitly certify
    `trusted_utc=True`, asserting that the naive datetime string was generated in UTC.
    Without this explicit assertion, naive timestamps default to AMBIGUOUS_NAIVE to prevent
    historical timestamps recorded in local server time from reordering UTC history.
    """
    if ts is None:
        return TimestampClassification.MISSING, None

    if isinstance(ts, datetime):
        if ts.tzinfo is not None and ts.tzinfo.utcoffset(ts) is not None:
            return TimestampClassification.AWARE_UTC, ts.astimezone(timezone.utc)
        if trusted_utc is True:
            return TimestampClassification.NAIVE_UTC_CONTRACT, ts.replace(tzinfo=timezone.utc)
        return TimestampClassification.AMBIGUOUS_NAIVE, ts.replace(tzinfo=timezone.utc)

    if isinstance(ts, (int, float)):
        try:
            return TimestampClassification.AWARE_UTC, datetime.fromtimestamp(ts, tz=timezone.utc)
        except Exception:
            return TimestampClassification.MALFORMED, None

    if isinstance(ts, str):
        cleaned = ts.strip()
        if not cleaned:
            return TimestampClassification.MISSING, None

        # Try ISO format
        try:
            dt = datetime.fromisoformat(cleaned)
            if dt.tzinfo is not None and dt.tzinfo.utcoffset(dt) is not None:
                return TimestampClassification.AWARE_UTC, dt.astimezone(timezone.utc)
            elif trusted_utc is True:
                return TimestampClassification.NAIVE_UTC_CONTRACT, dt.replace(tzinfo=timezone.utc)
            else:
                return TimestampClassification.AMBIGUOUS_NAIVE, dt.replace(tzinfo=timezone.utc)
        except Exception:
            pass

        # Try common SQL format: YYYY-MM-DD HH:MM:SS
        try:
            dt = datetime.strptime(cleaned, "%Y-%m-%d %H:%M:%S")
            if trusted_utc is True:
                return TimestampClassification.NAIVE_UTC_CONTRACT, dt.replace(tzinfo=timezone.utc)
            else:
                return TimestampClassification.AMBIGUOUS_NAIVE, dt.replace(tzinfo=timezone.utc)
        except Exception:
            pass

        return TimestampClassification.MALFORMED, None

    return TimestampClassification.MALFORMED, None


def parse_iso_utc(ts: Any) -> datetime | None:
    """Helper returning UTC datetime for valid aware/naive timestamps, or None."""
    _, dt = classify_timestamp(ts)
    return dt


@dataclass(slots=True)
class InteractionEdge:
    id: str
    source: str
    target: str
    trigger_action: str = "navigate"
    trigger_element: str = ""
    trigger_label: str = ""
    status: str = "observed"  # observed, attempted, verified, failed, blocked, inconclusive, unexpected_transition
    evidence: str = ""
    source_state: str = ""
    target_state: str = ""
    expected_postcondition: str = ""
    history: list[dict[str, Any]] = field(default_factory=list)
    total_attempts: int = 0
    successful_attempts: int = 0
    failed_attempts: int = 0
    inconclusive_attempts: int = 0
    blocked_attempts: int = 0
    unexpected_attempts: int = 0
    latest_outcome: str = "untested"
    success_rate: float = 0.0
    chronology_certainty: str = "established"  # established, legacy_persisted, ambiguous_mixed, ambiguous_instant

    def record_attempt(self, attempt: dict[str, Any]) -> None:
        """Record an execution attempt and update latest outcome and aggregate stats.
        
        Preserves deterministic ordering, exposes temporal ambiguity, and prevents duplicate records.
        """
        att_dict = dict(attempt)
        att_id = str(att_dict.get("attempt_id") or "")
        att_trusted_utc = att_dict.get("trusted_utc")
        att_ts = att_dict.get("timestamp")
        att_ts_type, att_dt = classify_timestamp(att_ts, trusted_utc=att_trusted_utc)
        att_run = str(att_dict.get("run_id") or "")
        att_test = str(att_dict.get("test_id") or "")
        att_step = att_dict.get("step_index") if att_dict.get("step_index") is not None else att_dict.get("step_id")
        att_retry = att_dict.get("retry_count") if att_dict.get("retry_count") is not None else att_dict.get("retry_idx")
        att_action = str(att_dict.get("action") or "")
        att_sel = str(att_dict.get("selector") or "")
        att_exec_id = str(att_dict.get("execution_id") or "")

        if not att_id and att_test and att_step is not None:
            r_cnt = int(att_retry or 0)
            prefix = f"{att_run}_{att_test}" if att_run else att_test
            att_id = f"{prefix}_retry_{r_cnt}_step_{att_step}" if r_cnt > 0 else f"{prefix}_step_{att_step}"
            att_dict["attempt_id"] = att_id

        # Canonical deduplication check
        for existing in self.history:
            ex_id = str(existing.get("attempt_id") or "")
            ex_run = str(existing.get("run_id") or "")
            ex_test = str(existing.get("test_id") or "")
            ex_step = existing.get("step_index") if existing.get("step_index") is not None else existing.get("step_id")
            ex_retry = existing.get("retry_count") if existing.get("retry_count") is not None else existing.get("retry_idx")
            ex_action = str(existing.get("action") or "")
            ex_sel = str(existing.get("selector") or "")
            ex_exec_id = str(existing.get("execution_id") or "")
            ex_trusted_utc = existing.get("trusted_utc")
            ex_ts_type, ex_dt = classify_timestamp(existing.get("timestamp"), trusted_utc=ex_trusted_utc)

            # 1. Scoped Attempt ID check
            if att_id and ex_id and att_id == ex_id:
                same_scope = (not att_run or not ex_run or att_run == ex_run) and (not att_test or not ex_test or att_test == ex_test)
                if same_scope:
                    # Status update to an existing attempt
                    if att_dict.get("status") and att_dict.get("status") != existing.get("status"):
                        existing["status"] = att_dict["status"]
                    if att_dict.get("evidence") and not existing.get("evidence"):
                        existing["evidence"] = att_dict["evidence"]
                    self._recalculate_aggregates()
                    return

            # 2. Execution identity matching
            if att_exec_id and ex_exec_id and att_exec_id != ex_exec_id:
                # Distinct execution IDs belong to separate executions -> do not deduplicate
                continue

            if att_run and ex_run == att_run and att_test and ex_test == att_test:
                # Different step indices -> separate actions in same test
                if att_step is not None or ex_step is not None:
                    if att_step != ex_step:
                        continue
                # Different retry counts -> separate retries
                if att_retry is not None or ex_retry is not None:
                    if att_retry != ex_retry:
                        continue
                # Different actions -> separate actions in same test
                if (att_action or ex_action) and att_action != ex_action:
                    continue
                # Different selectors -> separate actions in same test
                if (att_sel or ex_sel) and att_sel != ex_sel:
                    continue

                # Timestamp matching
                if att_dt is not None and ex_dt is not None:
                    if att_dt == ex_dt:
                        # Exact same attempt re-recorded
                        if att_dict.get("status") and att_dict.get("status") != existing.get("status"):
                            existing["status"] = att_dict["status"]
                        self._recalculate_aggregates()
                        return
                    else:
                        continue
                elif not att_ts and not existing.get("timestamp"):
                    # Both untimestamped: deduplicate only if explicit step_index or attempt_id was matching
                    if att_step is not None and ex_step is not None and att_step == ex_step:
                        if att_dict.get("status") and att_dict.get("status") != existing.get("status"):
                            existing["status"] = att_dict["status"]
                        self._recalculate_aggregates()
                        return

        self.history.append(att_dict)
        self._recalculate_aggregates()

    def _recalculate_aggregates(self) -> None:
        """Deterministically sort history and recalculate outcome, counts, and chronology certainty."""
        if not self.history:
            self.total_attempts = 0
            self.latest_outcome = "untested"
            self.status = "untested"
            self.success_rate = 0.0
            self.chronology_certainty = "established"
            return

        # Classify timestamps across history
        classified = [classify_timestamp(h.get("timestamp"), trusted_utc=h.get("trusted_utc")) for h in self.history]
        all_malformed = bool(classified) and all(c[0] == TimestampClassification.MALFORMED for c in classified)
        has_ambiguous_naive = any(c[0] == TimestampClassification.AMBIGUOUS_NAIVE for c in classified)
        has_valid_ts = any(c[0] in (TimestampClassification.AWARE_UTC, TimestampClassification.NAIVE_UTC_CONTRACT) for c in classified)
        all_valid_ts = all(c[0] in (TimestampClassification.AWARE_UTC, TimestampClassification.NAIVE_UTC_CONTRACT) for c in classified)
        none_valid_ts = not has_valid_ts and not has_ambiguous_naive
        is_mixed = has_valid_ts and not all_valid_ts

        # Detect cross-run legacy records
        runs = {str(h.get("run_id") or "") for h in self.history if str(h.get("run_id") or "")}
        is_cross_run_legacy = none_valid_ts and len(runs) > 1

        # Deterministic sorting
        indexed = list(enumerate(self.history))

        if none_valid_ts and not is_cross_run_legacy:
            # Single-run or untracked legacy records
            all_have_seq = all(isinstance(a.get("sequence_idx"), int) for _, a in indexed)
            if all_have_seq:
                indexed.sort(key=lambda entry: entry[1]["sequence_idx"])
            # If sequence_idx is absent on any record, preserve arrival order (entry[0])
        else:
            # Timestamped, mixed, or cross-run: sort by validity and datetime, with deterministic tie-breaking
            def _sort_key(entry: tuple[int, dict[str, Any]]):
                idx, a = entry
                ts_type, dt = classify_timestamp(a.get("timestamp"), trusted_utc=a.get("trusted_utc"))
                has_dt = 1 if dt is not None else 0
                valid_dt = dt if dt is not None else datetime.min.replace(tzinfo=timezone.utc)
                run = str(a.get("run_id") or "")
                test = str(a.get("test_id") or "")
                step_val = a.get("step_index") if a.get("step_index") is not None else a.get("step_id")
                try:
                    step_num = int(step_val) if step_val is not None else -1
                except (ValueError, TypeError):
                    step_num = -1
                retry_val = a.get("retry_count") if a.get("retry_count") is not None else a.get("retry_idx")
                try:
                    retry_num = int(retry_val) if retry_val is not None else -1
                except (ValueError, TypeError):
                    retry_num = -1
                action = str(a.get("action") or "")
                selector = str(a.get("selector") or "")
                att_id_str = str(a.get("attempt_id") or "")
                seq_val = a.get("sequence_idx")
                seq_num = seq_val if isinstance(seq_val, int) else idx
                return (has_dt, valid_dt, run, test, step_num, retry_num, action, selector, att_id_str, seq_num)
            indexed.sort(key=_sort_key)

        self.history = [a for _, a in indexed]

        self.total_attempts = len(self.history)
        self.successful_attempts = sum(1 for a in self.history if a.get("status") == "verified")
        self.failed_attempts = sum(1 for a in self.history if a.get("status") == "failed")
        self.inconclusive_attempts = sum(1 for a in self.history if a.get("status") == "inconclusive")
        self.blocked_attempts = sum(1 for a in self.history if a.get("status") == "blocked")
        self.unexpected_attempts = sum(1 for a in self.history if a.get("status") == "unexpected_transition")

        if self.total_attempts > 0:
            self.success_rate = round((self.successful_attempts / self.total_attempts) * 100.0, 1)
        else:
            self.success_rate = 0.0

        # Outcome and Chronology Certainty resolution
        if all_malformed:
            self.chronology_certainty = "all_malformed"
            self.latest_outcome = "inconclusive"
            self.status = "inconclusive"
            self.evidence = "Chronology cannot be established: all attempt timestamps are malformed"
        elif has_ambiguous_naive:
            self.chronology_certainty = "ambiguous_naive"
            self.latest_outcome = "inconclusive"
            self.status = "inconclusive"
            self.evidence = "Temporal ordering ambiguity: edge contains naive timestamps without verified UTC provenance"
        elif is_cross_run_legacy:
            self.chronology_certainty = "ambiguous_cross_run"
            self.latest_outcome = "inconclusive"
            self.status = "inconclusive"
            self.evidence = "Cross-run temporal ambiguity: legacy records originate from multiple runs without valid timestamps"
        elif is_mixed:
            self.chronology_certainty = "ambiguous_mixed"
            self.latest_outcome = "inconclusive"
            self.status = "inconclusive"
            self.evidence = "Temporal ordering ambiguity: edge contains mixed timestamped and untimestamped execution attempts; cannot establish definitive latest outcome"
        elif none_valid_ts:
            # Single-run legacy records
            has_persisted_seq = (len(self.history) == 1) or all(isinstance(h.get("sequence_idx"), int) for h in self.history)
            if has_persisted_seq:
                self.chronology_certainty = "legacy_persisted"
                latest_attempt = self.history[-1]
                status = str(latest_attempt.get("status", "untested"))
                self.latest_outcome = status
                self.status = status
                if latest_attempt.get("evidence"):
                    ev = latest_attempt["evidence"]
                    self.evidence = "; ".join(ev) if isinstance(ev, list) else str(ev)
            else:
                self.chronology_certainty = "ambiguous_legacy"
                self.latest_outcome = "inconclusive"
                self.status = "inconclusive"
                self.evidence = "Temporal ordering ambiguity: legacy records lack persisted execution sequence numbers"
        else:
            # All records have valid timestamps
            latest_attempt = self.history[-1]
            _, latest_dt = classify_timestamp(latest_attempt.get("timestamp"), trusted_utc=latest_attempt.get("trusted_utc"))

            # Check if multiple attempts occurred at the identical latest instant
            latest_instant_attempts = [
                a for a in self.history
                if classify_timestamp(a.get("timestamp"), trusted_utc=a.get("trusted_utc"))[1] == latest_dt
            ]
            if len(latest_instant_attempts) > 1:
                statuses = {str(a.get("status", "")) for a in latest_instant_attempts}
                if len(statuses) > 1:
                    self.chronology_certainty = "ambiguous_instant"
                    self.latest_outcome = "inconclusive"
                    self.status = "inconclusive"
                    self.evidence = "Ambiguous chronological ordering: conflicting outcomes observed at identical timestamp"
                else:
                    self.chronology_certainty = "established"
                    status = str(latest_attempt.get("status", "untested"))
                    self.latest_outcome = status
                    self.status = status
                    if latest_attempt.get("evidence"):
                        ev = latest_attempt["evidence"]
                        self.evidence = "; ".join(ev) if isinstance(ev, list) else str(ev)
            else:
                self.chronology_certainty = "established"
                status = str(latest_attempt.get("status", "untested"))
                self.latest_outcome = status
                self.status = status
                if latest_attempt.get("evidence"):
                    ev = latest_attempt["evidence"]
                    self.evidence = "; ".join(ev) if isinstance(ev, list) else str(ev)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "source": self.source,
            "target": self.target,
            "trigger_action": self.trigger_action,
            "trigger_element": self.trigger_element,
            "trigger_label": self.trigger_label,
            "status": self.status,
            "evidence": self.evidence,
            "source_state": self.source_state,
            "target_state": self.target_state,
            "expected_postcondition": self.expected_postcondition,
            "history": list(self.history),
            "total_attempts": self.total_attempts,
            "successful_attempts": self.successful_attempts,
            "failed_attempts": self.failed_attempts,
            "inconclusive_attempts": self.inconclusive_attempts,
            "blocked_attempts": self.blocked_attempts,
            "unexpected_attempts": self.unexpected_attempts,
            "latest_outcome": self.latest_outcome,
            "success_rate": self.success_rate,
            "chronology_certainty": self.chronology_certainty,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "InteractionEdge":
        if not isinstance(data, dict):
            return cls(id="", source="", target="")
        hist = list(data.get("history") or [])
        tot = int(data.get("total_attempts", len(hist)))
        succ = int(data.get("successful_attempts", sum(1 for a in hist if a.get("status") == "verified")))
        fail = int(data.get("failed_attempts", sum(1 for a in hist if a.get("status") == "failed")))
        inconc = int(data.get("inconclusive_attempts", sum(1 for a in hist if a.get("status") == "inconclusive")))
        block = int(data.get("blocked_attempts", sum(1 for a in hist if a.get("status") == "blocked")))
        unexp = int(data.get("unexpected_attempts", sum(1 for a in hist if a.get("status") == "unexpected_transition")))
        stat = str(data.get("status", "observed"))
        latest = str(data.get("latest_outcome", stat))
        rate = float(data.get("success_rate", round((succ / tot * 100.0), 1) if tot > 0 else 0.0))
        cert = str(data.get("chronology_certainty", "established"))
        return cls(
            id=str(data.get("id", "")),
            source=str(data.get("source", "")),
            target=str(data.get("target", "")),
            trigger_action=str(data.get("trigger_action", "navigate")),
            trigger_element=str(data.get("trigger_element", "")),
            trigger_label=str(data.get("trigger_label", "")),
            status=stat,
            evidence=str(data.get("evidence", "")),
            source_state=str(data.get("source_state", "")),
            target_state=str(data.get("target_state", "")),
            expected_postcondition=str(data.get("expected_postcondition", "")),
            history=hist,
            total_attempts=tot,
            successful_attempts=succ,
            failed_attempts=fail,
            inconclusive_attempts=inconc,
            blocked_attempts=block,
            unexpected_attempts=unexp,
            latest_outcome=latest,
            success_rate=rate,
            chronology_certainty=cert,
        )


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
    discovered_pages: int | list[str] = 0
    visited_pages: int | list[str] = 0
    page_coverage_pct: float = 0.0
    observed_interactive_elements: int = 0
    exercised_interactive_elements: int = 0
    element_coverage_pct: float = 0.0
    discovered_transitions: int = 0
    attempted_transitions: int = 0
    verified_transitions: int = 0
    failed_transitions: int = 0
    blocked_transitions: int = 0
    inconclusive_transitions: int = 0
    unexpected_transitions: int = 0
    untested_transitions: int = 0
    transition_coverage_pct: float = 0.0
    transition_verification_rate_pct: float = 0.0
    transition_verifications: list[dict[str, Any]] = field(default_factory=list)
    total_execution_attempts: int = 0
    historical_successful_attempts: int = 0
    historical_failed_attempts: int = 0
    historical_inconclusive_attempts: int = 0
    historical_transition_success_rate_pct: float = 0.0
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

    def to_dict(self) -> dict[str, Any]:
        return {
            "discovered_pages": list(self.discovered_pages) if isinstance(self.discovered_pages, (list, tuple, set)) else self.discovered_pages,
            "visited_pages": list(self.visited_pages) if isinstance(self.visited_pages, (list, tuple, set)) else self.visited_pages,
            "page_coverage_pct": self.page_coverage_pct,
            "observed_interactive_elements": self.observed_interactive_elements,
            "exercised_interactive_elements": self.exercised_interactive_elements,
            "element_coverage_pct": self.element_coverage_pct,
            "discovered_transitions": self.discovered_transitions,
            "attempted_transitions": self.attempted_transitions,
            "verified_transitions": self.verified_transitions,
            "failed_transitions": self.failed_transitions,
            "blocked_transitions": self.blocked_transitions,
            "inconclusive_transitions": self.inconclusive_transitions,
            "unexpected_transitions": self.unexpected_transitions,
            "untested_transitions": self.untested_transitions,
            "transition_coverage_pct": self.transition_coverage_pct,
            "transition_verification_rate_pct": self.transition_verification_rate_pct,
            "transition_verifications": list(self.transition_verifications),
            "total_execution_attempts": self.total_execution_attempts,
            "historical_successful_attempts": self.historical_successful_attempts,
            "historical_failed_attempts": self.historical_failed_attempts,
            "historical_inconclusive_attempts": self.historical_inconclusive_attempts,
            "historical_transition_success_rate_pct": self.historical_transition_success_rate_pct,
            "assertions_executed": self.assertions_executed,
            "assertions_passed": self.assertions_passed,
            "assertions_failed": self.assertions_failed,
            "assertions_skipped": self.assertions_skipped,
            "assertions_blocked": self.assertions_blocked,
            "infrastructure_errors": self.infrastructure_errors,
            "assertion_pass_rate_pct": self.assertion_pass_rate_pct,
            "interaction_nodes": list(self.interaction_nodes),
            "interaction_edges": list(self.interaction_edges),
            "gaps": list(self.gaps),
            "recommended_tests": list(self.recommended_tests),
            "incremental_gains": list(self.incremental_gains),
            "summary": dict(self.summary),
        }


@dataclass(slots=True)
class RunResult:
    request: RunRequest
    run_id: str = ""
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
    execution_id: str = ""
    workflow_mode: str = "exploratory"

    def __post_init__(self) -> None:
        if self.request and hasattr(self.request, "workflow_mode"):
            self.workflow_mode = self.request.workflow_mode
        if self.request and getattr(self.request, "run_id", "") and (not self.run_id or self.run_id == "default"):
            self.run_id = self.request.run_id
        elif self.request and not getattr(self.request, "run_id", "") and self.run_id:
            try:
                self.request.run_id = self.run_id
            except Exception:
                pass
        if not self.run_id or self.run_id == "default":
            self.run_id = f"run_{uuid4().hex[:12]}"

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
        payload["request"] = public_request(payload["request"])
        # Deep-redact sensitive keys, tokens, and cookie values
        payload = redact_dict(payload)
        return payload

    def forget_secrets(self) -> None:
        """Take the confidential values of the request out of everything that was recorded about the run."""
        user, secrets = self.request.credentials.username, self.request.secrets()
        for action in (action for case in self.test_cases for action in case.actions if not isinstance(action, dict)):
            if user and user in str(action.value):
                action.value = REDACTED
        for name in self.__dataclass_fields__:
            if name != "request":
                setattr(self, name, secrets.remove_within(getattr(self, name)))

    @property
    def artifact_dir(self) -> Path:
        return Path(self.output_dir) / self.run_id
