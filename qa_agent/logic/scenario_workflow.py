"""Builds the DAG workflow behind a scenario, one described step at a time."""
from __future__ import annotations

import re
from typing import Any

from qa_agent.core.models import (
    FunctionalAction,
    ReadOnlyAssurance,
    SideEffectClassification,
    StepCondition,
    SynthesizedWorkflow,
    SynthesizedWorkflowStep,
    WorkflowStepType,
)
from qa_agent.core.site_models import ElementDescriptor, PageUnderstanding

EPHEMERAL = SideEffectClassification.EPHEMERAL_UI.value
QUERY = SideEffectClassification.READ_ONLY_QUERY.value
LOCATION = SideEffectClassification.LOCATION_CHANGE.value
MUTATION = SideEffectClassification.PERSISTENT_MUTATION.value
_CONFIRMED = ReadOnlyAssurance.CONFIRMED_READ_ONLY.value
_CANDIDATE = ReadOnlyAssurance.CANDIDATE_READ_ONLY.value

# Marks steps that only bring the application into position. Recovery may reach the same position
# another way; steps under test must succeed as written.
SETUP = "setup"
SUBJECT = "subject"


def expect(kind: str, target: str = "", value: Any = True, note: str = "", timeout_ms: int = 4000) -> StepCondition:
    return StepCondition(kind, target, value, note, timeout_ms)


class WorkflowDraft:
    """Accumulates steps; every step depends on the previous one unless told otherwise."""

    def __init__(self, workflow_id: str, name: str, objective: str, category: str, page: PageUnderstanding, requires_auth: bool = False) -> None:
        self.page = page
        self.requires_auth = requires_auth
        self.steps: dict[str, SynthesizedWorkflowStep] = {}
        self.workflow = SynthesizedWorkflow(
            workflow_id=workflow_id, name=name, description=objective, objective=objective, category=category, target_capabilities=[category],
            provenance="site_scenario", relevant_routes=[page.url], expected_final_objective=objective,
        )
        self.last = ""
        self.elements: list[str] = []

    def _add(self, step: SynthesizedWorkflowStep, after: str | None) -> str:
        parent = self.last if after is None else after
        step.prerequisites = [parent] if parent else []
        step.requires_state_transition = False
        step.requires_auth = self.requires_auth
        self.steps[step.step_id] = step
        self.last = step.step_id
        return step.step_id

    def _next_id(self, label: str) -> str:
        slug = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")[:28] or "step"
        return f"s{len(self.steps) + 1:02d}_{slug}"

    def open(self, url: str = "", healthy: bool = True) -> str:
        """Navigate to the page the scenario starts from."""
        url = url or self.page.url
        conditions = [expect("destination_reached", url, timeout_ms=6000)] + ([expect("page_ok", timeout_ms=6000)] if healthy else [])
        return self._add(SynthesizedWorkflowStep(
            self._next_id("open"), f"Open {url}", WorkflowStepType.NAVIGATION.value, FunctionalAction("navigate", url, timeout_ms=20000),
            expected_postconditions=conditions, target=url, target_capability=SETUP, side_effect=LOCATION, read_only_assurance=_CONFIRMED,
        ), None)

    def reveal(self, element: ElementDescriptor) -> None:
        """Open whatever must be open before the element can be used."""
        chain: list[ElementDescriptor] = []
        current = element
        while current.revealed_by and len(chain) < 4:
            if self.page.form_step(current.revealed_by):
                self.follow(current.revealed_by)
                break
            opener = self.page.element(current.revealed_by)
            if opener is None or opener in chain:
                break
            chain.append(opener)
            current = opener
        for opener in reversed(chain):
            self.act("click", opener, expected=[expect("state_changed")], role=SETUP, name=f'Open "{opener.display_name}"')

    def follow(self, step_id: str, expected: list[StepCondition] | None = None) -> None:
        """Complete a step of a form that continues in place, after the steps before it.

        With ``expected`` the last step is the subject of the scenario instead of its preparation.
        """
        step = self.page.form_step(step_id)
        if step is None:
            return
        if step["previous"]:
            self.follow(step["previous"])
        for element_id, value in step["values"].items():
            field = self.page.element(element_id)
            self.act("check" if field.input_type in ("checkbox", "radio") else "select" if field.tag == "select" else "fill", field, value, role=SETUP)
        self.act("click", self.page.element(step["control"]), expected=expected or [expect("state_changed", timeout_ms=8000)], role=SUBJECT if expected else SETUP)

    def act(
        self,
        action: str,
        element: ElementDescriptor | str,
        value: str = "",
        *,
        expected: list[StepCondition] | None = None,
        required: list[StepCondition] | None = None,
        side_effect: str = EPHEMERAL,
        name: str = "",
        role: str = SUBJECT,
        after: str | None = None,
        alternative_to: str = "",
        timeout_ms: int = 5000,
    ) -> str:
        """Interact with an element that was observed on the page."""
        described = isinstance(element, ElementDescriptor)
        selector = element.primary_selector if described else element
        label = element.display_name if described else selector
        if described and element.element_id not in self.elements:
            self.elements.append(element.element_id)
        assurance = {EPHEMERAL: _CONFIRMED, LOCATION: _CONFIRMED, QUERY: _CANDIDATE, MUTATION: ReadOnlyAssurance.PERSISTENT_MUTATION.value}[side_effect]
        if side_effect == MUTATION:
            self.workflow.read_only = False
        text = name or {"click": f'Click "{label}"', "fill": f'Enter a value in "{label}"', "select": f'Choose an option in "{label}"', "check": f'Select "{label}"'}.get(action, f'{action} "{label}"')
        step = SynthesizedWorkflowStep(
            self._next_id(f"{action}_{label}"), text, WorkflowStepType.ACTION.value, FunctionalAction(action, selector, value=value, timeout_ms=timeout_ms),
            preconditions=list(required or []), expected_postconditions=list(expected or []), target_capability=role, side_effect=side_effect, read_only_assurance=assurance,
        )
        if not alternative_to:
            return self._add(step, after)
        # An alternative replaces its primary step, so it starts from the same place.
        primary = self.steps[alternative_to]
        step.prerequisites, step.requires_state_transition, step.requires_auth = list(primary.prerequisites), False, self.requires_auth
        self.steps[step.step_id] = step
        primary.alternative_step_ids.append(step.step_id)
        return step.step_id

    def browse(self, action: str, name: str, expected: list[StepCondition], after: str | None = None) -> str:
        """Use the browser itself: back, forward, reload, scroll."""
        return self._add(SynthesizedWorkflowStep(
            self._next_id(action), name, WorkflowStepType.ACTION.value, FunctionalAction(action, timeout_ms=15000), expected_postconditions=expected,
            target_capability=SUBJECT, side_effect=EPHEMERAL if action == "scroll_to_end" else LOCATION, read_only_assurance=_CONFIRMED,
        ), after)

    def check(self, name: str, conditions: list[StepCondition], after: str | None = None) -> str:
        """Verify something without touching the page. Checks may branch from the same action."""
        parent = self.last
        step_id = self._add(SynthesizedWorkflowStep(
            self._next_id("check"), name, WorkflowStepType.ASSERTION.value, None, expected_postconditions=conditions,
            side_effect=SideEffectClassification.NO_INTERACTION.value, read_only_assurance=_CONFIRMED,
        ), after)
        self.last = parent if after is None else self.last
        return step_id

    def build(self) -> SynthesizedWorkflow:
        workflow = self.workflow
        workflow.steps = self.steps
        workflow.root_step_ids = [sid for sid, s in self.steps.items() if not s.prerequisites]
        workflow.read_only_assurance = _CONFIRMED if workflow.read_only else ReadOnlyAssurance.PERSISTENT_MUTATION.value
        workflow.risk_level = "low" if workflow.read_only else "medium"
        return workflow
