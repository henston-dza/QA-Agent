"""Detect workflows that can never succeed, before a browser action is spent on them.

``SynthesizedWorkflow.validate_dag`` checks the graph. This module checks its meaning: conditions
that contradict each other, actions on elements that were never seen, functionality used before
the step that reveals it, and state nobody provides.
"""
from __future__ import annotations

from collections.abc import Iterable

from qa_agent.core.models import StepCondition, SynthesizedWorkflow, SynthesizedWorkflowStep
from qa_agent.core.site_models import ElementDescriptor

_OPPOSITES = {("element_visible", True): ("element_hidden", True), ("dialog_open", True): ("dialog_open", False)}
_EXCLUSIVE = {frozenset({"form_rejected", "form_accepted"}), frozenset({"signed_in", "sign_in_rejected"}), frozenset({"page_ok", "error_communicated"})}
_LOCATION = "destination_reached"


def _key(condition: StepCondition) -> tuple[str, bool]:
    return condition.condition_type, bool(condition.expected_value)


def contradictions(conditions: Iterable[StepCondition]) -> list[str]:
    """Conditions of one step that cannot hold at the same time."""
    items = list(conditions)
    problems: list[str] = []
    for i, a in enumerate(items):
        for b in items[i + 1:]:
            if a.condition_type == b.condition_type == _LOCATION and a.target != b.target:
                problems.append(f"expects two locations at once: {a.target} and {b.target}")
            elif frozenset({a.condition_type, b.condition_type}) in _EXCLUSIVE:
                problems.append(f"expects both {a.condition_type} and {b.condition_type}")
            elif a.target == b.target and (_OPPOSITES.get(_key(a)) == _key(b) or _OPPOSITES.get(_key(b)) == _key(a)):
                problems.append(f"expects {a.target or 'a dialog'} to be both visible and hidden")
            elif a.condition_type == b.condition_type == "control_state" and a.target == b.target and a.description == b.description and a.expected_value != b.expected_value:
                problems.append(f"expects {a.description} of {a.target} to have two values")
    return problems


def _ancestors(workflow: SynthesizedWorkflow, step_id: str) -> set[str]:
    seen: set[str] = set()
    stack = list(workflow.steps[step_id].prerequisites)
    while stack:
        current = stack.pop()
        if current in seen or current not in workflow.steps:
            continue
        seen.add(current)
        stack.extend(workflow.steps[current].prerequisites)
    return seen


def _acts_on(step: SynthesizedWorkflowStep, element: ElementDescriptor | None) -> bool:
    if step.action is None or element is None:
        return False
    return any(c.selector == step.action.selector for c in element.locators)


def find_inconsistencies(
    workflow: SynthesizedWorkflow,
    elements: dict[str, ElementDescriptor],
    by_selector: dict[str, ElementDescriptor] | None = None,
    signed_in_possible: bool = True,
    known_selectors: frozenset[str] = frozenset(),
) -> list[str]:
    """Return every reason why the workflow is impossible or contradictory; empty when sound.

    ``elements`` maps element ids to descriptors on the page the workflow starts from and
    ``by_selector`` maps every locator of those elements back to its descriptor. Observed controls
    that have no descriptor, such as the buttons of a pop-up, are listed in ``known_selectors``.
    """
    valid, reason = workflow.validate_dag()
    if not valid:
        return [reason]
    by_selector = by_selector if by_selector is not None else {c.selector: e for e in elements.values() for c in e.locators}
    problems: list[str] = []
    for step_id, step in workflow.steps.items():
        problems += [f"Step '{step_id}' {p}" for p in contradictions(step.preconditions)]
        problems += [f"Step '{step_id}' {p}" for p in contradictions(step.expected_postconditions)]
        if step.requires_auth and not signed_in_possible:
            problems.append(f"Step '{step_id}' needs a signed-in session, but no credentials are available")

        action = step.action
        if action is None or action.action in ("navigate", "settle", "go_back", "go_forward", "reload", "scroll_to_end") or not action.selector:
            continue
        if action.action == "press" and not action.value:
            continue  # a key for the whole page, not an element
        element = by_selector.get(action.selector)
        if element is None:
            if elements and action.selector not in known_selectors:
                problems.append(f"Step '{step_id}' uses '{action.selector}', which was never observed")
            continue
        if element.disabled:
            problems.append(f"Step '{step_id}' uses '{element.display_name}', which is disabled")
        if element.revealed_by:
            opener = elements.get(element.revealed_by)
            before = _ancestors(workflow, step_id)
            if not any(_acts_on(workflow.steps[a], opener) for a in before):
                problems.append(f"Step '{step_id}' uses '{element.display_name}' without first opening it")
        # A prerequisite that leaves the state this step requires makes the step unreachable.
        for parent in step.prerequisites:
            produced = workflow.steps[parent].expected_postconditions
            clash = contradictions([*produced, *step.preconditions])
            if clash and not contradictions(produced) and not contradictions(step.preconditions):
                problems.append(f"Step '{step_id}' cannot follow '{parent}': {clash[0]}")
    return problems
